"""The player mode: who may play, what a player receives, scores of an account."""

from __future__ import annotations

from typing import Any

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.audit.models import ChangeLog
from apps.cards.models import Answer, Flashcard
from apps.collections_app import services
from apps.collections_app.errors import ServiceError
from apps.collections_app.models import CardStatus, Category
from apps.play.models import CardReport, Game, GameAnswer
from tests.factories import client_for, make_collection, make_member

PLAY = "/api/v1/play/reglement-wp/"


def card(c: Any, number: int, *, active: bool = True, right: int = 1, **over: Any):
    status = CardStatus.objects.filter(collection=c, allows_active=active).first()
    f = Flashcard.objects.create(
        collection=c,
        number=number,
        code=f"WP-{number:03}",
        status=status,
        active=active,
        **over,
    )
    f.set_current_language("fr")
    f.title, f.content, f.explanation = f"Question {number}", "", "Parce que."
    f.save()
    for i, text in enumerate(["Oui", "Non", "Rien"]):
        a = Answer.objects.create(flashcard=f, is_correct=i < right, sort_order=i)
        a.set_current_language("fr")
        a.text = text
        a.save()
    return f


@pytest.fixture
def env(db):
    c = make_collection()
    owner = make_member(c, "o@x.be", "owner")
    cat = Category.objects.create(collection=c, sort_order=1)
    card(c, 1, category=cat)
    card(c, 2, level=2)
    card(c, 3, active=False)
    return c, owner, cat


@pytest.fixture
def player(db):
    return User.objects.create_user(
        email="p@x.be", password="x-pass-123", email_confirmed=True
    )


def access(c: Any, owner: Any, value: str) -> None:
    services.update_collection(c, owner, data={"play_access": value})


def start(client: APIClient, **body: Any) -> Any:
    return client.post(PLAY + "games/", body, format="json")


def answer(client: APIClient, code: str, text: str, **body: Any) -> Any:
    a = Answer.objects.get(
        flashcard__code=code, translations__text=text, translations__language_code="fr"
    )
    data = {"code": code, "answer": a.pk, **body}
    return client.post(PLAY + "answers/", data, format="json")


def test_open_to_all_by_default(env):
    assert env[0].play_access == "public"


def test_closed_except_for_the_team(env, player):
    access(env[0], env[1], "closed")
    for client in (APIClient(), client_for(player)):
        assert client.get(PLAY).status_code == 404
        assert start(client).status_code == 404
        assert answer(client, "WP-001", "Oui").status_code == 404
    r = client_for(env[1]).get(PLAY)
    assert (r.status_code, r.data["access"], r.data["can_preview"]) == (
        200,
        "closed",
        True,
    )


def test_account_only_refuses_a_player_without_account(env, player):
    access(env[0], env[1], "account")
    for r in (
        APIClient().get(PLAY),
        start(APIClient()),
        answer(APIClient(), "WP-001", "Oui"),
    ):
        assert (r.status_code, r.data["code"]) == (403, "play_account_required")
    assert client_for(player).get(PLAY).status_code == 200


def test_open_to_all(env):
    r = APIClient().get(PLAY)
    assert r.status_code == 200
    assert r.data["can_preview"] is False
    # Nothing about the card that is not published.
    assert sorted((g["level"], g["count"]) for g in r.data["groups"]) == [
        (1, 1),
        (2, 1),
    ]
    assert all(g["drafts"] == 0 for g in r.data["groups"])


def test_closing_again_stops_at_once(env):
    assert answer(APIClient(), "WP-001", "Oui").status_code == 200
    access(env[0], env[1], "closed")
    assert answer(APIClient(), "WP-001", "Oui").status_code == 404


def test_only_the_owner_sets_the_access_and_it_is_logged(env):
    c, owner, _ = env
    m = make_member(c, "m@x.be")
    with pytest.raises(ServiceError):
        access(c, m, "closed")
    with pytest.raises(ServiceError) as e:
        access(c, owner, "everybody")
    assert e.value.code == "invalid_play_access"
    access(c, owner, "closed")
    assert ChangeLog.objects.filter(field="play_access").count() == 1


def test_a_game_never_tells_the_right_answer(env):
    r = start(APIClient())
    assert r.status_code == 201
    assert r.data["id"] is None
    assert {x["code"] for x in r.data["cards"]} == {"WP-001", "WP-002"}
    text = r.content.decode()
    assert "correct" not in text
    assert "Parce que" not in text
    assert set(r.data["cards"][0]["answers"][0]) == {"id", "text"}


def test_choices_of_a_game(env):
    c, owner, cat = env
    codes = lambda **b: {x["code"] for x in start(APIClient(), **b).data["cards"]}  # noqa: E731
    assert codes(categories=[cat.pk]) == {"WP-001"}
    assert codes(levels=[2]) == {"WP-002"}
    assert len(codes(count=1)) == 1
    assert codes(codes=["WP-002", "WP-003"]) == {"WP-002"}
    empty = start(APIClient(), levels=[3])
    assert (empty.status_code, empty.data["code"]) == (400, "play_empty")


def test_cards_that_cannot_be_played_are_left_out(env):
    c, owner, _ = env
    card(c, 4, right=0)
    f = card(c, 5)
    f.answers.filter(is_correct=False).delete()
    assert {x["code"] for x in start(APIClient()).data["cards"]} == {"WP-001", "WP-002"}


def test_drafts_only_for_the_team_and_never_scored(env, player):
    c, owner, _ = env
    assert "WP-003" not in str(start(client_for(player), drafts=True).data)
    assert answer(client_for(player), "WP-003", "Oui").status_code == 404
    r = start(client_for(owner), drafts=True)
    assert len(r.data["cards"]) == 3
    assert r.data["id"] is None
    assert answer(client_for(owner), "WP-003", "Oui").data["correct"] is True


def test_the_answer_gives_the_verdict_and_the_explanation(env):
    good = answer(APIClient(), "WP-001", "Oui").data
    bad = answer(APIClient(), "WP-001", "Non").data
    assert (good["correct"], bad["correct"]) == (True, False)
    assert good["right"] == bad["right"]
    assert bad["explanation"] == {"fr": "Parce que."}
    # The answer of another card.
    other = Answer.objects.filter(flashcard__code="WP-002").first()
    r = APIClient().post(
        PLAY + "answers/", {"code": "WP-001", "answer": other.pk}, format="json"
    )
    assert r.status_code == 404
    assert Game.objects.count() == GameAnswer.objects.count() == 0


def test_an_account_keeps_its_scores(env, player):
    access(env[0], env[1], "account")
    client = client_for(player)
    game = start(client).data["id"]
    answer(client, "WP-001", "Non", game=game)
    answer(client, "WP-001", "Oui", game=game)  # the first answer counts
    answer(client, "WP-002", "Oui", game=game)
    (g,) = client.get(PLAY).data["games"]
    assert (g["total"], g["answered"], g["right"]) == (2, 2, 1)
    (played,) = client.get("/api/v1/play/").data
    assert played["slug"] == "reglement-wp"
    access(env[0], env[1], "closed")
    assert client.get("/api/v1/play/").data == []


def test_a_game_belongs_to_its_player(env, player):
    game = start(client_for(player)).data["id"]
    other = User.objects.create_user(
        email="q@x.be", password="x-pass-123", email_confirmed=True
    )
    for client in (client_for(other), APIClient()):
        assert answer(client, "WP-001", "Oui", game=game).status_code == 404
    assert GameAnswer.objects.count() == 0
    assert client_for(other).get(PLAY).data["games"] == []
    assert APIClient().get("/api/v1/play/").status_code == 401


def test_an_opened_game_without_answer_is_not_listed(env, player):
    start(client_for(player))
    assert client_for(player).get(PLAY).data["games"] == []


def test_a_member_without_second_factor_plays_like_anyone(env):
    r = client_for(env[1], mfa=False).get(PLAY)
    assert (r.status_code, r.data["can_preview"]) == (200, False)


def test_a_photo_is_sent_at_phone_size_and_deleted_with_the_image(env):
    import io

    from django.core.files.base import ContentFile
    from django.core.files.storage import default_storage
    from PIL import Image

    from apps.cards import thumbs

    out = io.BytesIO()
    Image.new("RGB", (2400, 1200)).save(out, "PNG")
    f = Flashcard.objects.get(code="WP-001")
    f.image.save("x.png", ContentFile(out.getvalue()))
    (sent,) = start(APIClient(), codes=["WP-001"]).data["cards"]
    small = thumbs.path(f.image.name, thumbs.PLAY)
    assert sent["image_url"].endswith(small)
    with default_storage.open(small) as h, Image.open(h) as image:
        assert image.size == (1000, 500)
    thumbs.delete_with(f.image.name)
    assert not default_storage.exists(small)


def test_play_has_its_own_rate(settings):
    assert "play" in settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]


def mark(client: APIClient, code: str, on: bool = True) -> int:
    url = f"{PLAY}marks/{code}/"
    return (client.put(url) if on else client.delete(url)).status_code


def test_an_account_marks_questions(env, player):
    client = client_for(player)
    assert client.get(PLAY).data["marked"] == []
    assert [mark(client, "WP-002"), mark(client, "WP-002")] == [204, 204]
    assert client.get(PLAY).data["marked"] == ["WP-002"]
    other = User.objects.create_user(
        email="q@x.be", password="x-pass-123", email_confirmed=True
    )
    assert client_for(other).get(PLAY).data["marked"] == []
    assert [mark(client, "WP-002", False), mark(client, "WP-002", False)] == [204, 204]
    assert client.get(PLAY).data["marked"] == []


def test_marks_need_an_account_and_a_visible_card(env, player):
    assert mark(APIClient(), "WP-001") == 401
    assert mark(client_for(player), "WP-003") == 404  # not published
    assert mark(client_for(env[1]), "WP-003") == 204  # the team
    access(env[0], env[1], "closed")
    assert mark(client_for(player), "WP-001") == 404


def test_a_withdrawn_card_is_no_longer_listed(env, player):
    client = client_for(player)
    mark(client, "WP-001")
    Flashcard.objects.filter(code="WP-001").update(active=False)
    assert client.get(PLAY).data["marked"] == []


def test_several_answers_must_be_exactly_the_right_ones(env):
    card(env[0], 6, right=2)
    ids = list(
        Answer.objects.filter(flashcard__code="WP-006").values_list("pk", flat=True)
    )

    def send(chosen: list[int]) -> Any:
        return APIClient().post(
            PLAY + "answers/", {"code": "WP-006", "answers": chosen}, format="json"
        )

    assert send(ids[:2]).data["correct"] is True
    assert send([ids[1], ids[0], ids[0]]).data["correct"] is True
    assert send(ids[:1]).data["correct"] is False  # one is missing
    assert send(ids).data["correct"] is False  # one too many
    assert send(ids[:1]).data["right"] == ids[:2]
    assert send([]).status_code == 400
    assert send([ids[0], 999999]).status_code == 404


def test_an_answer_is_required(env):
    r = APIClient().post(PLAY + "answers/", {"code": "WP-001"}, format="json")
    assert r.status_code == 400


def test_the_owner_changes_the_slug(env):
    c, owner, _ = env
    other = make_collection(slug="taken")
    old = c.slug
    for wrong, code in [
        (other.slug, "slug_taken"),
        ("Mon Slug", "invalid_slug"),
        ("c", "invalid_slug"),
        ("", "invalid_slug"),
    ]:
        with pytest.raises(ServiceError) as e:
            services.update_collection(c, owner, data={"slug": wrong})
        assert e.value.code == code
    with pytest.raises(ServiceError):
        services.update_collection(
            c, make_member(c, "m@x.be"), data={"slug": "arbitres"}
        )
    services.update_collection(c, owner, data={"slug": old})
    assert not ChangeLog.objects.filter(field="slug").exists()
    r = client_for(owner).patch(
        f"/api/v1/collections/{old}/", {"slug": "arbitres"}, format="json"
    )
    assert (r.status_code, r.json()["slug"]) == (200, "arbitres")
    assert ChangeLog.objects.filter(field="slug").count() == 1
    assert APIClient().get("/api/v1/play/arbitres/").status_code == 200
    assert APIClient().get(f"/api/v1/play/{old}/").status_code == 404


REPORTS = PLAY + "reports/"
CARD = "/api/v1/collections/reglement-wp/cards/WP-001/"
LIST = "/api/v1/collections/reglement-wp/cards/"


def report(client: APIClient, comment: str = "Faux", code: str = "WP-001") -> Any:
    return client.post(REPORTS, {"code": code, "comment": comment}, format="json")


def test_a_reported_card_is_shown_to_the_team_until_handled(env, player):
    c, owner, _ = env
    assert report(APIClient(), "La réponse est fausse").status_code == 204
    assert report(client_for(player)).status_code == 204
    team = client_for(owner)
    found = team.get(LIST, {"reported": "true"}).data["results"]
    assert [(x["code"], x["open_reports"]) for x in found] == [("WP-001", 2)]
    reports = team.get(CARD).data["reports"]
    assert {r["comment"] for r in reports} == {"La réponse est fausse", "Faux"}
    assert set(reports[0]) == {"id", "comment", "created_at"}  # not who wrote it
    # One arrives while the team reads the first two.
    report(APIClient(), "Autre")
    handled = {"ids": [r["id"] for r in reports]}
    left = team.post(CARD + "reports/handled/", handled, format="json").data
    assert [r["comment"] for r in left["reports"]] == ["Autre"]
    assert left["open_reports"] == 1


def test_an_account_has_one_open_report_per_card(env, player):
    client = client_for(player)
    report(client, "Un")
    report(client, "Deux")
    assert [r.comment for r in CardReport.objects.all()] == ["Deux"]
    CardReport.objects.update(handled_at=timezone.now())
    report(client, "Encore")
    assert CardReport.objects.count() == 2


def test_guests_cannot_flood_a_card(env, monkeypatch):
    monkeypatch.setattr("apps.play.services.MAX_OPEN_REPORTS", 2)
    for _ in range(4):
        assert report(APIClient()).status_code == 204
    assert CardReport.objects.count() == 2


def test_only_a_card_the_player_may_get_can_be_reported(env, player):
    c, owner, _ = env
    assert report(client_for(player), code="WP-003").status_code == 404  # a draft
    assert report(client_for(owner), code="WP-003").status_code == 204
    access(c, owner, "closed")
    assert report(client_for(player)).status_code == 404


def test_a_player_cannot_read_nor_handle_reports(env, player):
    report(APIClient())
    ids = {"ids": [CardReport.objects.get().pk]}
    client = client_for(player)
    assert client.post(CARD + "reports/handled/", ids, format="json").status_code == 404
    assert CardReport.objects.get().handled_at is None
