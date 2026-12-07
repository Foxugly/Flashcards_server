"""One row per Claude call: who, for which collection, what it cost in tokens."""

from __future__ import annotations

from django.conf import settings
from django.db import models


class AIUsage(models.Model):
    at = models.DateTimeField(auto_now_add=True, db_index=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )
    collection = models.ForeignKey(
        "collections_app.Collection",
        on_delete=models.SET_NULL,
        null=True,
        related_name="+",
    )
    kind = models.CharField(max_length=40)
    model = models.CharField(max_length=80)
    input_tokens = models.PositiveIntegerField(default=0)
    output_tokens = models.PositiveIntegerField(default=0)
    cache_read_tokens = models.PositiveIntegerField(default=0)
    cache_write_tokens = models.PositiveIntegerField(default=0)
    #: ok / refused / max_tokens / bad_output: every billed call is recorded.
    outcome = models.CharField(max_length=20, default="ok")

    class Meta:
        ordering = ["-at"]

    def __str__(self) -> str:
        return f"{self.kind} {self.model} {self.at:%Y-%m-%d %H:%M}"
