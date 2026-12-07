"""Reference documents of a collection (kept as Markdown) and the checks of its
cards against them."""

from __future__ import annotations

from django.conf import settings
from django.db import models


class ReferenceDocument(models.Model):
    """A rulebook, kept as the Markdown Claude transcribed from the upload; the
    uploaded file itself is not stored."""

    CONVERTING, READY, FAILED = "converting", "ready", "failed"
    STATES = [(CONVERTING, CONVERTING), (READY, READY), (FAILED, FAILED)]

    collection = models.ForeignKey(
        "collections_app.Collection", on_delete=models.CASCADE, related_name="documents"
    )
    title = models.CharField(max_length=200)
    language = models.CharField(max_length=2)
    source_name = models.CharField(max_length=255)
    source_sha256 = models.CharField(max_length=64)
    pages = models.PositiveIntegerField(default=0)
    state = models.CharField(max_length=12, choices=STATES, default=CONVERTING)
    #: Pages transcribed so far (progress while converting).
    pages_done = models.PositiveIntegerField(default=0)
    error = models.CharField(max_length=500, blank=True)
    markdown = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["created_at", "pk"]

    def __str__(self) -> str:
        return self.title


class CheckRun(models.Model):
    """One launch of the check, on one card or on the whole collection."""

    RUNNING, DONE, FAILED = "running", "done", "failed"
    STATES = [(RUNNING, RUNNING), (DONE, DONE), (FAILED, FAILED)]

    collection = models.ForeignKey(
        "collections_app.Collection",
        on_delete=models.CASCADE,
        related_name="check_runs",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    #: Updated after every card: a run silent for long died with its worker.
    heartbeat = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    state = models.CharField(max_length=10, choices=STATES, default=RUNNING)
    card_ids = models.JSONField(default=list)
    total = models.PositiveIntegerField(default=0)
    done = models.PositiveIntegerField(default=0)
    ok = models.PositiveIntegerField(default=0)
    doubts = models.PositiveIntegerField(default=0)
    errors = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["-created_at", "-pk"]

    def __str__(self) -> str:
        return f"check {self.pk} ({self.done}/{self.total})"


class CardCheck(models.Model):
    OK, DOUBT, ERROR = "ok", "doubt", "error"
    VERDICTS = [(OK, OK), (DOUBT, DOUBT), (ERROR, ERROR)]

    run = models.ForeignKey(CheckRun, on_delete=models.CASCADE, related_name="checks")
    card = models.ForeignKey(
        "cards.Flashcard", on_delete=models.CASCADE, related_name="checks"
    )
    at = models.DateTimeField(auto_now_add=True)
    verdict = models.CharField(max_length=8, choices=VERDICTS)
    #: [{language, field, article, problem}]
    issues = models.JSONField(default=list)
    #: The card moved back to the initial status because of this check.
    moved_to_draft = models.BooleanField(default=False)

    class Meta:
        ordering = ["-at", "-pk"]
        indexes = [models.Index(fields=["card", "-at"], name="cardcheck_card_at")]

    def __str__(self) -> str:
        return f"{self.card_id}: {self.verdict}"
