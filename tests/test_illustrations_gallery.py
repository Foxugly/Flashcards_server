"""The gallery of a card's images: rows, choice, re-import, existing images."""

from __future__ import annotations

import importlib
import io
from pathlib import Path
from typing import Any

import pytest
from django.apps import apps as django_apps
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from PIL import Image

from apps.audit.models import ChangeLog
from apps.cards import services
from apps.cards.importer import import_deck
from apps.cards.models import Flashcard
from apps.collections_app.errors import ServiceError
from apps.illustrations.models import CardImage
from tests.factories import make_collection, make_member, make_user
from tests.test_import_cards import _mini


def png(color: str = "red") -> SimpleUploadedFile:
    buf = io.BytesIO()
    Image.new("RGB", (8, 6), color).save(buf, "PNG")
    return SimpleUploadedFile("a.png", buf.getvalue())


@pytest.fixture
def env(db):
    c = make_collection()
    return c, make_member(c, "o@x.be", "owner"), make_member(c, "m@x.be")


@pytest.fixture
def card(env) -> Flashcard:
    c, _, mod = env
    return services.create_card(c, mod, translations={"fr": {"title": "Q"}})


def refused(fn: Any, *args: Any, **kw: Any) -> tuple[str, int]:
    with pytest.raises(ServiceError) as exc:
        fn(*args, **kw)
    return exc.value.code, exc.value.status


def test_upload_adds_a_gallery_row(env, card) -> None:
    _, _, mod = env
    services.set_image(card, mod, png())
    row = card.images.get()
    assert (row.origin, row.state) == (CardImage.UPLOAD, CardImage.READY)
    assert row.file.name == card.image.name
    assert row.created_by == mod


def test_use_switches_the_image_and_logs_once(env, card) -> None:
    _, _, mod = env
    services.set_image(card, mod, png())
    first = card.images.get()
    services.set_image(card, mod, png("blue"))
    second = card.image.name
    before = ChangeLog.objects.count()
    services.use_image(card, mod, first)
    assert card.image.name == first.file.name
    row = ChangeLog.objects.order_by("-id").first()
    assert ChangeLog.objects.count() == before + 1
    assert (row.field, row.before, row.after) == ("image", second, first.file.name)
    services.use_image(card, mod, first)
    assert ChangeLog.objects.count() == before + 1
    assert card.images.count() == 2


def test_use_refuses(env, card) -> None:
    c, _, mod = env
    running = CardImage.objects.create(card=card, origin="generated", state="running")
    assert refused(services.use_image, card, mod, running) == ("image_not_ready", 409)
    other = services.create_card(c, mod)
    services.set_image(other, mod, png())
    foreign = other.images.get()
    assert refused(services.use_image, card, mod, foreign) == ("image_not_ready", 409)
    services.set_image(card, mod, png())
    mine = card.images.get(state="ready")
    stranger = make_user("s@x.be")
    assert refused(services.use_image, card, stranger, mine)[0] == "forbidden"
    services.archive_card(card, mod)
    assert refused(services.use_image, card, mod, mine)[0] == "card_archived"


def test_one_running_row_per_card(env, card) -> None:
    CardImage.objects.create(card=card, origin="generated", state="running")
    with pytest.raises(IntegrityError), transaction.atomic():
        CardImage.objects.create(card=card, origin="generated", state="running")


def test_clear_keeps_the_gallery(env, card) -> None:
    _, _, mod = env
    services.set_image(card, mod, png())
    services.clear_image(card, mod)
    assert not card.image and card.images.count() == 1


def test_delete_removes_the_row_and_its_file(
    env, card, django_capture_on_commit_callbacks
) -> None:
    _, _, mod = env
    services.set_image(card, mod, png())
    old = card.images.get()
    services.set_image(card, mod, png("blue"))
    shown = card.image.name
    with django_capture_on_commit_callbacks(execute=True):
        services.delete_gallery_image(card, mod, old)
        assert default_storage.exists(old.file.name)  # not before the commit
    assert not default_storage.exists(old.file.name)
    assert card.images.get().file.name == card.image.name == shown
    assert default_storage.exists(shown)
    log = ChangeLog.objects.order_by("-id").first()
    assert (log.object_type, log.field) == ("flashcard", "gallery")
    assert (log.before, log.after) == (old.file.name, None)


def test_delete_the_image_in_use_leaves_the_card_without_one(
    env, card, django_capture_on_commit_callbacks
) -> None:
    _, _, mod = env
    services.set_image(card, mod, png(), source_sha256="a" * 64)
    row = card.images.get()
    with django_capture_on_commit_callbacks(execute=True):
        services.delete_gallery_image(card, mod, row)
    assert not card.image and card.image_source_sha256 == ""
    assert not card.images.exists()
    assert not default_storage.exists(row.file.name)
    fields = ChangeLog.objects.order_by("-id").values_list("field", flat=True)[:2]
    assert set(fields) == {"image", "gallery"}


def test_delete_keeps_a_file_shared_with_another_row(
    env, card, django_capture_on_commit_callbacks
) -> None:
    _, _, mod = env
    services.set_image(card, mod, png())
    row = card.images.get()
    CardImage.objects.create(card=card, file=row.file.name, origin="upload")
    with django_capture_on_commit_callbacks(execute=True):
        services.delete_gallery_image(card, mod, row)
    assert default_storage.exists(row.file.name)
    assert card.image.name == row.file.name  # its twin is still in the gallery


def test_delete_refuses(env, card) -> None:
    c, _, mod = env
    services.set_image(card, mod, png())
    mine = card.images.get()
    running = CardImage.objects.create(
        card=card, origin="retouched", state="running", parent=mine
    )
    busy = ("image_running", 409)
    assert refused(services.delete_gallery_image, card, mod, running) == busy
    assert refused(services.delete_gallery_image, card, mod, mine) == busy
    CardImage.objects.filter(pk=running.pk).update(state="failed")
    stranger = make_user("s@x.be")
    assert (
        refused(services.delete_gallery_image, card, stranger, mine)[0] == "forbidden"
    )
    other = services.create_card(c, mod)
    assert refused(services.delete_gallery_image, other, mod, mine)[1] == 409
    services.archive_card(card, mod)
    assert refused(services.delete_gallery_image, card, mod, mine)[0] == "card_archived"
    assert card.images.count() == 2


def test_clone_has_only_its_current_image(env, card) -> None:
    _, _, mod = env
    services.set_image(card, mod, png())
    services.set_image(card, mod, png("blue"))
    clone = services.clone_card(card, mod)
    row = clone.images.get()
    assert row.file.name == clone.image.name != card.image.name


# --- re-import -----------------------------------------------------------------


def _first(c) -> Flashcard:
    return Flashcard.objects.get(collection=c, number=1)


def _change_deck_file(deck: Path) -> None:
    path = deck / "illustrations" / "WP-01.svg"
    path.write_bytes(path.read_bytes().replace(b'width="4"', b'width="3"'))


def test_reimport_keeps_a_chosen_image(env, tmp_path) -> None:
    c, owner, _ = env
    deck = _mini(tmp_path)
    import_deck(deck, c, owner)
    card = _first(c)
    services.set_image(card, owner, png())
    chosen = card.image.name
    report = import_deck(deck, c, owner)
    card.refresh_from_db()
    assert card.image.name == chosen
    assert (report.kept, report.images) == ([card.code], [])
    assert card.images.filter(origin="deck").count() == 1

    _change_deck_file(deck)
    assert import_deck(deck, c, owner, dry_run=True).kept == [card.code]
    assert card.images.filter(origin="deck").count() == 1
    report = import_deck(deck, c, owner)
    card.refresh_from_db()
    assert card.image.name == chosen and report.kept == [card.code]
    assert card.images.filter(origin="deck").count() == 2


def test_reimport_still_replaces_a_deck_image(env, tmp_path) -> None:
    c, owner, _ = env
    deck = _mini(tmp_path)
    import_deck(deck, c, owner)
    before = _first(c).image.name
    _change_deck_file(deck)
    report = import_deck(deck, c, owner)
    assert _first(c).image.name != before
    assert (report.images, report.kept) == ([_first(c).code], [])


def test_use_a_deck_image_restores_its_fingerprint(env, tmp_path) -> None:
    c, owner, _ = env
    import_deck(_mini(tmp_path), c, owner)
    card = _first(c)
    deck_row = card.images.get()
    services.set_image(card, owner, png())
    assert card.image_source_sha256 == ""
    services.use_image(card, owner, deck_row)
    assert card.image_source_sha256 == deck_row.source_sha256 != ""


# --- existing images (data migration) --------------------------------------------


def _store(name: str) -> str:
    return default_storage.save(f"cards/1/{name}", ContentFile(b"x"))


def test_backfill(env) -> None:
    c, owner, _ = env
    old, current, deck = _store("old.svg"), _store("cur.png"), _store("deck.svg")
    by_hand = services.create_card(c, owner)
    Flashcard.objects.filter(pk=by_hand.pk).update(image=current)
    for before, after in ((None, old), (old, "cards/1/gone.png"),
                          ("cards/1/gone.png", current)):  # fmt: skip
        ChangeLog.objects.create(
            actor=owner, collection=c, flashcard_id=by_hand.pk, object_type="flashcard",
            object_id=by_hand.pk, action="update", field="image",
            before=before, after=after,
        )  # fmt: skip
    imported = services.create_card(c, owner)
    Flashcard.objects.filter(pk=imported.pk).update(
        image=deck, image_source_sha256="ab" * 32
    )
    services.create_card(c, owner)  # no image: no row
    backfill = importlib.import_module(
        "apps.illustrations.migrations.0002_backfill"
    ).backfill
    for _ in range(2):
        backfill(django_apps, None)
        rows = CardImage.objects.filter(card=by_hand).order_by("created_at", "pk")
        assert [(r.file.name, r.origin) for r in rows] == [
            (old, "deck"),
            (current, "upload"),
        ]
        assert {(r.state, r.created_by) for r in rows} == {("ready", owner)}
        row = CardImage.objects.get(card=imported)
        assert (row.origin, row.source_sha256) == ("deck", "ab" * 32)
        assert CardImage.objects.count() == 3


def test_import_command_reports_kept_images(env, tmp_path, capsys) -> None:
    from tests.test_import_cards import _run

    c, owner, _ = env
    deck = _mini(tmp_path)
    _run(deck)
    services.set_image(_first(c), owner, png())
    capsys.readouterr()
    _run(deck)
    assert f"chosen image kept: {_first(c).code}" in capsys.readouterr().out
