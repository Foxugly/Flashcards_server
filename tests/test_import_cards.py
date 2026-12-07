"""`manage.py import_cards`: the water-polo deck, re-runnable (import plan)."""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path

import pytest
from django.core.management import CommandError, call_command
from PIL import Image

from apps.audit.models import ChangeLog
from apps.cards import services
from apps.cards.models import Flashcard
from apps.cards.verso import merge_verso
from apps.collections_app.models import Category
from tests.factories import make_collection, make_member

DECK = Path(__file__).resolve().parent.parent / "data" / "flashcards-water-polo"
SVG = (
    b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 4 4"><rect width="4"/></svg>'
)


@pytest.fixture
def env(db, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path / "media"
    c = make_collection()
    owner = make_member(c, "o@x.be", "owner")
    return c, owner


def _run(deck: Path, *extra: str) -> None:
    call_command(
        "import_cards", str(deck), "--collection", "reglement-wp", "--actor", "o@x.be",
        *extra,
    )  # fmt: skip


def _mini(tmp_path: Path, **override) -> Path:
    """A two-card deck in tmp_path/deck, `override` patched into card 1."""
    deck = tmp_path / "deck"
    (deck / "illustrations").mkdir(parents=True, exist_ok=True)
    cards = []
    for n in (1, 2):
        (deck / "illustrations" / f"WP-{n:02d}.svg").write_bytes(SVG)
        cards.append(
            {
                "id": f"WP-{n:02d}",
                "category": "Ballon",
                "level": n,
                "question": f"  Question {n} ?",
                "options": [
                    {"key": "A", "text": "Oui"},
                    {"key": "B", "text": "Non "},
                ],
                "correct": "B",
                "explanation": "Parce que.",
                "sanction": "Aucune",
                "reference": f"Art. {n}",
                "illustration": f"illustrations/WP-{n:02d}.svg",
            }
        )
    cards[0].update(override)
    doc = {"language": "fr", "count": 2, "categories": ["Ballon"], "levels": [1, 2, 3],
           "cards": cards}  # fmt: skip
    (deck / "cards.json").write_text(json.dumps(doc, ensure_ascii=False), "utf-8")
    return deck


def _fr(card: Flashcard, field: str) -> str:
    return card.safe_translation_getter(field, language_code="fr")


# --- the real deck -----------------------------------------------------------


def test_the_real_deck_imports_86_cards_exactly(env) -> None:
    c, _ = env
    _run(DECK)
    doc = json.loads((DECK / "cards.json").read_text("utf-8"))
    assert Flashcard.objects.filter(collection=c).count() == 86 == len(doc["cards"])
    c.refresh_from_db()
    assert c.code_digits == 2
    for src in doc["cards"]:
        card = Flashcard.objects.get(collection=c, code=src["id"])
        assert _fr(card, "title") == src["question"]
        # The back is one text: explanation, then « Sanction : … (Art. …) ».
        assert _fr(card, "explanation") == merge_verso(
            src["explanation"], src["sanction"], src["reference"], "fr"
        )
        assert src["explanation"].strip() in _fr(card, "explanation")
        assert card.level == src["level"]
        assert card.status.key == "draft" and not card.active
        assert (
            card.category.safe_translation_getter("name", language_code="fr")
            == (src["category"])
        )
        answers = list(card.answers.order_by("sort_order"))
        assert [
            a.safe_translation_getter("text", language_code="fr") for a in answers
        ] == [o["text"] for o in src["options"]]
        correct = [
            o["key"]
            for o, a in zip(src["options"], answers, strict=True)
            if a.is_correct
        ]
        assert correct == [src["correct"]]
        assert card.image.name.endswith(".svg")
        assert (
            card.image_source_sha256
            == hashlib.sha256((DECK / src["illustration"]).read_bytes()).hexdigest()
        )


def test_a_second_run_changes_nothing_and_logs_nothing(env) -> None:
    _run(DECK)
    rows = ChangeLog.objects.count()
    stamps = dict(Flashcard.objects.values_list("code", "updated_at"))
    _run(DECK)
    assert ChangeLog.objects.count() == rows
    assert dict(Flashcard.objects.values_list("code", "updated_at")) == stamps
    assert Flashcard.objects.count() == 86


# --- behaviour on a small deck ----------------------------------------------


def test_texts_are_stored_byte_for_byte(env, tmp_path) -> None:
    c, _ = env
    _run(_mini(tmp_path))
    card = Flashcard.objects.get(collection=c, code="WP-01")
    assert _fr(card, "title") == "  Question 1 ?"
    assert (
        card.answers.order_by("sort_order")[1].safe_translation_getter(
            "text", language_code="fr"
        )
        == "Non "
    )


def test_a_changed_source_gives_one_log_row_and_keeps_other_languages(
    env, tmp_path
) -> None:
    c, owner = env
    _run(_mini(tmp_path))
    card = Flashcard.objects.get(collection=c, code="WP-01")
    services.update_card(card, owner, data={"translations": {"nl": {"title": "Vraag"}}})
    rows = ChangeLog.objects.count()
    _run(_mini(tmp_path, sanction="Exclusion"))
    new = ChangeLog.objects.order_by("pk")[rows:]
    assert [(r.field, r.language) for r in new] == [("explanation", "fr")]
    card.refresh_from_db()
    assert _fr(card, "explanation").endswith("Sanction : Exclusion (Art. 1)")
    assert card.safe_translation_getter("title", language_code="nl") == "Vraag"


def test_answers_are_updated_in_place(env, tmp_path) -> None:
    c, owner = env
    _run(_mini(tmp_path))
    card = Flashcard.objects.get(collection=c, code="WP-01")
    ids = list(card.answers.order_by("sort_order").values_list("pk", flat=True))
    _run(_mini(tmp_path, correct="A"))
    assert list(card.answers.order_by("sort_order").values_list("pk", flat=True)) == ids
    assert [a.is_correct for a in card.answers.order_by("sort_order")] == [True, False]


def test_a_new_illustration_file_replaces_the_image(env, tmp_path) -> None:
    c, _ = env
    deck = _mini(tmp_path)
    _run(deck)
    old = Flashcard.objects.get(collection=c, code="WP-01").image.name
    (deck / "illustrations" / "WP-01.svg").unlink()
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), "blue").save(buf, "PNG")
    (deck / "illustrations" / "WP-01.png").write_bytes(buf.getvalue())
    _run(
        deck
    )  # cards.json still names the .svg: the .png of the same base name is used
    card = Flashcard.objects.get(collection=c, code="WP-01")
    assert card.image.name != old and card.image.name.endswith(".png")


def test_dry_run_writes_nothing(env, tmp_path) -> None:
    c, _ = env
    _run(_mini(tmp_path), "--dry-run")
    assert not Flashcard.objects.filter(collection=c).exists()
    assert not Category.objects.filter(collection=c).exists()
    assert not ChangeLog.objects.exists()


@pytest.mark.parametrize(
    "override, message",
    [
        ({"correct": "Z"}, "correct"),
        ({"options": [{"key": "A", "text": "x"}]}, "2 or 4"),
        ({"level": 9}, "level"),
        ({"category": "Inconnue"}, "category"),
        ({"illustration": "illustrations/nope.svg"}, "illustration"),
        ({"illustration": "../../etc/passwd"}, "illustration"),
        ({"id": "WP-02"}, "duplicate"),
        ({"id": "bad id/x"}, "id"),
        ({"id": "XX-01"}, "id"),
    ],
)
def test_an_invalid_deck_is_refused_before_any_write(
    env, tmp_path, override, message
) -> None:
    c, _ = env
    with pytest.raises(CommandError, match=message):
        _run(_mini(tmp_path, **override))
    assert not Flashcard.objects.filter(collection=c).exists()
    assert not ChangeLog.objects.exists()


def test_a_bad_image_rolls_everything_back(env, tmp_path) -> None:
    c, _ = env
    deck = _mini(tmp_path)
    (deck / "illustrations" / "WP-02.svg").write_bytes(b"<svg><script/></svg>")
    with pytest.raises(CommandError, match="WP-02"):
        _run(deck)
    assert not Flashcard.objects.filter(collection=c).exists()


def test_only_the_owner_imports(env, tmp_path) -> None:
    c, _ = env
    make_member(c, "m@x.be")
    with pytest.raises(CommandError, match="owner"):
        call_command(
            "import_cards", str(_mini(tmp_path)), "--collection", "reglement-wp",
            "--actor", "m@x.be",
        )  # fmt: skip


def test_an_archived_card_is_skipped(env, tmp_path) -> None:
    c, owner = env
    deck = _mini(tmp_path)
    _run(deck)
    services.archive_card(Flashcard.objects.get(collection=c, code="WP-01"), owner)
    rows = ChangeLog.objects.count()
    _run(_mini(tmp_path, sanction="Changée"))
    assert ChangeLog.objects.count() == rows


def test_a_dry_run_does_not_hide_the_change_from_the_real_run(env, tmp_path) -> None:
    """parler caches translations at save time, before commit: a rolled-back dry
    run must not make the real run believe the card is already up to date."""
    c, _ = env
    _run(_mini(tmp_path))
    changed = _mini(tmp_path, question="Nouvelle question", correct="A")
    _run(changed, "--dry-run")
    _run(changed)
    card = Flashcard.objects.get(collection=c, code="WP-01")
    title = card.translations.get(language_code="fr").title
    assert title == "Nouvelle question"
    assert [a.is_correct for a in card.answers.order_by("sort_order")] == [True, False]


def test_a_failed_run_leaves_no_image_file_behind(env, settings, tmp_path) -> None:
    deck = _mini(tmp_path)
    (deck / "illustrations" / "WP-02.svg").write_bytes(b"<svg><script/></svg>")
    with pytest.raises(CommandError):
        _run(deck)
    media = Path(settings.MEDIA_ROOT)
    assert not [p for p in media.rglob("*") if p.is_file()]


@pytest.mark.parametrize("name", [".", "illustrations/../../x.svg"])
def test_the_illustration_fallback_stays_inside_the_deck(env, tmp_path, name) -> None:
    deck = _mini(tmp_path, illustration=name)
    (tmp_path / "deck.svg").write_bytes(SVG)  # beside the deck: must not be read
    (tmp_path / "x.svg").write_bytes(SVG)
    with pytest.raises(CommandError, match="illustration"):
        _run(deck)
