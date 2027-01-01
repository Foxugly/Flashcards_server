"""Working on many cards: where each illustration stands, batches, group moves."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from django.core.files.storage import default_storage
from django.utils import timezone

from apps.ai.image_types import ImageAIError
from apps.audit.models import ChangeLog
from apps.cards import services as card_services
from apps.cards import thumbs
from apps.collections_app.errors import ServiceError
from apps.illustrations import batches, services
from apps.illustrations.models import CardImage, ImageBatch
from tests.factories import client_for, make_collection, make_member
from tests.test_illustrations_services import (  # noqa: F401 - fixtures
    SCENE,
    SVG,
    fake,
    jpeg,
    upload,
)

BASE = "/api/v1/collections/reglement-wp/"


@pytest.fixture
def env(db):
    c = make_collection(image_guidelines="Style BD.")
    return c, make_member(c, "o@x.be", "owner"), make_member(c, "m@x.be")


@pytest.fixture
def scenes(monkeypatch) -> SimpleNamespace:
    """Claude's reading of a scene: nothing to say unless `problems` has the card."""
    state = SimpleNamespace(problems={}, error=None, during=None, calls=[])

    def check(card: Any, actor: Any, *, scene: str, decor_id: Any) -> dict[str, Any]:
        state.calls.append(card.code)
        if state.during:
            state.during()
        if state.error:
            raise state.error
        return {"problems": state.problems.get(card.code, []), "scene": scene}

    monkeypatch.setattr(services, "check_scene", check)
    return state


def make(c: Any, actor: Any, n: int, scene: str = SCENE) -> list[Any]:
    return [
        card_services.create_card(
            c, actor, translations={"fr": {"title": f"T{i}"}}, image_prompt=scene
        )
        for i in range(n)
    ]


@pytest.fixture
def start(env, django_capture_on_commit_callbacks):
    def _start(cards: list[Any], actor: Any = None) -> ImageBatch:
        with django_capture_on_commit_callbacks(execute=True):
            batch = batches.start(env[0], actor or env[1], [c.code for c in cards])
        batch.refresh_from_db()
        return batch

    return _start


def states(batch: ImageBatch) -> list[tuple[str, str]]:
    return [(i.card.code, i.state) for i in batch.items.all()]


# --- where each illustration stands ------------------------------------------------


def drawn(card: Any, actor: Any) -> CardImage:
    row = CardImage(card=card, origin="generated", state="ready", created_by=actor)
    from django.core.files.base import ContentFile

    row.file.save("a.jpg", ContentFile(jpeg((640, 360))), save=True)
    return row


def test_list_says_where_each_illustration_stands(env) -> None:
    c, _, mod = env
    none, deck, review, done, own = make(c, mod, 5)
    from django.core.files.uploadedfile import SimpleUploadedFile

    for card in (deck, review):
        card_services.set_image(
            card, mod, SimpleUploadedFile("d.svg", SVG), source_sha256="a" * 64
        )
    drawn(review, mod)
    card_services.use_image(done, mod, drawn(done, mod))
    drawn(done, mod)  # another try, not chosen: the card is still done
    upload(own, mod)
    api = client_for(mod)
    rows = api.get(BASE + "cards/").json()["results"]
    assert [r["illustration"] for r in rows] == [
        "todo", "todo", "review", "done", "done",
    ]  # fmt: skip
    got = api.get(BASE + "cards/?illustration=todo&illustration=review").json()
    assert [r["code"] for r in got["results"]] == [none.code, deck.code, review.code]
    assert api.get(BASE + "cards/?illustration=x").status_code == 400
    card_services.archive_card(none, mod)
    body = api.get(BASE + "illustrations/").json()
    assert body["counts"] == {"todo": 1, "review": 1, "done": 2}
    assert body["batch"] is None and body["card_cost_usd"] == [0.18, 0.31]


def test_list_has_the_decor_and_a_light_thumbnail(env) -> None:
    c, _, mod = env
    drawing, photo, empty = make(c, mod, 3)
    upload(drawing, mod, "a.svg", SVG)
    row = upload(photo, mod, "a.jpg", jpeg((1600, 900), noise=True))
    rows = client_for(mod).get(BASE + "cards/").json()["results"]
    assert rows[0]["thumb_url"].endswith(".svg") and rows[2]["thumb_url"] is None
    assert rows[0]["decor"] is None
    name = thumbs.path(row.file.name)
    assert rows[1]["thumb_url"] == f"http://testserver/media/{name}"
    assert default_storage.size(name) < default_storage.size(row.file.name) / 5


def test_a_broken_image_does_not_break_the_list(env) -> None:
    c, _, mod = env
    (card,) = make(c, mod, 1)
    row = upload(card, mod)
    default_storage.delete(row.file.name)
    resp = client_for(mod).get(BASE + "cards/")
    assert resp.status_code == 200
    assert resp.json()["results"][0]["thumb_url"].endswith(row.file.name)


def test_deleting_an_image_deletes_its_thumbnail(
    env, django_capture_on_commit_callbacks
) -> None:
    c, _, mod = env
    (card,) = make(c, mod, 1)
    row = upload(card, mod)
    thumbs.url(row.file.name)
    name = thumbs.path(row.file.name)
    assert default_storage.exists(name)
    with django_capture_on_commit_callbacks(execute=True):
        card_services.delete_gallery_image(card, mod, row)
    assert not default_storage.exists(name)


# --- batches -----------------------------------------------------------------------


def test_a_batch_draws_each_card_and_changes_none(env, fake, scenes, start) -> None:  # noqa: F811
    cards = make(env[0], env[2], 3)
    logs = ChangeLog.objects.count()
    batch = start(cards)
    assert batch.state == "done" and batch.finished_at is not None
    assert states(batch) == [(c.code, "done") for c in cards]
    assert len(fake.calls) == 3 and len(scenes.calls) == 3
    assert CardImage.objects.filter(state="ready", created_by=env[1]).count() == 3
    for card in cards:
        card.refresh_from_db()
        assert not card.image
    assert ChangeLog.objects.count() == logs


def test_a_contradictory_scene_is_held_and_not_paid(env, fake, scenes, start) -> None:  # noqa: F811
    a, b = make(env[0], env[2], 2)
    scenes.problems = {a.code: ["Le but est au centre."]}
    batch = start([a, b])
    assert states(batch) == [(a.code, "held"), (b.code, "done")]
    assert batch.items.first().problems == ["Le but est au centre."]
    assert len(fake.calls) == 1 and not a.images.exists()


def test_a_scene_check_that_cannot_run_stops_nothing(env, fake, scenes, start) -> None:  # noqa: F811
    from apps.ai.client import AIUnavailable

    scenes.error = AIUnavailable()
    assert states(start(make(env[0], env[2], 1)))[0][1] == "done"


def test_a_card_that_cannot_be_drawn_says_why(env, fake, scenes, start) -> None:  # noqa: F811
    (empty,) = make(env[0], env[2], 1, scene="")
    (good,) = make(env[0], env[2], 1)
    batch = start([empty, good])
    assert states(batch) == [(empty.code, "failed"), (good.code, "done")]
    assert batch.items.first().error == "image_scene_missing"
    assert scenes.calls == [good.code]  # Claude is not paid for the other


def test_three_failures_in_a_row_stop_the_batch(env, fake, scenes, start) -> None:  # noqa: F811
    fake.error = ImageAIError("image_ai_unavailable")
    batch = start(make(env[0], env[2], 5))
    assert batch.state == "failed" and len(fake.calls) == 3
    assert [s for _, s in states(batch)] == ["failed"] * 3 + ["waiting"] * 2


def test_stop_draws_nothing_more(env, fake, scenes, start) -> None:  # noqa: F811
    c, owner, mod = env
    # Stopped while Claude reads the first scene: that one is not drawn either.
    scenes.during = lambda: batches.stop(c, owner)
    batch = start(make(c, mod, 2))
    assert batch.state == "stopped" and not fake.calls
    assert [s for _, s in states(batch)] == ["waiting", "waiting"]


def test_batch_refusals(env, fake, settings) -> None:  # noqa: F811
    c, owner, mod = env
    cards = make(c, mod, 2)
    codes = [x.code for x in cards]

    def code(actor: Any, codes: list[str]) -> str:
        with pytest.raises(ServiceError) as exc:
            batches.start(c, actor, codes)
        return exc.value.code

    assert code(mod, codes) == "forbidden"
    assert code(owner, ["WP-999"]) == "batch_empty"
    batch = batches.start(c, owner, codes)  # its thread never runs here
    assert code(owner, codes) == "batch_running"
    ImageBatch.objects.filter(pk=batch.pk).update(
        heartbeat=timezone.now() - timedelta(minutes=21)
    )
    batches.start(c, owner, codes)  # the silent one gave way
    batch.refresh_from_db()
    assert batch.state == "failed"
    batches.stop(c, owner)
    settings.GEMINI_API_KEY = ""
    assert code(owner, codes) == "image_ai_not_configured"


def test_batch_api(env, fake, scenes, django_capture_on_commit_callbacks) -> None:  # noqa: F811
    c, owner, mod = env
    a, b = make(c, mod, 2)
    scenes.problems = {a.code: ["Non."]}
    api, url = client_for(owner), BASE + "illustrations/"
    body = {"codes": [a.code, b.code]}
    assert client_for(mod).post(url, body, format="json").status_code == 403
    with django_capture_on_commit_callbacks(execute=True):
        resp = api.post(url, body, format="json")
    assert resp.status_code == 202, resp.content
    got = client_for(mod).get(url).json()
    batch = got["batch"]
    assert (batch["state"], batch["total"], batch["finished"]) == ("done", 2, 2)
    assert batch["drawn"] == 1
    assert batch["problems"] == [
        {"code": a.code, "state": "held", "error": "", "details": ["Non."]}
    ]
    assert got["counts"] == {"todo": 1, "review": 1, "done": 0}
    assert api.post(url + "stop/").status_code == 200
    assert client_for(mod).post(url + "stop/").status_code == 403
    too_many = {"codes": [f"WP-{i}" for i in range(101)]}
    assert api.post(url, too_many, format="json").status_code == 400


# --- group status change -----------------------------------------------------------


def test_move_several_cards(env) -> None:
    c, _, mod = env
    a, b, there = make(c, mod, 3)
    card_services.transition_card(there, mod, "to_validate")
    resp = client_for(mod).post(
        BASE + "bulk/transition/",
        {"codes": [a.code, b.code, there.code, "WP-999"], "to": "to_validate"},
        format="json",
    )
    assert resp.status_code == 200, resp.content
    assert resp.json() == {
        "moved": [a.code, b.code],
        "refused": [
            {"code": there.code, "error": "transition_not_allowed"},
            {"code": "WP-999", "error": "not_found"},
        ],
    }
    a.refresh_from_db()
    assert a.status.key == "to_validate"
    assert ChangeLog.objects.filter(flashcard_id=a.pk, field="status").count() == 1


def test_move_several_needs_a_member(env) -> None:
    from tests.factories import make_user

    resp = client_for(make_user("z@x.be")).post(
        BASE + "bulk/transition/", {"codes": ["WP-001"], "to": "draft"}, format="json"
    )
    assert resp.status_code == 404


# --- group activation -------------------------------------------------------------


def test_activate_several_cards(env) -> None:
    c, _, mod = env
    a, b, draft, bare = make(c, mod, 4)
    ready = c.statuses.filter(allows_active=True).first()
    for card in (a, b, bare):
        card.status, card.status_allows_active = ready, True
        card.save()
    for card in (a, b):
        card.answers.all().delete()
        card.answers.create(is_correct=True, sort_order=0)
    bare.answers.all().delete()

    def send(active: bool, *codes: str) -> Any:
        return client_for(mod).post(
            BASE + "bulk/active/",
            {"codes": list(codes), "active": active},
            format="json",
        )

    resp = send(True, a.code, b.code, draft.code, bare.code, "WP-999")
    assert resp.status_code == 200, resp.content
    assert resp.json() == {
        "moved": [a.code, b.code],
        "refused": [
            {"code": draft.code, "error": "card_not_publishable"},
            {"code": bare.code, "error": "status_needs_correct_answer"},
            {"code": "WP-999", "error": "not_found"},
        ],
    }
    a.refresh_from_db()
    assert a.active
    assert ChangeLog.objects.filter(flashcard_id=a.pk, field="active").count() == 1
    assert send(False, a.code).json()["moved"] == [a.code]
    a.refresh_from_db()
    assert not a.active


def test_activate_several_needs_a_member(env) -> None:
    from tests.factories import make_user

    resp = client_for(make_user("z@x.be")).post(
        BASE + "bulk/active/", {"codes": ["WP-001"], "active": True}, format="json"
    )
    assert resp.status_code == 404
    with pytest.raises(ServiceError):
        card_services.set_active_many(env[0], make_user("y@x.be"), ["WP-001"], True)
