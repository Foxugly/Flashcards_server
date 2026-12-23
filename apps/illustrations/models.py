"""Every image a card had or was offered (upload, deck, Gemini).

`Flashcard.image` stays the only source of the displayed image: a row is « in use »
when its file is that one. A file is never copied when the card switches image.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone

from apps.cards.models import card_image_path


def gallery_path(instance: CardImage, filename: str) -> str:
    """Same directory and random names as `Flashcard.image`."""
    return card_image_path(instance.card, filename)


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
