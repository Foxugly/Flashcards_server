"""The games of players with an account (a game without account is not kept)."""

from __future__ import annotations

from django.conf import settings
from django.db import models


class Game(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="games"
    )
    collection = models.ForeignKey(
        "collections_app.Collection", on_delete=models.CASCADE, related_name="games"
    )
    #: Cards dealt.
    total = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["user", "collection"], name="game_user_coll"),
        ]

    def __str__(self) -> str:
        return f"Game#{self.pk} of {self.user_id}"


class GameAnswer(models.Model):
    """The first answer given to a card of a game."""

    game = models.ForeignKey(Game, on_delete=models.CASCADE, related_name="answers")
    card = models.ForeignKey(
        "cards.Flashcard", on_delete=models.CASCADE, related_name="+"
    )
    correct = models.BooleanField()
    answered_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["game", "card"], name="game_card_once"),
        ]

    def __str__(self) -> str:
        return f"{self.card_id} in game {self.game_id}"


class CardMark(models.Model):
    """A question an account wants to see again."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+"
    )
    card = models.ForeignKey(
        "cards.Flashcard", on_delete=models.CASCADE, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "card"], name="mark_once"),
        ]

    def __str__(self) -> str:
        return f"{self.card_id} marked by {self.user_id}"


class CardReport(models.Model):
    """A mistake a player saw on a card. The team never learns who reported it."""

    card = models.ForeignKey(
        "cards.Flashcard", on_delete=models.CASCADE, related_name="reports"
    )
    #: None: a guest. Only used to keep one open report per account and card.
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    comment = models.TextField(max_length=1000, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    handled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "card"],
                condition=models.Q(handled_at__isnull=True),
                name="one_open_report",
            ),
        ]

    def __str__(self) -> str:
        return f"Report#{self.pk} on {self.card_id}"
