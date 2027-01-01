"""The collection's backdrops: owner writes, versions drawn by Gemini, validation."""

from __future__ import annotations

import io
import logging
from functools import partial
from typing import Any

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from apps.ai import gemini
from apps.audit.recorder import ChangeRecorder
from apps.cards.images import clean_generated, clean_image
from apps.collections_app.errors import ServiceError, forbidden
from apps.collections_app.models import Collection
from apps.collections_app.permissions import is_owner
from apps.illustrations import field, jobs, legend, photo, prompts, review, terrain
from apps.illustrations.models import CardImage, Decor, DecorImage
from apps.references.jobs import refresh_connection, spawn

LOGGER = logging.getLogger(__name__)

NAME_MAX, PROMPT_MAX, DECORS_MAX = 80, 4000, 40


def _require_owner(actor: Any, collection: Collection) -> None:
    if not is_owner(actor, collection):
        raise forbidden("Only the collection owner can do this.")


def _name(collection: Collection, value: Any, but: int | None = None) -> str:
    name = value.strip() if isinstance(value, str) else ""
    if not 0 < len(name) <= NAME_MAX:
        raise ServiceError(
            "invalid_decor", f"A decor's name has 1 to {NAME_MAX} characters."
        )
    if collection.decors.filter(name=name).exclude(pk=but).exists():
        raise ServiceError("decor_name_taken", "Another decor has this name.")
    return name


def _prompt(value: Any) -> str:
    if not isinstance(value, str) or len(value) > PROMPT_MAX:
        raise ServiceError(
            "invalid_decor", f"A decor's text has {PROMPT_MAX} characters at most."
        )
    return value


def _view(collection: Collection, value: Any) -> dict[str, float]:
    parsed = field.View.parse(value, terrain.of(collection))
    return {name: getattr(parsed, name) for name in field.VIEW_KEYS}


def _lock(collection: Collection) -> None:
    Collection.objects.select_for_update().get(pk=collection.pk)


@transaction.atomic
def create_decor(
    collection: Collection,
    actor: Any,
    *,
    name: str,
    prompt: str = "",
    view: Any = None,
) -> Decor:
    _require_owner(actor, collection)
    _lock(collection)
    if collection.decors.count() >= DECORS_MAX:
        raise ServiceError("too_many_decors", f"{DECORS_MAX} decors at most.")
    last = collection.decors.aggregate(n=Max("sort_order"))["n"]
    decor = Decor.objects.create(
        collection=collection,
        name=_name(collection, name),
        prompt=_prompt(prompt),
        view=_view(collection, view)
        if view is not None
        else terrain.default_view(terrain.of(collection)),
        sort_order=0 if last is None else last + 1,
    )
    rec = ChangeRecorder(actor, collection)
    snapshot = {"name": decor.name, "prompt": decor.prompt, "view": decor.view}
    rec.created(decor, snapshot, object_type="decor")
    rec.flush()
    return decor


@transaction.atomic
def update_decor(decor: Decor, actor: Any, *, data: dict[str, Any]) -> Decor:
    """The validated version stays in service whatever changes here."""
    _require_owner(actor, decor.collection)
    fresh = Decor.objects.select_for_update().get(pk=decor.pk)
    new: dict[str, Any] = {}
    if "name" in data:
        new["name"] = _name(decor.collection, data["name"], but=decor.pk)
    if "prompt" in data:
        new["prompt"] = _prompt(data["prompt"])
    if "landmarks" in data:
        marks = photo.parse(data["landmarks"])
        if marks is not None:
            if not fresh.base:
                raise ServiceError("invalid_landmarks", "There is no picture.")
            photo.placed(marks)  # refuses the impossible ones
        new["landmarks"] = marks
    if "view" in data:
        new["view"] = _view(decor.collection, data["view"])
    rec = ChangeRecorder(actor, decor.collection)
    for name, value in new.items():
        rec.field(fresh, name, getattr(fresh, name), value, object_type="decor")
        setattr(fresh, name, value)
    fresh.save()
    rec.flush()
    return fresh


@transaction.atomic
def delete_decor(decor: Decor, actor: Any) -> None:
    """Its cards keep their images and lose their decor (each one logged)."""
    collection = decor.collection
    _require_owner(actor, collection)
    rec = ChangeRecorder(actor, collection)
    for card in decor.cards.select_for_update():
        rec.field(
            card, "decor", decor.pk, None, object_type="flashcard", flashcard=card
        )
    decor.cards.update(decor=None)
    snapshot = {"name": decor.name, "prompt": decor.prompt, "view": decor.view}
    rec.action(decor, "delete", object_type="decor", before=snapshot)
    decor.delete()
    rec.flush()


def _raster(upload: Any) -> Any:
    content = clean_image(upload)
    if content.name.endswith(".svg"):
        raise ServiceError("image_format", "A JPEG, PNG or WebP image.")
    return content


@transaction.atomic
def set_base(decor: Decor, actor: Any, upload: Any | None) -> Decor:
    """The owner's own drawing in place of the computed field; None: back to it."""
    _require_owner(actor, decor.collection)
    content = _raster(upload) if upload is not None else None
    fresh = Decor.objects.select_for_update().get(pk=decor.pk)
    old = fresh.base.name or None
    marks = fresh.landmarks
    # The marks of another picture say nothing about this one.
    fresh.landmarks = None if content is None else photo.FLAT
    if content is None:
        fresh.base = ""
    else:
        fresh.base.save(content.name, content, save=False)
    fresh.save()
    rec = ChangeRecorder(actor, decor.collection)
    rec.field(fresh, "base", old, fresh.base.name or None, object_type="decor")
    rec.field(fresh, "landmarks", marks, fresh.landmarks, object_type="decor")
    rec.flush()
    return fresh


@transaction.atomic
def validate_image(image: DecorImage, actor: Any) -> Decor:
    """Put this version in service: the next scenes are drawn on it."""
    decor = Decor.objects.select_for_update().get(pk=image.decor_id)
    _require_owner(actor, decor.collection)
    if image.state != DecorImage.READY or not image.file:
        raise ServiceError("decor_image_not_ready", "This image is not finished.")
    rec = ChangeRecorder(actor, decor.collection)
    rec.field(decor, "current", decor.current_id, image.pk, object_type="decor")
    decor.current = image
    decor.save()
    rec.flush()
    return decor


@transaction.atomic
def delete_image(image: DecorImage, actor: Any) -> None:
    """For good: this version and its file. The images drawn on it stay. Without its
    version in service, a decor waits for another one to be validated."""
    decor = Decor.objects.select_for_update().get(pk=image.decor_id)
    _require_owner(actor, decor.collection)
    drawing = CardImage.objects.filter(decor_image=image, state=CardImage.RUNNING)
    if image.state == DecorImage.RUNNING or drawing.exists():
        raise ServiceError("image_running", "An image is still being made.", 409)
    rec = ChangeRecorder(actor, decor.collection)
    if decor.current_id == image.pk:
        rec.field(decor, "current", image.pk, None, object_type="decor")
        decor.current = None
        decor.save()
    name = image.file.name
    if name:
        rec.field(decor, "images", name, None, object_type="decor")
        # After the commit; an error there must not fail a deletion already made.
        transaction.on_commit(partial(default_storage.delete, name), robust=True)
    DecorImage.objects.filter(pk=image.pk).delete()
    rec.flush()


@transaction.atomic
def add_image(decor: Decor, actor: Any, upload: Any) -> DecorImage:
    """A finished version from a file (`set_image_prompts`), to validate."""
    _require_owner(actor, decor.collection)
    content = _raster(upload)
    with content.open() as f:
        problems = review.field_problems(decor.camera(), f.read())
    content.seek(0)
    view, land = decor.placed()
    row = DecorImage(
        decor=decor,
        text=decor.prompt,
        view=view,
        terrain=terrain.snapshot(land),
        base_name=decor.base.name or "",
        problems=problems,
        created_by=actor,
        finished_at=timezone.now(),
    )
    row.file.save(content.name, content, save=False)
    row.save()
    return row


def use_base(decor: Decor, actor: Any) -> DecorImage:
    """The owner's picture as it is, without Gemini: a version, to validate."""
    _require_owner(actor, decor.collection)
    attached = jobs.attachment(decor.base)
    if attached is None:
        raise ServiceError("invalid_decor", "There is no picture.")
    content = ContentFile(photo.framed(attached[0]), name="base.jpg")
    return add_image(decor, actor, content)


# --- drawing -----------------------------------------------------------------


@transaction.atomic
def start_decor(decor: Decor, actor: Any) -> DecorImage:
    _require_owner(actor, decor.collection)
    jobs.require_room(decor.collection)
    decor.refresh_from_db()  # under the lock: the text saved last
    if decor.images.filter(state=DecorImage.RUNNING).exists():
        raise jobs.already_running()
    view, land = decor.placed()
    row = DecorImage.objects.create(
        decor=decor,
        state=DecorImage.RUNNING,
        text=decor.prompt,
        view=view,
        terrain=terrain.snapshot(land),
        base_name=decor.base.name or "",
        model=settings.GEMINI_IMAGE_MODEL,
        created_by=actor,
    )
    pk = row.pk
    transaction.on_commit(lambda: spawn("flashcards-decor", lambda: _run(pk)))
    return row


def _run(pk: int) -> None:
    row = DecorImage.objects.select_related("decor__collection", "created_by").get(
        pk=pk
    )
    jobs.guarded(row, lambda: _draw(row), kind="generate_decor")


def _draw(row: DecorImage) -> None:
    decor = row.decor
    view = row.camera()
    if not row.base_name:
        assert view is not None  # noqa: S101 - no picture: drawn from its view
        base = (field.png(field.render(view)), "image/png")
    else:
        attached = jobs.attachment(decor.base)
        if attached is None:  # the drawing was removed meanwhile
            raise gemini.GeminiError("image_ai_refused")
        # The marks are on the part that is kept: it must not be cut differently.
        base = (photo.framed(attached[0]), "image/jpeg") if view else attached
    said = prompts.decor(
        decor.collection,
        row.text,
        photo=bool(row.base_name),
        places=legend.words(legend.places(view)),
    )
    result = gemini.generate(said, image=base)
    refresh_connection()
    jobs.bill(row.created_by, decor.collection, result, "generate_decor", "ok")
    content = jobs.cleaned(result, clean_generated)
    row.problems = review.field_problems(view, content.read())
    content.seek(0)
    row.model = result.model[:80]
    jobs.finish(row, content, ("problems",))


def scale_image(version: DecorImage) -> tuple[bytes, str] | None:
    """The same view with grey figures: how large a person is at each distance."""
    view = version.camera()
    if view is None or version.base_name:
        return None
    image = field.render(view, ghosts=True)
    return field.png(image), "image/png"


def preview(collection: Collection, view: Any, drawn: Any = None) -> bytes:
    """The drawing of a view while it is being chosen, or of a terrain (`drawn`) that
    is being changed; without a view, the whole of it."""
    land = terrain.of(collection) if drawn is None else terrain.parse(drawn)
    seen = field.View.parse(view or terrain.default_view(land), land)
    out = io.BytesIO()
    field.render(seen, width=960).save(out, "JPEG", quality=85)
    return out.getvalue()
