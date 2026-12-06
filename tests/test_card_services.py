"""Card services: every write, its rules and its change-log rows (spec §4-5, §4bis)."""

from __future__ import annotations

import io

import pytest
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image

from apps.audit.models import ChangeLog
from apps.cards import services
from apps.cards.models import Flashcard
from apps.cards.services import ServiceError
from apps.collections_app.models import Category
from tests.factories import make_collection, make_member, make_user

TR = {"fr": {"title": "Faute", "content": "Texte"}}
ANSWERS = [
    {"is_correct": True, "sort_order": 1, "translations": {"fr": {"text": "Oui"}}},
    {"is_correct": False, "sort_order": 2, "translations": {"fr": {"text": "Non"}}},
]


@pytest.fixture
def env(db):
    c = make_collection()
    return c, make_member(c, "o@x.be", "owner"), make_member(c, "m@x.be")


def _new(c, actor, answers=ANSWERS, **kw) -> Flashcard:
    return services.create_card(c, actor, translations=TR, answers=answers, **kw)


def _code(fn, *a, **kw) -> str:
    with pytest.raises(ServiceError) as exc:
        fn(*a, **kw)
    return exc.value.code


def _png(size=(4, 4), fmt="PNG", name="x.png") -> SimpleUploadedFile:
    buf = io.BytesIO()
    Image.new("RGB", size, "red").save(buf, fmt)
    return SimpleUploadedFile(name, buf.getvalue())


def test_create_card_initial_status_code_and_log(env) -> None:
    c, _, mod = env
    card = _new(c, mod, level=2)
    assert (card.code, card.status.key, card.level, card.active) == (
        "WP-001",
        "draft",
        2,
        False,
    )
    assert card.answers.count() == 2 and card.created_by == mod
    row = ChangeLog.objects.get()
    assert (row.action, row.object_type, row.flashcard_code) == (
        "create",
        "flashcard",
        "WP-001",
    )
    assert row.after["translations"]["fr"]["title"] == "Faute"


def test_update_logs_one_row_per_changed_field_and_language(env) -> None:
    c, _, mod = env
    card = _new(c, mod)
    services.update_card(
        card,
        mod,
        data={"level": 3, "translations": {"nl": {"title": "Fout"}, "fr": TR["fr"]}},
    )
    rows = ChangeLog.objects.filter(action="update").order_by("id")
    assert [(r.field, r.language, r.before, r.after) for r in rows] == [
        ("level", "", 1, 3),
        ("title", "nl", "", "Fout"),
    ]
    assert len({r.request_id for r in rows}) == 1
    card.refresh_from_db()
    assert card.updated_by == mod and card.title_in("nl") == "Fout"


def test_language_not_in_collection(env) -> None:
    c, _, mod = env
    card = _new(c, mod)
    assert (
        _code(
            services.update_card,
            card,
            mod,
            data={"translations": {"de": {"title": "x"}}},
        )
        == "language_not_in_collection"
    )


def test_category_from_another_collection(env) -> None:
    c, _, mod = env
    other = make_collection("other", "OT")
    foreign = Category.objects.create(collection=other)
    card = _new(c, mod)
    assert (
        _code(services.update_card, card, mod, data={"category_id": foreign.pk})
        == "category_not_in_collection"
    )


def test_level_out_of_range(env) -> None:
    c, _, mod = env
    assert _code(_new, c, mod, level=4) == "level_out_of_range"
    assert _code(_new, c, mod, level=0) == "level_out_of_range"


def test_answer_diff_logged(env) -> None:
    c, _, mod = env
    card = _new(c, mod)
    yes, no = card.answers.order_by("sort_order")
    services.update_card(
        card,
        mod,
        data={
            "answers": [
                {
                    "id": yes.pk,
                    "is_correct": True,
                    "sort_order": 1,
                    "translations": {"fr": {"text": "Oui!"}},
                },
                {
                    "is_correct": False,
                    "sort_order": 3,
                    "translations": {"fr": {"text": "Peut-être"}},
                },
            ]
        },
    )
    rows = ChangeLog.objects.filter(object_type="answer").order_by("id")
    assert [(r.action, r.field, r.before, r.after) for r in rows][:1] == [
        ("update", "text", "Oui", "Oui!")
    ]
    assert {r.action for r in rows} == {"update", "create", "delete"}
    assert card.answers.count() == 2


def test_answer_id_of_another_card_refused(env) -> None:
    c, _, mod = env
    other = _new(c, mod)
    card = _new(c, mod)
    stolen = other.answers.first()
    assert (
        _code(
            services.update_card,
            card,
            mod,
            data={
                "answers": [
                    {
                        "id": stolen.pk,
                        "is_correct": True,
                        "sort_order": 1,
                        "translations": {},
                    }
                ]
            },
        )
        == "answer_not_found"
    )


def test_transition_path_and_activation(env) -> None:
    c, _, mod = env
    card = _new(c, mod)
    assert (
        _code(services.update_card, card, mod, data={"active": True})
        == "card_not_publishable"
    )
    assert (
        _code(services.transition_card, card, mod, "validated")
        == "transition_not_allowed"
    )
    services.transition_card(card, mod, "to_validate")
    services.transition_card(card, mod, "validated")
    services.update_card(card, mod, data={"active": True})
    card.refresh_from_db()
    assert (card.status.key, card.status_allows_active, card.active) == (
        "validated",
        True,
        True,
    )
    status_rows = ChangeLog.objects.filter(field="status").order_by("id")
    assert [(r.before, r.after) for r in status_rows] == [
        ("draft", "to_validate"),
        ("to_validate", "validated"),
    ]


def test_owner_only_transition(env) -> None:
    c, owner, mod = env
    t = c.transitions.get(from_status__key="to_validate", to_status__key="validated")
    t.allowed_roles = "owner"
    t.save()
    card = _new(c, mod)
    services.transition_card(card, mod, "to_validate")
    assert (
        _code(services.transition_card, card, mod, "validated")
        == "transition_not_allowed"
    )
    services.transition_card(card, owner, "validated")


def test_leaving_publishable_status_deactivates_and_logs_both(env) -> None:
    c, _, mod = env
    card = _new(c, mod)
    services.transition_card(card, mod, "to_validate")
    services.transition_card(card, mod, "validated")
    services.update_card(card, mod, data={"active": True})
    services.transition_card(card, mod, "draft")
    card.refresh_from_db()
    assert (card.active, card.status_allows_active) == (False, False)
    last = list(ChangeLog.objects.order_by("-id")[:2])
    assert {(r.field, str(r.before), str(r.after)) for r in last} == {
        ("status", "validated", "draft"),
        ("active", "True", "False"),
    }


def test_publishable_status_needs_a_correct_answer(env) -> None:
    c, _, mod = env
    card = _new(c, mod, answers=[ANSWERS[1]])
    services.transition_card(card, mod, "to_validate")
    assert (
        _code(services.transition_card, card, mod, "validated")
        == "status_needs_correct_answer"
    )


def test_removing_last_correct_answer_in_publishable_status_refused(env) -> None:
    c, _, mod = env
    card = _new(c, mod)
    services.transition_card(card, mod, "to_validate")
    services.transition_card(card, mod, "validated")
    before = ChangeLog.objects.count()
    no = card.answers.get(is_correct=False)
    assert (
        _code(
            services.update_card,
            card,
            mod,
            data={
                "answers": [
                    {
                        "id": no.pk,
                        "is_correct": False,
                        "sort_order": 1,
                        "translations": {},
                    }
                ]
            },
        )
        == "status_needs_correct_answer"
    )
    assert ChangeLog.objects.count() == before
    assert card.answers.count() == 2


def test_failed_update_logs_nothing_and_changes_nothing(env) -> None:
    c, _, mod = env
    card = _new(c, mod)
    before = ChangeLog.objects.count()
    _code(
        services.update_card,
        card,
        mod,
        data={"level": 2, "translations": {"de": {"title": "x"}}},
    )
    card.refresh_from_db()
    assert card.level == 1 and ChangeLog.objects.count() == before


def test_code_owner_only_and_unique(env) -> None:
    c, owner, mod = env
    card = _new(c, mod)
    _new(c, mod)
    assert (
        _code(services.update_card, card, mod, data={"code": "WP-100"}) == "forbidden"
    )
    assert (
        _code(services.update_card, card, owner, data={"code": "WP-002"})
        == "code_taken"
    )
    services.update_card(card, owner, data={"code": "WP-100"})
    assert ChangeLog.objects.filter(field="code").get().after == "WP-100"


def test_archive_restore(env) -> None:
    c, owner, mod = env
    card = _new(c, mod)
    services.archive_card(card, mod)
    assert card.archived_at is not None
    assert _code(services.update_card, card, mod, data={"level": 2}) == "card_archived"
    assert _code(services.restore_card, card, mod) == "forbidden"
    services.restore_card(card, owner)
    assert card.archived_at is None
    assert list(
        ChangeLog.objects.filter(action__in=["archive", "restore"])
        .values_list("action", flat=True)
        .order_by("id")
    ) == ["archive", "restore"]


def test_stranger_cannot_write(env) -> None:
    c, _, _ = env
    assert _code(_new, c, make_user("s@x.be")) == "forbidden"


def test_image_replace_keeps_old_file(env) -> None:
    c, _, mod = env
    card = _new(c, mod)
    services.set_image(card, mod, _png())
    first = card.image.name
    services.set_image(card, mod, _png(fmt="JPEG", name="y.jpg"))
    assert card.image.name != first and default_storage.exists(first)
    rows = ChangeLog.objects.filter(field="image").order_by("id")
    assert [(r.before, r.after) for r in rows] == [
        (None, first),
        (first, card.image.name),
    ]
    services.clear_image(card, mod)
    assert not card.image and default_storage.exists(rows[1].after)


@pytest.mark.parametrize(
    "upload",
    [
        SimpleUploadedFile("x.png", b"not an image"),
        "gif",
        "huge_bytes",
        "bomb",
    ],
)
def test_invalid_images_rejected(env, settings, upload) -> None:
    c, _, mod = env
    card = _new(c, mod)
    if upload == "gif":
        upload = _png(fmt="GIF", name="x.gif")
    elif upload == "huge_bytes":
        settings.FLASHCARDS_IMAGE_MAX_BYTES = 10
        upload = _png()
    elif upload == "bomb":
        settings.FLASHCARDS_IMAGE_MAX_PIXELS = 15
        upload = _png(size=(4, 4))
    assert _code(services.set_image, card, mod, upload) == "invalid_image"
    card.refresh_from_db()
    assert not card.image


def test_image_exif_dropped(env) -> None:
    c, _, mod = env
    card = _new(c, mod)
    img = Image.new("RGB", (4, 4))
    exif = img.getexif()
    exif[0x010F] = "SecretCam"
    buf = io.BytesIO()
    img.save(buf, "JPEG", exif=exif)
    services.set_image(card, mod, SimpleUploadedFile("p.jpg", buf.getvalue()))
    with default_storage.open(card.image.name) as fh:
        assert b"SecretCam" not in fh.read()


def test_explanation_is_translated_and_logged(env) -> None:
    c, _, mod = env
    card = _new(c, mod)
    services.update_card(
        card, mod, data={"translations": {"nl": {"explanation": "Omdat"}}}
    )
    row = ChangeLog.objects.get(field="explanation")
    assert (row.language, row.before, row.after) == ("nl", "", "Omdat")
    card.refresh_from_db()
    assert card.safe_translation_getter("explanation", language_code="nl") == "Omdat"
