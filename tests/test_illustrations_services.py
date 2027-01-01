"""Generate, retouch, adapt: what is stored, refused and billed (Gemini faked)."""

from __future__ import annotations

import io
import json
import os
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from PIL import Image

from apps.ai import client as ai_client
from apps.ai import gemini
from apps.ai.client import AIBadOutput
from apps.ai.image_types import AIImage, ImageAIError
from apps.ai.models import AIUsage
from apps.audit.models import ChangeLog
from apps.cards import services as card_services
from apps.collections_app.errors import ServiceError
from apps.illustrations import prompts, services
from apps.illustrations.models import CardImage
from tests.factories import make_collection, make_member, make_user
from tests.test_import_cards import SVG

SCENE = "Un arbitre lève le bras."


def jpeg(size: tuple[int, int] = (32, 18), noise: bool = False) -> bytes:
    img = Image.new("RGB", size, "teal")
    if noise:
        img = Image.frombytes("RGB", size, os.urandom(size[0] * size[1] * 3))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=95)
    return buf.getvalue()


class FakeGemini:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.data = jpeg()
        self.error: Exception | None = None
        self.during: Any = None

    def __call__(self, prompt: str, *, image: Any = None, plan: Any = None) -> AIImage:
        self.calls.append({"prompt": prompt, "image": image, "plan": plan})
        if self.during:
            self.during()
        if self.error:
            raise self.error
        return AIImage(self.data, "gemini-nano-banana-3", 300, 1800)


@pytest.fixture
def fake(monkeypatch, settings) -> FakeGemini:
    settings.GEMINI_API_KEY = "test-key"
    fake = FakeGemini()
    monkeypatch.setattr(gemini, "generate", fake)
    # Nobody is drawn in these images: `test_resize` has some.
    monkeypatch.setattr(services.resize, "true_sizes", lambda *a: (None, []))
    return fake


@pytest.fixture
def env(db):
    c = make_collection(image_guidelines="Style BD.", image_avoid="Pas de texte.")
    return c, make_member(c, "o@x.be", "owner"), make_member(c, "m@x.be")


@pytest.fixture
def card(env):
    c, _, mod = env
    return card_services.create_card(
        c, mod, translations={"fr": {"title": "Faute ?"}}, image_prompt=SCENE
    )


@pytest.fixture
def run(django_capture_on_commit_callbacks):
    """Call a service, then run its background job in line; the fresh row."""

    def _run(fn: Any, *args: Any, **kw: Any) -> CardImage:
        with django_capture_on_commit_callbacks(execute=True):
            row = fn(*args, **kw)
        return CardImage.objects.get(pk=row.pk)

    return _run


def upload(card: Any, actor: Any, name: str = "a.jpg", data: bytes = b"") -> CardImage:
    card_services.set_image(card, actor, SimpleUploadedFile(name, data or jpeg()))
    return card.images.first()


def refused(fn: Any, *args: Any, **kw: Any) -> tuple[str, int]:
    with pytest.raises(ServiceError) as exc:
        fn(*args, **kw)
    return exc.value.code, exc.value.status


# --- prompts -----------------------------------------------------------------------


def test_generation_prompt(env) -> None:
    assert prompts.generation(env[0], SCENE) == (
        f"Style BD.\n\n{prompts.SIDES}"
        "\n\n**Scène à illustrer**\n\nUn arbitre lève le bras."
        "\n\n**À éviter**\n\nPas de texte."
    )


def test_prompt_without_guidelines_has_no_empty_heading(db) -> None:
    c = make_collection()
    alone = f"{prompts.SIDES}\n\n**Scène à illustrer**\n\n{SCENE}"
    assert prompts.generation(c, SCENE) == alone
    assert "À éviter" not in prompts.retouch(c, "Plus loin")


# --- generate -----------------------------------------------------------------------


def test_generate_does_not_change_the_card(env, card, fake, run) -> None:
    c, _, mod = env
    current = upload(card, mod).file.name
    logs = ChangeLog.objects.count()
    row = run(services.start_generation, card, mod)
    assert (row.state, row.origin, row.error) == ("ready", "generated", "")
    assert (row.scene, row.model) == (SCENE, "gemini-nano-banana-3")
    assert row.prompt == prompts.generation(c, SCENE) == fake.calls[0]["prompt"]
    assert fake.calls[0]["image"] is None
    assert row.created_by == mod and row.finished_at is not None
    assert row.file.name.endswith(".jpg") and default_storage.exists(row.file.name)
    card.refresh_from_db()
    assert card.image.name == current != row.file.name
    assert ChangeLog.objects.count() == logs
    usage = AIUsage.objects.get()
    assert (usage.kind, usage.outcome) == ("generate_image", "ok")
    assert (usage.input_tokens, usage.output_tokens) == (300, 1800)
    assert (usage.user, usage.collection) == (mod, c)


def test_retouch_sends_the_parent(env, card, fake, run) -> None:
    _, _, mod = env
    parent = upload(card, mod)
    row = run(services.start_retouch, parent, mod, instruction="Recule le bleu")
    assert (row.state, row.origin, row.parent) == ("ready", "retouched", parent)
    assert row.instruction == "Recule le bleu"
    data, mime = fake.calls[0]["image"]
    assert (
        mime == "image/jpeg" and data == default_storage.open(parent.file.name).read()
    )
    prompt = fake.calls[0]["prompt"]
    assert "Recule le bleu" in prompt and "Pas de texte." in prompt
    assert AIUsage.objects.get().kind == "retouch_image"


def test_refusals(env, card, fake, settings) -> None:
    c, _, mod = env
    start, retouch = services.start_generation, services.start_retouch
    empty = card_services.create_card(c, mod)
    assert refused(start, empty, mod) == ("image_scene_missing", 400)
    svg = upload(card, mod, "a.svg", SVG)
    assert refused(retouch, svg, mod, instruction="x") == ("image_not_retouchable", 400)
    assert refused(start, card, make_user("s@x.be"))[0] == "forbidden"
    ready = upload(card, mod)
    running = start(card, mod)
    assert refused(start, card, mod) == ("image_running", 409)
    assert refused(retouch, ready, mod, instruction="x") == ("image_running", 409)
    assert refused(retouch, running, mod, instruction="x")[0] == "image_not_retouchable"
    settings.GEMINI_API_KEY = ""
    count = CardImage.objects.count()
    other = card_services.create_card(c, mod, image_prompt=SCENE)
    assert refused(start, other, mod) == ("image_ai_not_configured", 503)
    assert CardImage.objects.count() == count and not fake.calls
    settings.GEMINI_API_KEY = "test-key"
    card_services.archive_card(other, mod)
    assert refused(start, other, mod)[0] == "card_archived"


def test_four_at_a_time_in_a_collection(env, card, fake) -> None:
    c, _, mod = env
    for _ in range(4):
        other = card_services.create_card(c, mod, image_prompt=SCENE)
        services.start_generation(other, mod)
    assert refused(services.start_generation, card, mod) == ("image_running", 409)


# --- failures ----------------------------------------------------------------------


@pytest.mark.parametrize("billed", [True, False])
def test_failed_call_marks_the_row(env, card, fake, run, billed) -> None:
    usage = AIImage(b"", "gemini-nano-banana-3", 300, 20)
    fake.error = ImageAIError("image_ai_refused", usage=usage if billed else None)
    row = run(services.start_generation, card, env[2])
    assert (row.state, row.error, row.file.name) == ("failed", "image_ai_refused", "")
    assert row.finished_at is not None
    assert list(AIUsage.objects.values_list("outcome", flat=True)) == (
        ["refused"] if billed else []
    )


def test_unexpected_error_never_leaves_running(env, card, fake, run) -> None:
    fake.error = RuntimeError("bug")
    row = run(services.start_generation, card, env[2])
    assert (row.state, row.error) == ("failed", "image_ai_unavailable")


def test_missing_parent_file(env, card, fake, run) -> None:
    parent = upload(card, env[2])
    default_storage.delete(parent.file.name)
    row = run(services.start_retouch, parent, env[2], instruction="x")
    assert (row.state, row.error) == ("failed", "image_ai_unavailable")
    assert not fake.calls


def test_unreadable_image_is_billed_and_failed(env, card, fake, run) -> None:
    fake.data = b"not an image"
    row = run(services.start_generation, card, env[2])
    assert (row.state, row.error) == ("failed", "image_ai_refused")
    assert AIUsage.objects.count() == 1


def test_archived_meanwhile_keeps_the_image(env, card, fake, run) -> None:
    _, _, mod = env
    fake.during = lambda: card_services.archive_card(card, mod)
    row = run(services.start_generation, card, mod)
    assert row.state == "ready" and default_storage.exists(row.file.name)
    assert refused(card_services.use_image, card, mod, row)[0] == "card_archived"


def test_stale_row_fails_and_frees_the_card(env, card, fake, run) -> None:
    old = CardImage.objects.create(
        card=card,
        origin="generated",
        state="running",
        created_at=timezone.now() - timedelta(minutes=21),
    )
    row = run(services.start_generation, card, env[2])
    old.refresh_from_db()
    assert (old.state, old.error) == ("failed", "interrupted")
    assert row.state == "ready"


def test_late_result_of_a_stale_row_is_kept(env, card, fake, run) -> None:
    fake.during = lambda: CardImage.objects.update(state="failed", error="interrupted")
    row = run(services.start_generation, card, env[2])
    assert (row.state, row.error) == ("ready", "")


def test_large_image_is_recompressed(env, card, fake, run, settings) -> None:
    settings.FLASHCARDS_IMAGE_MAX_BYTES = 150_000
    fake.data = jpeg((480, 270), noise=True)
    assert len(fake.data) > 150_000
    row = run(services.start_generation, card, env[2])
    assert row.state == "ready" and row.file.size <= 150_000


# --- adapt the scene (Claude) ---------------------------------------------------


@pytest.fixture
def claude(monkeypatch, settings):
    settings.ANTHROPIC_API_KEY = "test-key"
    state = SimpleNamespace(scene="Le joueur bleu est loin.", calls=[])

    def create(**kwargs: Any) -> Any:
        state.calls.append(kwargs)
        return SimpleNamespace(
            content=[
                SimpleNamespace(type="text", text=json.dumps({"scene": state.scene}))
            ],
            stop_reason="end_turn",
            model="claude-opus-5-5",
            usage=SimpleNamespace(input_tokens=10, output_tokens=5),
        )

    messages = SimpleNamespace(create=create)
    monkeypatch.setattr(
        ai_client,
        "_client",
        lambda **_: SimpleNamespace(beta=SimpleNamespace(messages=messages)),
    )
    return state


def test_adapt_scene(env, card, claude) -> None:
    out = services.adapt_scene(card, env[2], scene="Brouillon", instruction="Plus loin")
    assert out == "Le joueur bleu est loin."
    card.refresh_from_db()
    assert card.image_prompt == SCENE and not card.images.exists()
    call = claude.calls[0]
    assert "Brouillon" not in call["system"] and "Plus loin" not in call["system"]
    user = call["messages"][0]["content"]
    assert all(t in user for t in ("Brouillon", "Plus loin", "Faute ?"))
    assert "Style BD." in call["system"]
    assert AIUsage.objects.get().kind == "adapt_scene"


@pytest.mark.parametrize("scene", ["", "x" * 4001])
def test_adapt_scene_refuses_a_bad_answer(env, card, claude, scene) -> None:
    claude.scene = scene
    with pytest.raises(AIBadOutput):
        services.adapt_scene(card, env[2], scene=SCENE, instruction="x")


def test_adapt_scene_rights(env, card, claude) -> None:
    kw = {"scene": SCENE, "instruction": "x"}
    assert (
        refused(services.adapt_scene, card, make_user("s@x.be"), **kw)[0] == "forbidden"
    )
    card_services.archive_card(card, env[2])
    assert refused(services.adapt_scene, card, env[2], **kw)[0] == "card_archived"
    assert not claude.calls
