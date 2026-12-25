"""Illustration prompts: collection guidelines + things to avoid, one scene per card,
and `manage.py set_image_prompts` to load them."""

from __future__ import annotations

import json

import pytest
from django.core.management import CommandError, call_command

from apps.audit.models import ChangeLog
from apps.cards import services
from apps.cards.models import Flashcard
from apps.collections_app import services as coll_services
from apps.collections_app.errors import ServiceError
from tests.factories import client_for, make_collection, make_member


@pytest.fixture
def env(db):
    c = make_collection()
    return c, make_member(c, "o@x.be", "owner"), make_member(c, "m@x.be")


def test_card_image_prompt_is_written_and_logged(env) -> None:
    c, owner, mod = env
    card = services.create_card(c, owner, image_prompt="Deux joueurs.")
    assert card.image_prompt == "Deux joueurs."
    services.update_card(card, mod, data={"image_prompt": "Trois joueurs."})
    card.refresh_from_db()
    assert card.image_prompt == "Trois joueurs."
    assert ChangeLog.objects.filter(field="image_prompt").count() == 1


def test_card_image_prompt_is_capped(env) -> None:
    c, owner, _ = env
    with pytest.raises(ServiceError) as exc:
        services.create_card(c, owner, image_prompt="x" * 4001)
    assert exc.value.code == "invalid_image_prompt"


def test_owner_sets_the_collection_guidelines(env) -> None:
    c, owner, _ = env
    coll_services.update_collection(
        c,
        owner,
        data={"image_guidelines": "BD sportive.", "image_avoid": "Pas de texte."},
    )
    c.refresh_from_db()
    assert (c.image_guidelines, c.image_avoid) == ("BD sportive.", "Pas de texte.")
    assert set(
        ChangeLog.objects.filter(object_type="collection").values_list(
            "field", flat=True
        )
    ) >= {"image_guidelines", "image_avoid"}
    with pytest.raises(ServiceError) as exc:
        coll_services.update_collection(c, owner, data={"image_avoid": "x" * 2001})
    assert exc.value.code == "invalid_image_avoid"


def test_api_exposes_and_patches_the_prompts(env) -> None:
    c, owner, mod = env
    services.create_card(c, owner, translations={"fr": {"title": "Q"}})
    api = client_for(owner)
    r = api.patch(
        f"/api/v1/collections/{c.slug}/",
        {"image_guidelines": "G", "image_avoid": "A"},
        format="json",
    )
    assert r.status_code == 200, r.content
    assert (r.json()["image_guidelines"], r.json()["image_avoid"]) == ("G", "A")
    r = client_for(mod).patch(
        f"/api/v1/collections/{c.slug}/cards/WP-001/",
        {"image_prompt": "Scène"},
        format="json",
    )
    assert r.status_code == 200, r.content
    assert r.json()["image_prompt"] == "Scène"


def _file(tmp_path, data) -> str:
    p = tmp_path / "prompts.json"
    p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return str(p)


def _run(path: str, *extra: str) -> None:
    call_command(
        "set_image_prompts", path, "--collection", "reglement-wp", "--actor", "o@x.be",
        *extra,
    )  # fmt: skip


def test_command_fills_empty_prompts_and_keeps_edited_ones(env, tmp_path) -> None:
    c, owner, _ = env
    a = services.create_card(c, owner)
    b = services.create_card(c, owner, image_prompt="Déjà relu.")
    path = _file(
        tmp_path,
        {
            "image_guidelines": "G",
            "image_avoid": "A",
            "cards": {a.code: "Scène A", b.code: "Scène B"},
        },
    )
    _run(path)
    a.refresh_from_db(), b.refresh_from_db(), c.refresh_from_db()
    assert (a.image_prompt, b.image_prompt) == ("Scène A", "Déjà relu.")
    assert (c.image_guidelines, c.image_avoid) == ("G", "A")
    logged = ChangeLog.objects.count()
    _run(path)  # re-runnable: nothing left to write
    assert ChangeLog.objects.count() == logged
    _run(path, "--force")
    b.refresh_from_db()
    assert b.image_prompt == "Scène B"


def test_command_dry_run_writes_nothing(env, tmp_path) -> None:
    c, owner, _ = env
    a = services.create_card(c, owner)
    _run(_file(tmp_path, {"cards": {a.code: "Scène"}}), "--dry-run")
    assert Flashcard.objects.get(pk=a.pk).image_prompt == ""


def test_command_refuses_unknown_cards_and_writes_nothing(env, tmp_path) -> None:
    c, owner, _ = env
    a = services.create_card(c, owner)
    path = _file(tmp_path, {"cards": {a.code: "Scène", "WP-999": "?"}})
    with pytest.raises(CommandError, match="WP-999"):
        _run(path)
    assert Flashcard.objects.get(pk=a.pk).image_prompt == ""


def test_water_polo_prompt_file_covers_every_card() -> None:
    from pathlib import Path

    path = (
        Path(__file__).resolve().parent.parent / "data/image-prompts/reglement-wp.json"
    )
    data = json.loads(path.read_text(encoding="utf-8"))
    assert sorted(data["cards"]) == [f"WP-{n:02d}" for n in range(1, 87)]
    assert data["image_guidelines"] and data["image_avoid"]
    assert all(20 < len(v) <= 4000 for v in data["cards"].values())
    assert len(data["image_guidelines"]) <= 12000 and len(data["image_avoid"]) <= 2000


def test_water_polo_scenes_do_not_repeat_the_collection_or_the_decor() -> None:
    """Caps, framing, venue and the « À éviter » list are written once, not per card."""
    import re
    from pathlib import Path

    path = (
        Path(__file__).resolve().parent.parent / "data/image-prompts/reglement-wp.json"
    )
    cards = json.loads(path.read_text(encoding="utf-8"))["cards"]
    repeated = re.compile(
        r"bonnet (rouge|blanc|bleu)|lisible|premier plan|arrière-plan|trois quarts"
        r"|^Vue|vue (en|mi|large)|adulte|en blanc|pas d.arbitre|pas de (carton|geste"
        r"|drapeau|texte|sang|flèche|tableau|chronom|sifflet)|flotteurs",
        re.IGNORECASE,
    )
    assert {k: m[0] for k, v in cards.items() if (m := repeated.search(v))} == {}
    assert {k: len(v) for k, v in cards.items() if len(v) > 500} == {}
