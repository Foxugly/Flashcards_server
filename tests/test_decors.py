# ruff: noqa: F811 - fixtures imported from another test module
"""Backdrops: owner writes, versions, scenes drawn on them, checks, routes, loader."""

from __future__ import annotations

import io
import json
from types import SimpleNamespace
from typing import Any

import pytest
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import CommandError, call_command
from django.db import connection
from django.utils import timezone
from PIL import Image

from apps.ai import client as ai_client
from apps.ai.image_types import ImageAIError
from apps.ai.models import AIUsage
from apps.audit.models import ChangeLog
from apps.cards import services as card_services
from apps.illustrations import decors, field, jobs, review, services, terrain
from apps.illustrations.models import CardImage, Decor, DecorImage
from apps.illustrations.presets import load as load_preset
from tests.factories import client_for, make_collection, make_member
from tests.test_illustrations_services import (  # noqa: F401 - fixtures
    SCENE,
    SVG,
    card,
    env,
    fake,
    jpeg,
    refused,
    run,
)

VIEW = {
    "x": -5.4,
    "y": 21.6,
    "z": 3.5,
    "target_x": 3.0,
    "target_y": 15.6,
    "target_z": -0.4,
    "zoom": 0.545,
}
RED_CAP = {"kind": "caps", "severity": "error", "detail": "Un bonnet rouge de trop."}
NUMBER = {"kind": "caps", "severity": "minor", "detail": "Un numéro non demandé."}

WATER_POLO = load_preset("water-polo")["texts"]


def drawing(view: dict[str, float] = VIEW) -> bytes:
    """What an obedient Gemini returns: the right field."""
    buf = io.BytesIO()
    image = field.render(field.View.parse(view), width=1376)
    image.save(buf, "JPEG", quality=92)
    return buf.getvalue()


@pytest.fixture
def decor(env, card) -> Decor:
    c, owner, mod = env
    d = decors.create_decor(c, owner, name="Coin", prompt="Le coin.", view=VIEW)
    image = decors.add_image(d, owner, SimpleUploadedFile("d.jpg", drawing()))
    decors.validate_image(image, owner)
    card_services.update_card(card, mod, data={"decor": d.pk})
    card.refresh_from_db()
    return Decor.objects.get(pk=d.pk)


@pytest.fixture
def claude(monkeypatch, settings):
    """Claude's successive answers (the last one repeats)."""
    settings.ANTHROPIC_API_KEY = "test-key"
    state = SimpleNamespace(answers=[{"problems": []}], calls=[])

    def create(**kwargs: Any) -> Any:
        state.calls.append(kwargs)
        answer = state.answers[min(len(state.calls), len(state.answers)) - 1]
        text = SimpleNamespace(type="text", text=json.dumps(answer))
        return SimpleNamespace(
            content=[text],
            stop_reason="end_turn",
            model="claude-opus-5-5",
            usage=SimpleNamespace(input_tokens=10, output_tokens=5),
        )

    beta = SimpleNamespace(messages=SimpleNamespace(create=create))
    monkeypatch.setattr(ai_client, "_client", lambda **_: SimpleNamespace(beta=beta))
    return state


# --- owner writes ------------------------------------------------------------------


def test_only_the_owner_writes_and_each_change_is_logged(env) -> None:
    c, owner, mod = env
    assert refused(decors.create_decor, c, mod, name="A")[1] == 403
    d = decors.create_decor(c, owner, name=" A ")
    assert (d.name, d.view, d.sort_order) == (
        "A",
        terrain.default_view(terrain.DEFAULT),
        0,
    )
    assert decors.create_decor(c, owner, name="B").sort_order == 1
    assert refused(decors.create_decor, c, owner, name="A")[0] == "decor_name_taken"
    assert refused(decors.create_decor, c, owner, name=" ")[0] == "invalid_decor"
    long = "x" * 4001
    assert refused(decors.update_decor, d, owner, data={"prompt": long})[0] == (
        "invalid_decor"
    )
    assert refused(decors.update_decor, d, mod, data={"name": "Z"})[1] == 403
    d = decors.update_decor(d, owner, data={"name": "A", "prompt": "T", "view": VIEW})
    log = ChangeLog.objects.filter(object_type="decor", object_id=d.pk)
    assert set(log.values_list("action", "field")) == {
        ("create", ""),
        ("update", "prompt"),
        ("update", "view"),
    }


def test_a_new_text_changes_nothing_until_a_version_is_validated(
    env, decor, fake, run
) -> None:
    c, owner, mod = env
    service = decor.current
    decors.update_decor(decor, owner, data={"prompt": "Plus sombre."})
    fake.data = drawing()
    with_callbacks(run, decors.start_decor, decor, owner)
    decor.refresh_from_db()
    new = decor.images.first()
    assert decor.current == service
    assert (new.state, new.text, new.problems) == ("ready", "Plus sombre.", [])
    assert refused(decors.validate_image, new, mod)[1] == 403
    decors.validate_image(new, owner)
    decor.refresh_from_db()
    assert decor.current == new
    call = fake.calls[0]
    assert "Plus sombre." in call["prompt"]
    assert call["image"][1] == "image/png"
    assert Image.open(io.BytesIO(call["image"][0])).size == field.SIZE


def with_callbacks(run, fn, *args: Any) -> None:
    """`run` returns a CardImage; a decor's job only needs its callbacks."""
    try:
        run(fn, *args)
    except CardImage.DoesNotExist:
        pass


def test_a_wrong_field_is_reported_on_the_version(env, decor, fake, run) -> None:
    _, owner, _ = env
    fake.data = jpeg((320, 180))
    with_callbacks(run, decors.start_decor, decor, owner)
    row = decor.images.first()
    assert row.state == "ready"
    assert [p["kind"] for p in row.problems] == ["field"]


def test_failure_and_double_start(env, decor, fake, run) -> None:
    _, owner, _ = env
    running = DecorImage.objects.create(decor=decor, state=DecorImage.RUNNING)
    assert refused(decors.start_decor, decor, owner)[0] == "image_running"
    assert refused(decors.validate_image, running, owner)[0] == "decor_image_not_ready"
    running.delete()
    fake.error = ImageAIError("image_ai_unavailable")
    with_callbacks(run, decors.start_decor, decor, owner)
    row = decor.images.first()
    assert (row.state, row.error) == ("failed", "image_ai_unavailable")


def test_the_owners_own_drawing_replaces_the_view(env, decor, fake, run) -> None:
    c, owner, mod = env
    file = SimpleUploadedFile("b.jpg", jpeg((64, 36)))
    assert refused(decors.set_base, decor, mod, file)[1] == 403
    svg = SimpleUploadedFile("b.svg", SVG)
    assert refused(decors.set_base, decor, owner, svg)[0] == "image_format"
    decor = decors.set_base(decor, owner, file)
    with_callbacks(run, decors.start_decor, decor, owner)
    row = decor.images.first()
    assert Image.open(io.BytesIO(fake.calls[0]["image"][0])).size == (64, 36)
    # Flat until the owner measures it: things can already be placed on it.
    assert (row.view["zoom"], row.problems) == (8, [])
    assert "photo ou un dessin" in fake.calls[0]["prompt"]
    assert not decors.set_base(decor, owner, None).base


def test_deleting_a_decor_frees_its_cards(env, card, decor) -> None:
    _, owner, mod = env
    assert refused(decors.delete_decor, decor, mod)[1] == 403
    pk = decor.pk
    decors.delete_decor(decor, owner)
    card.refresh_from_db()
    assert card.decor is None
    log = ChangeLog.objects.filter(field="decor", flashcard_id=card.pk).first()
    assert (log.before, log.after) == (pk, None)


def test_deleting_a_version_removes_its_file(
    env, card, decor, django_capture_on_commit_callbacks
) -> None:
    _, owner, mod = env
    current = decor.current
    other = decors.add_image(decor, owner, SimpleUploadedFile("e.jpg", drawing()))
    drawn = CardImage.objects.create(card=card, origin="generated", decor_image=other)
    assert refused(decors.delete_image, other, mod)[0] == "forbidden"
    with django_capture_on_commit_callbacks(execute=True):
        decors.delete_image(other, owner)
        assert default_storage.exists(other.file.name)  # not before the commit
    assert not default_storage.exists(other.file.name)
    drawn.refresh_from_db()  # the card keeps its image
    assert drawn.decor_image is None
    decor.refresh_from_db()
    assert decor.current == current and decor.images.get() == current
    log = ChangeLog.objects.order_by("-id").first()
    assert (log.object_type, log.object_id, log.field) == ("decor", decor.pk, "images")
    assert (log.before, log.after) == (other.file.name, None)


def test_deleting_the_version_in_service_leaves_the_decor_to_validate(
    env, card, decor, fake
) -> None:
    _, owner, mod = env
    current = decor.current
    decors.delete_image(current, owner)
    decor.refresh_from_db()
    assert decor.current is None
    rows = ChangeLog.objects.order_by("-id")[:2]
    assert {r.field: r.before for r in rows} == {
        "current": current.pk,
        "images": current.file.name,
    }
    card.refresh_from_db()
    assert refused(services.start_generation, card, mod)[0] == "decor_not_ready"


def test_a_version_at_work_is_not_deleted(env, card, decor) -> None:
    _, owner, _ = env
    busy = ("image_running", 409)
    row = DecorImage.objects.create(decor=decor, state="running")
    assert refused(decors.delete_image, row, owner) == busy
    CardImage.objects.create(
        card=card, origin="generated", state="running", decor_image=decor.current
    )
    assert refused(decors.delete_image, decor.current, owner) == busy
    assert decor.images.count() == 2


def test_delete_version_route(env, decor) -> None:
    _, owner, mod = env
    path = f"/api/v1/collections/reglement-wp/decors/{decor.pk}/images/"
    path += f"{decor.current_id}/"
    assert client_for(mod).delete(path).status_code == 403
    resp = client_for(owner).delete(path)
    assert resp.status_code == 200, resp.content
    assert (resp.json()["image_url"], resp.json()["images"]) == (None, [])
    assert client_for(owner).delete(path).status_code == 404


def test_a_card_only_takes_a_decor_of_its_collection(env, card) -> None:
    other = make_collection("other", "OT")
    d = decors.create_decor(other, make_member(other, "x@x.be", "owner"), name="A")
    code, _ = refused(card_services.update_card, card, env[2], data={"decor": d.pk})
    assert code == "decor_not_in_collection"


def test_a_clone_keeps_the_decor(env, card, decor) -> None:
    assert card_services.clone_card(card, env[2]).decor == decor


# --- scenes drawn on a decor -------------------------------------------------------


def test_a_scene_is_drawn_on_the_validated_backdrop(
    env, card, decor, fake, claude, run
) -> None:
    fake.data = drawing()
    row = run(services.start_generation, card, env[2])
    assert (row.state, row.review, row.problems) == ("ready", "ok", [])
    assert row.decor_image == decor.current
    (call,) = fake.calls
    with decor.current.file.open("rb") as f:
        assert call["image"][0] == f.read()
    assert call["plan"][1] == "image/png"  # the scale figures
    for text in ("Style BD.", "Le coin.", SCENE, "Pas de texte.", WATER_POLO["scale"]):
        assert text in call["prompt"]
    assert "premier essai" not in call["prompt"]
    content = claude.calls[0]["messages"][0]["content"]
    assert [b["type"] for b in content] == ["image", "image", "text"]
    assert set(AIUsage.objects.values_list("kind", flat=True)) == {
        "generate_image",
        "check_image",
    }


def test_an_error_gives_one_more_try_that_names_it(
    env, card, decor, fake, claude, run
) -> None:
    fake.data = drawing()
    claude.answers = [{"problems": [RED_CAP]}, {"problems": [NUMBER]}]
    row = run(services.start_generation, card, env[2])
    assert len(fake.calls) == 2
    assert RED_CAP["detail"] in fake.calls[1]["prompt"]
    assert (row.review, row.problems) == ("doubt", [NUMBER])
    assert row.prompt == fake.calls[1]["prompt"]


def test_never_more_than_two_tries_and_the_better_one_stays(
    env, card, decor, fake, claude, run
) -> None:
    fake.data = drawing()
    claude.answers = [{"problems": [RED_CAP]}, {"problems": [RED_CAP, RED_CAP]}]
    row = run(services.start_generation, card, env[2])
    assert len(fake.calls) == 2
    assert row.problems == [RED_CAP]
    assert row.prompt == fake.calls[0]["prompt"]


def test_a_minor_remark_does_not_cost_another_image(
    env, card, decor, fake, claude, run
) -> None:
    fake.data = drawing()
    claude.answers = [{"problems": [NUMBER]}]
    row = run(services.start_generation, card, env[2])
    assert (len(fake.calls), row.review) == (1, "doubt")


def test_a_second_try_that_fails_keeps_the_first_image(
    env, card, decor, fake, claude, run
) -> None:
    fake.data = drawing()
    claude.answers = [{"problems": [RED_CAP]}]

    def fail_later() -> None:
        if len(fake.calls) == 2:
            fake.error = ImageAIError("image_ai_unavailable")

    fake.during = fail_later
    row = run(services.start_generation, card, env[2])
    assert (row.state, row.problems) == ("ready", [RED_CAP])


def test_without_claude_the_field_alone_is_checked(
    env, card, decor, fake, run, settings
) -> None:
    settings.ANTHROPIC_API_KEY = ""
    fake.data = drawing()
    row = run(services.start_generation, card, env[2])
    assert (row.state, row.review) == ("ready", "")  # not checked, not « ok »
    fake.data = jpeg((320, 180))
    row = run(services.start_generation, card, env[2])
    assert row.review == "doubt"
    assert row.problems[0]["kind"] == "field"


def test_a_fault_of_the_backdrop_is_not_held_against_the_scene(
    env, card, decor, monkeypatch, claude, fake, run
) -> None:
    """A backdrop made before the outer lines: the scene cannot show them."""
    outer = "Lignes extérieures gauches"
    seen = iter([[outer], [outer, "Ligne de but gauche"]])
    row = CardImage(card=card, decor_image=decor.current, created_by=env[2])
    monkeypatch.setattr(field, "missing_lines", lambda view, image: next(seen))
    verdict = review.examine(row, drawing(), drawing())
    assert [p["detail"] for p in verdict.problems] == [
        "Une partie de la ligne de but manque ou n'a pas la bonne couleur."
    ]


def test_an_unchecked_second_try_never_replaces_a_checked_first(
    env, card, decor, fake, claude, run, monkeypatch
) -> None:
    fake.data = drawing()
    claude.answers = [{"problems": [RED_CAP, RED_CAP]}]
    real, seen = services.review.call_json, []

    def once(**kw: Any) -> Any:
        seen.append(kw)
        if len(seen) == 2:
            raise ai_client.AIUnavailable()
        return real(**kw)

    monkeypatch.setattr(services.review, "call_json", once)

    def spoil() -> None:
        if len(fake.calls) == 2:
            fake.data = jpeg((320, 180))  # one field error, people not looked at

    fake.during = spoil
    row = run(services.start_generation, card, env[2])
    assert (len(fake.calls), row.problems) == (2, [RED_CAP, RED_CAP])


def test_the_longest_job_ends_before_it_is_called_stale(settings) -> None:
    drawing_, checking = (
        settings.OPENAI_IMAGE_TIMEOUT_SECONDS + settings.GEMINI_TIMEOUT_SECONDS,
        services.review.TIMEOUT_SECONDS * 2,
    )
    assert 2 * (drawing_ + checking) < jobs.STALE_AFTER.total_seconds()


def test_another_base_drawing_makes_the_decor_outdated(env, decor) -> None:
    c, owner, _ = env
    decor = decors.set_base(decor, owner, SimpleUploadedFile("a.jpg", jpeg()))
    image = decors.add_image(decor, owner, SimpleUploadedFile("d.jpg", drawing()))
    decors.validate_image(image, owner)
    url = f"/api/v1/collections/{c.slug}/decors/"
    assert client_for(owner).get(url).json()[0]["outdated"] is False
    decors.set_base(decor, owner, SimpleUploadedFile("b.jpg", jpeg((64, 36))))
    assert client_for(owner).get(url).json()[0]["outdated"] is True


def test_the_previous_release_can_still_insert_images(card) -> None:
    """Its INSERT does not name the new columns (deploy, rollback)."""
    with connection.cursor() as cur:
        cur.execute(
            "INSERT INTO illustrations_cardimage (card_id, file, origin, state, error,"
            " scene, instruction, prompt, model, source_sha256, created_at)"
            " VALUES (%s, '', 'upload', 'ready', '', '', '', '', '', '', %s)",
            [card.pk, timezone.now()],
        )
    row = card.images.get()
    assert (row.review, row.problems) == ("", [])


def test_a_retouch_is_checked_but_not_redone(
    env, card, decor, fake, claude, run
) -> None:
    fake.data = drawing()
    parent = run(services.start_generation, card, env[2])
    claude.answers = [{"problems": [RED_CAP]}]
    row = run(services.start_retouch, parent, env[2], instruction="Plus près")
    assert len(fake.calls) == 2
    assert fake.calls[1]["plan"] is None
    assert "seconde" not in fake.calls[1]["prompt"]
    assert (row.decor_image, row.problems) == (parent.decor_image, [RED_CAP])


def test_a_decor_without_a_validated_image_is_refused(env, card, fake) -> None:
    c, owner, mod = env
    d = decors.create_decor(c, owner, name="Neuf")
    card_services.update_card(card, mod, data={"decor": d.pk})
    card.refresh_from_db()
    assert refused(services.start_generation, card, mod)[0] == "decor_not_ready"
    assert fake.calls == []


# --- the scene against its context -------------------------------------------------


def test_check_scene(env, card, decor, claude) -> None:
    mod = env[2]
    claude.answers = [
        {"problems": ["La table est loin."], "scene": "Corrigée."},
        {"problems": [], "scene": "Réécrite pour rien."},
    ]
    out = services.check_scene(card, mod, scene="S", decor_id=decor.pk)
    assert out == {"problems": ["La table est loin."], "scene": "Corrigée."}
    sent = json.loads(claude.calls[0]["messages"][0]["content"])
    assert (sent["scene"], sent["decor"]) == ("S", "Le coin.")
    assert "Style BD." in claude.calls[0]["system"]
    out = services.check_scene(card, mod, scene="S", decor_id=None)
    assert out == {"problems": [], "scene": "S"}
    card.refresh_from_db()
    assert card.image_prompt == SCENE


# --- routes ------------------------------------------------------------------------


def test_routes(
    env, card, decor, fake, claude, django_capture_on_commit_callbacks
) -> None:
    c, owner, mod = env
    api, reader = client_for(owner), client_for(mod)
    url = f"/api/v1/collections/{c.slug}/decors/"
    (row,) = reader.get(url).json()
    assert (row["name"], row["cards"], row["outdated"]) == ("Coin", 1, False)
    assert row["image_url"] == row["images"][0]["url"]
    assert row["images"][0]["current"] is True

    assert reader.post(url, {"name": "B"}, format="json").status_code == 403
    made = api.post(url, {"name": "B", "prompt": "T"}, format="json")
    assert made.status_code == 201, made.content
    one = f"{url}{made.json()['id']}/"
    assert made.json()["image_url"] is None
    body = {"prompt": "", "view": VIEW}
    assert api.patch(one, body, format="json").json()["view"] == VIEW
    bad = api.patch(one, {"view": {**VIEW, "zoom": 50}}, format="json")
    assert (bad.status_code, bad.json()["code"]) == (400, "invalid_view")

    fake.data = drawing()
    with django_capture_on_commit_callbacks(execute=True):
        started = api.post(f"{one}generate/")
    assert started.status_code == 202, started.content
    image = started.json()["images"][0]
    assert image["state"] == "running"
    done = api.post(f"{one}images/{image['id']}/validate/")
    assert done.json()["image_url"].startswith("http://testserver/media/decors/")
    changed = api.patch(one, {"prompt": "Autre"}, format="json")
    assert changed.json()["outdated"] is True

    base = SimpleUploadedFile("b.png", jpeg())
    assert api.post(f"{one}base/", {"image": base}).json()["base_url"]
    assert api.delete(f"{one}base/").json()["base_url"] is None

    # What the SPA's generated client sends for a binary answer.
    seen = api.post(f"{url}preview/", VIEW, format="json", HTTP_ACCEPT="image/jpeg")
    assert (seen.status_code, seen["Content-Type"]) == (200, "image/jpeg")
    assert Image.open(io.BytesIO(seen.content)).width == 960

    card_url = f"/api/v1/collections/{c.slug}/cards/{card.code}/"
    b_id = made.json()["id"]
    patched = reader.patch(card_url, {"decor": b_id}, format="json")
    assert patched.json()["decor"] == b_id
    claude.answers = [{"problems": ["P"], "scene": "C"}]
    checked = reader.post(
        f"{card_url}image-scene/check/", {"scene": "S", "decor": b_id}, format="json"
    )
    assert checked.json() == {"problems": ["P"], "scene": "C"}
    assert api.delete(one).status_code == 204
    assert reader.get(card_url).json()["decor"] is None


def test_an_image_on_a_replaced_backdrop_says_so(
    env, card, decor, fake, claude, run
) -> None:
    c, owner, mod = env
    fake.data = drawing()
    run(services.start_generation, card, mod)
    url = f"/api/v1/collections/{c.slug}/cards/{card.code}/images/"
    assert client_for(mod).get(url).json()[0]["decor_outdated"] is False
    new = decors.add_image(decor, owner, SimpleUploadedFile("d.jpg", drawing()))
    decors.validate_image(new, owner)
    assert client_for(mod).get(url).json()[0]["decor_outdated"] is True


# --- loader ------------------------------------------------------------------------


def test_loader(env, card, tmp_path) -> None:
    c, owner, _ = env
    (tmp_path / "d.jpg").write_bytes(drawing())
    item = {"name": "Coin", "view": VIEW, "prompt": "Texte", "image": "d.jpg"}
    # Another padding than the collection's: the same card number.
    data = {"decors": [item], "card_decors": {"WP-0001": "Coin"}}
    file = tmp_path / "p.json"

    def load(*flags: str) -> str:
        file.write_text(json.dumps(data), encoding="utf-8")
        out = io.StringIO()
        args = ["--collection", c.slug, "--actor", owner.email, *flags]
        call_command("set_image_prompts", str(file), *args, stdout=out)
        card.refresh_from_db()
        return out.getvalue()

    assert "3 written" in load("--dry-run")
    assert not Decor.objects.exists()
    load()
    d = Decor.objects.get()
    image = d.images.get()
    assert (card.decor, image.text, image.problems) == (d, "Texte", [])
    assert d.current is None  # the owner validates it
    assert "0 written" in load("--force")
    item["prompt"] = "Autre"
    assert "0 written" in load()
    assert "2 written" in load("--force")  # the text, and the version made from it
    d.refresh_from_db()
    assert (d.prompt, d.images.first().text) == ("Autre", "Autre")
    data["card_decors"] = {"WP-1": "Inconnu"}
    with pytest.raises(CommandError):
        load("--force")
