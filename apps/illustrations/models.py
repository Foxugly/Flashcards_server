"""Every image a card had or was offered (upload, deck, Gemini).

`Flashcard.image` stays the only source of the displayed image: a row is « in use »
when its file is that one. A file is never copied when the card switches image.
"""

from __future__ import annotations

import os
import uuid
from typing import Any

from django.conf import settings
from django.db import models
from django.db.models import Q, Value
from django.utils import timezone

from apps.cards.models import card_image_path
from apps.illustrations import field, photo, terrain


def gallery_path(instance: CardImage, filename: str) -> str:
    """Same directory and random names as `Flashcard.image`."""
    return card_image_path(instance.card, filename)


def decor_path(instance: Decor | DecorImage, filename: str) -> str:
    """A fresh name per file: nothing is ever overwritten."""
    decor = instance if isinstance(instance, Decor) else instance.decor
    ext = os.path.splitext(filename or "")[1].lower()
    return f"decors/{decor.collection_id}/{uuid.uuid4().hex}{ext}"


class Decor(models.Model):
    """An empty backdrop of the collection: the cards' scenes are drawn on it.

    Its field comes from `view` (a camera on the to-scale field, `field.View`), or from
    an image the owner sent (`base`). `current` is the version the owner validated: a
    new prompt or a new try changes nothing until it is validated in turn.
    """

    collection = models.ForeignKey(
        "collections_app.Collection", on_delete=models.CASCADE, related_name="decors"
    )
    name = models.CharField(max_length=80)
    prompt = models.TextField(blank=True, default="")
    view = models.JSONField(null=True, blank=True)
    base = models.FileField(upload_to=decor_path, blank=True, max_length=200)
    #: How `base` is measured (`photo.py`); None: nothing can be placed on it.
    landmarks = models.JSONField(null=True, blank=True)
    current = models.ForeignKey(
        "DecorImage", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    sort_order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["sort_order", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["collection", "name"], name="decor_name_unique"
            )
        ]

    def __str__(self) -> str:
        return self.name

    def placed(self) -> tuple[dict[str, float] | None, dict[str, Any]]:
        """Its camera and the terrain in front of it: the collection's, or the bare one
        of the owner's picture. No camera when that picture is not measured."""
        if self.base and self.landmarks:
            return photo.placed(self.landmarks)
        return None if self.base else self.view, terrain.of(self.collection)

    def camera(self) -> field.View | None:
        view, land = self.placed()
        return None if view is None else field.View.load(view, land)


class DecorImage(models.Model):
    """One version of a backdrop."""

    RUNNING, READY, FAILED = "running", "ready", "failed"
    STATES = [(RUNNING, RUNNING), (READY, READY), (FAILED, FAILED)]

    decor = models.ForeignKey(Decor, on_delete=models.CASCADE, related_name="images")
    file = models.FileField(upload_to=decor_path, blank=True, max_length=200)
    state = models.CharField(max_length=8, choices=STATES, default=READY)
    error = models.CharField(max_length=40, blank=True, default="")
    #: The decor's text and view when this version was made.
    text = models.TextField(blank=True, default="")
    view = models.JSONField(null=True, blank=True)
    #: The terrain it shows; None: the water-polo one (`terrain.DEFAULT`).
    terrain = models.JSONField(null=True, blank=True)
    #: The owner's drawing it was made from (its file name), "" with a view.
    base_name = models.CharField(max_length=200, blank=True, default="")
    #: What the automatic check found: `[{kind, severity, detail}]`.
    problems = models.JSONField(default=list, blank=True)
    model = models.CharField(max_length=80, blank=True, default="")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["decor"],
                condition=Q(state="running"),
                name="decorimage_one_running_per_decor",
            )
        ]

    def __str__(self) -> str:
        return f"{self.state} (decor {self.decor_id})"

    def camera(self) -> field.View | None:
        """On the terrain as it was; None for a picture that was not measured."""
        if self.view is None:
            return None
        return field.View.load(self.view, self.land())

    def land(self) -> dict[str, Any]:
        """The terrain it shows, as terrains are written now."""
        return terrain.upgraded(self.terrain or terrain.DEFAULT)

    def outdated(self) -> bool:
        """The decor or the terrain changed since."""
        decor = self.decor
        if self.text != decor.prompt or self.base_name != (decor.base.name or ""):
            return True
        view, land = decor.placed()
        if self.view != view:
            return True
        return view is not None and not terrain.same(self.land(), land)


class CardImage(models.Model):
    DECK, UPLOAD, GENERATED, RETOUCHED = "deck", "upload", "generated", "retouched"
    ORIGINS = [
        (DECK, DECK),
        (UPLOAD, UPLOAD),
        (GENERATED, GENERATED),
        (RETOUCHED, RETOUCHED),
    ]
    RUNNING, READY, FAILED = "running", "ready", "failed"
    STATES = [(RUNNING, RUNNING), (READY, READY), (FAILED, FAILED)]
    OK, DOUBT = "ok", "doubt"
    REVIEWS = [(OK, OK), (DOUBT, DOUBT)]

    card = models.ForeignKey(
        "cards.Flashcard", on_delete=models.CASCADE, related_name="images"
    )
    #: Empty until the image is ready.
    file = models.FileField(upload_to=gallery_path, blank=True, max_length=200)
    origin = models.CharField(max_length=10, choices=ORIGINS)
    state = models.CharField(max_length=8, choices=STATES, default=READY)
    #: Error code of a failed attempt (never the provider's message).
    error = models.CharField(max_length=40, blank=True, default="")
    #: The image a retouch started from.
    parent = models.ForeignKey(
        "self", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    scene = models.TextField(blank=True, default="")
    instruction = models.TextField(blank=True, default="")
    #: The full text sent to the model.
    prompt = models.TextField(blank=True, default="")
    model = models.CharField(max_length=80, blank=True, default="")
    #: The backdrop version it was drawn on.
    decor_image = models.ForeignKey(
        DecorImage, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    #: The card's markers when it was made.
    markers = models.JSONField(
        default=list, blank=True, db_default=Value([], models.JSONField())
    )
    #: The automatic check: "" = not checked, ok, or doubt (see `problems`).
    #: `db_default`: the previous release still inserts rows during a deploy.
    review = models.CharField(
        max_length=8, choices=REVIEWS, blank=True, default="", db_default=""
    )
    problems = models.JSONField(
        default=list, blank=True, db_default=Value([], models.JSONField())
    )
    #: SHA-256 of the deck file (`deck` rows only).
    source_sha256 = models.CharField(max_length=64, blank=True, default="")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["card"],
                condition=Q(state="running"),
                name="cardimage_one_running_per_card",
            )
        ]

    def __str__(self) -> str:
        return f"{self.origin} {self.state} (card {self.card_id})"

    @property
    def is_svg(self) -> bool:
        return self.file.name.lower().endswith(".svg") if self.file else False


class ImageBatch(models.Model):
    """Several cards illustrated in the background (`batches.py`)."""

    RUNNING, DONE, STOPPED, FAILED = "running", "done", "stopped", "failed"
    STATES = [(s, s) for s in (RUNNING, DONE, STOPPED, FAILED)]

    collection = models.ForeignKey(
        "collections_app.Collection",
        on_delete=models.CASCADE,
        related_name="image_batches",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    #: Last sign of life of its threads.
    heartbeat = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)
    state = models.CharField(max_length=8, choices=STATES, default=RUNNING)

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["collection"],
                condition=Q(state="running"),
                name="imagebatch_one_running_per_collection",
            )
        ]

    def __str__(self) -> str:
        return f"batch {self.pk} {self.state}"


class ImageBatchItem(models.Model):
    """One card of a batch. `held`: its scene contradicts its context (`problems`)."""

    WAITING, RUNNING, DONE = "waiting", "running", "done"
    HELD, FAILED = "held", "failed"
    STATES = [(s, s) for s in (WAITING, RUNNING, DONE, HELD, FAILED)]

    batch = models.ForeignKey(
        ImageBatch, on_delete=models.CASCADE, related_name="items"
    )
    card = models.ForeignKey(
        "cards.Flashcard", on_delete=models.CASCADE, related_name="+"
    )
    state = models.CharField(max_length=8, choices=STATES, default=WAITING)
    error = models.CharField(max_length=40, blank=True, default="")
    problems = models.JSONField(default=list, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["pk"]

    def __str__(self) -> str:
        return f"{self.state} (card {self.card_id})"
