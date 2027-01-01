"""The prompt texts of a collection: a preset, and what the owner changed."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from apps.audit.models import ChangeLog
from apps.collections_app import services
from apps.collections_app.errors import ServiceError
from apps.collections_app.models import Collection
from apps.illustrations import presets, prompts, review
from apps.references import checker
from tests.factories import client_for
from tests.test_illustrations_services import env  # noqa: F401 - fixture

GOLDEN = Path(__file__).parent / "golden" / "water-polo-prompts.json"


class _Texts(Collection):
    """Not saved: the texts only."""

    class Meta:
        proxy = True
        app_label = "collections_app"

    def safe_translation_getter(self, *args: Any, **kwargs: Any) -> str:
        return "Nom"


def built(preset: str = "water-polo", **kw: Any) -> dict[str, str]:
    c = _Texts(image_guidelines="G guide.", image_avoid="Pas de texte.", preset=preset)
    planned = _Texts(image_guidelines="G guide.", image_avoid="Pas de texte.")
    planned.image_plan, planned.preset = "x", preset
    c.ai_texts = kw
    return {
        "decor": prompts.decor(c, "D"),
        "gen": prompts.generation(c, "S"),
        "gen_plan": prompts.generation(planned, "S"),
        "on": prompts.on_decor(c, "D", "S", ["faute"]),
        "on_unscaled": prompts.on_decor(c, "D", "S", [], scaled=False),
        "on_m": prompts.on_decor(c, "D", "S", [], markers="- A = x"),
        "on_p": prompts.on_decor(c, "D", "S", [], places="- But : à droite"),
        "ret": prompts.retouch(c, "I"),
        "ret_plan": prompts.retouch(planned, "I"),
        "ret_noplan": prompts.retouch(planned, "I", with_plan=False),
        "adapt": prompts.adapt_system(c),
        "check": prompts.check_system(c),
        "scene": prompts.scene_check_system(c),
        "card": checker._system(c, [])[0]["text"],
    }


def test_the_water_polo_prompts_do_not_change() -> None:
    """A change is on purpose: read the difference, then write the file again."""
    assert built() == json.loads(GOLDEN.read_text(encoding="utf-8"))


def test_the_neutral_preset_says_nothing_of_water_polo() -> None:
    said = json.dumps(presets.load("blank"), ensure_ascii=False).lower()
    said += " ".join(built("blank").values()).lower()
    for word in ("polo", "bonnet", "cap ", "caps", "bassin", "piscine", "flotteur"):
        assert word not in said
    assert "goal" not in said and "gardien" not in said


def test_every_preset_has_the_same_texts() -> None:
    keys = [list(presets.load(name)["texts"]) for name in presets.NAMES]
    assert all(k == keys[0] for k in keys)
    assert presets.load("gone") == presets.load(presets.DEFAULT)


def test_the_rules_decide_what_claude_may_report() -> None:
    c = _Texts()
    assert prompts.problem_kinds(c) == [
        "scene", "caps", "people", "ball", "outfit", "scale", "body", "text", "field",
    ]  # fmt: skip
    c.ai_texts = {"image_check": "- Casque: un casque manque ;\nautre chose"}
    kinds = prompts.problem_kinds(c)
    assert kinds == ["casque", "scene", "text", "field"]
    item = review.check_schema(kinds)["properties"]["problems"]["items"]
    assert item["properties"]["kind"]["enum"] == kinds


def test_the_owner_changes_a_text_and_goes_back(env) -> None:  # noqa: F811
    c, owner, mod = env
    url = f"/api/v1/collections/{c.slug}/"
    api = client_for(owner)

    def patch(**body: Any) -> dict[str, dict[str, Any]]:
        out = api.patch(url, body, format="json")
        assert out.status_code == 200, out.json()
        return {t["key"]: t for t in out.json()["ai_texts"]}

    mine = {"ai_texts": {"audience": "handball referees", "scale": ""}}
    assert client_for(mod).patch(url, mine, format="json").status_code == 403
    rows = patch(**mine)
    assert rows["audience"] == {
        "key": "audience", "text": "handball referees", "changed": True,
    }  # fmt: skip
    assert rows["scale"]["text"] == "" and not rows["decor"]["changed"]
    log = ChangeLog.objects.latest("pk")
    assert (log.field, log.after) == ("ai_texts", mine["ai_texts"])
    c.refresh_from_db()
    assert "teaches handball referees the rules" in prompts.check_system(c)
    assert "Échelle" not in prompts.on_decor(c, "D", "S", [])
    # Another preset changes only what is not the collection's own.
    rows = patch(preset="blank")
    assert rows["audience"]["changed"] and "bassin" not in rows["keep_lines"]["text"]
    rows = patch(ai_texts={"audience": None, "scale": rows["decor"]["text"]})
    assert rows["audience"] == {"key": "audience", "text": "learners", "changed": False}
    assert api.patch(url, {"preset": "x"}, format="json").status_code == 400


@pytest.mark.parametrize(
    "bad", ["x", {"gone": "x"}, {"scale": 3}, {"scale": "a" * 6001}]
)
def test_a_wrong_text_is_refused(env, bad: Any) -> None:  # noqa: F811
    with pytest.raises(ServiceError) as exc:
        services.update_collection(env[0], env[1], data={"ai_texts": bad})
    assert exc.value.code == "invalid_ai_texts"


def test_an_article_may_follow_the_prefix_of_the_cards() -> None:
    assert checker.corpus_articles("HB 21.2 Le jet", "HB") == {"21.2"}
    assert checker.corpus_articles("HB 21.2 Le jet") == set()
