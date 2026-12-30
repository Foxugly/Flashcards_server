"""The player mode: who may play, the cards dealt, the answers.

A player only ever gets published cards (`active`), and the right answer only
after choosing one. The team may also try the drafts; those games are not kept.
"""

from __future__ import annotations

import random
from typing import Any

from django.db.models import Count, Exists, OuterRef, Prefetch, Q, QuerySet
from django.http import Http404
from django.utils import timezone
from rest_framework.request import Request

from apps.api_auth.policy import mfa_required, token_has_mfa
from apps.cards.models import Answer, Flashcard
from apps.collections_app.errors import ServiceError
from apps.collections_app.models import Collection
from apps.collections_app.permissions import can_edit
from apps.play.models import CardMark, CardReport, Game, GameAnswer

HISTORY = 10
#: Guests may report too: past this, a card says enough.
MAX_OPEN_REPORTS = 20


def can_preview(request: Request, collection: Collection) -> bool:
    user = request.user
    if not can_edit(user, collection):
        return False
    return not mfa_required(user) or token_has_mfa(request)


def open_to(user: Any) -> list[str]:
    if user.is_authenticated:
        return [Collection.PLAY_PUBLIC, Collection.PLAY_ACCOUNT]
    return [Collection.PLAY_PUBLIC]


def collection_for(request: Request, slug: str) -> Collection:
    """404 when closed; 403 `play_account_required` when signing in is enough."""
    c = (
        Collection.objects.prefetch_related("translations", "categories__translations")
        .filter(slug=slug)
        .first()
    )
    if c is None:
        raise Http404
    if c.play_access in open_to(request.user) or can_preview(request, c):
        return c
    if c.play_access == Collection.PLAY_ACCOUNT:
        raise ServiceError("play_account_required", "Sign in to play.", status=403)
    raise Http404


def playable(collection: Collection, *, drafts: bool) -> QuerySet[Flashcard]:
    answers = Answer.objects.filter(flashcard=OuterRef("pk"))
    cards = Flashcard.objects.filter(
        Exists(answers.filter(is_correct=True)),
        Exists(answers.filter(is_correct=False)),
        collection=collection,
        archived_at__isnull=True,
    )
    return cards if drafts else cards.filter(active=True)


def groups(collection: Collection, *, drafts: bool) -> list[dict[str, Any]]:
    """How many cards per category and level, so that a choice shows its size."""
    return list(
        playable(collection, drafts=drafts)
        .order_by()
        .values("level", "category_id")
        .annotate(
            count=Count("pk", filter=Q(active=True)),
            drafts=Count("pk", filter=Q(active=False)),
        )
        .order_by("category_id", "level")
    )


def history(collection: Collection, user: Any) -> list[Game]:
    if not user.is_authenticated:
        return []
    return list(_scored(user).filter(collection=collection)[:HISTORY])


def marked(collection: Collection, user: Any, *, drafts: bool) -> list[str]:
    if not user.is_authenticated:
        return []
    marks = CardMark.objects.filter(user=user, card=OuterRef("pk"))
    cards = playable(collection, drafts=drafts).filter(Exists(marks))
    return list(cards.values_list("code", flat=True))


def set_mark(request: Request, collection: Collection, code: str, *, on: bool) -> None:
    drafts = can_preview(request, collection)
    card = playable(collection, drafts=drafts).filter(code=code).first()
    if card is None:
        raise Http404
    if on:
        CardMark.objects.get_or_create(user=request.user, card=card)
    else:
        CardMark.objects.filter(user=request.user, card=card).delete()


def report(request: Request, collection: Collection, code: str, comment: str) -> None:
    drafts = can_preview(request, collection)
    card = playable(collection, drafts=drafts).filter(code=code).first()
    if card is None:
        raise Http404
    waiting = CardReport.objects.filter(card=card, handled_at__isnull=True)
    if request.user.is_authenticated:
        if waiting.filter(user=request.user).update(comment=comment):
            return
        if waiting.count() < MAX_OPEN_REPORTS:
            CardReport.objects.get_or_create(
                user=request.user,
                card=card,
                handled_at=None,
                defaults={"comment": comment},
            )
    elif waiting.count() < MAX_OPEN_REPORTS:
        CardReport.objects.create(card=card, comment=comment)


def handle_reports(card: Flashcard, ids: list[int]) -> None:
    """Only those the team read: one may have arrived since."""
    CardReport.objects.filter(card=card, pk__in=ids, handled_at__isnull=True).update(
        handled_at=timezone.now()
    )


def _scored(user: Any) -> QuerySet[Game]:
    return (
        Game.objects.filter(user=user)
        .annotate(
            answered=Count("answers"),
            right=Count("answers", filter=Q(answers__correct=True)),
        )
        .filter(answered__gt=0)
    )


def played(user: Any) -> list[Collection]:
    """The collections this account played and may still play."""
    return list(
        Collection.objects.filter(
            Exists(
                GameAnswer.objects.filter(
                    game__collection=OuterRef("pk"), game__user=user
                )
            ),
            play_access__in=open_to(user),
        ).prefetch_related("translations")
    )


def start(
    request: Request, collection: Collection, choice: dict[str, Any]
) -> tuple[Game | None, list[Flashcard]]:
    drafts = bool(choice.get("drafts")) and can_preview(request, collection)
    cards = playable(collection, drafts=drafts)
    if choice.get("codes"):
        cards = cards.filter(code__in=choice["codes"])
    if choice.get("categories"):
        cards = cards.filter(category_id__in=choice["categories"])
    if choice.get("levels"):
        cards = cards.filter(level__in=choice["levels"])
    ids = list(cards.order_by().values_list("pk", flat=True))
    if not ids:
        raise ServiceError("play_empty", "No card matches this choice.")
    random.shuffle(ids)
    ids = ids[: choice.get("count") or len(ids)]
    found = Flashcard.objects.prefetch_related(
        "translations",
        Prefetch("answers", Answer.objects.prefetch_related("translations")),
    ).in_bulk(ids)
    game = None
    if request.user.is_authenticated and not drafts:
        game = Game.objects.create(
            user=request.user, collection=collection, total=len(ids)
        )
    return game, [found[pk] for pk in ids]


def answer(
    request: Request, collection: Collection, data: dict[str, Any]
) -> dict[str, Any]:
    card = (
        playable(collection, drafts=can_preview(request, collection))
        .prefetch_related("translations", "answers")
        .filter(code=data["code"])
        .first()
    )
    if card is None:
        raise Http404
    options = {a.pk: a.is_correct for a in card.answers.all()}
    chosen = set(data["answers"])
    if not chosen <= options.keys():
        raise Http404
    right = [pk for pk, ok in options.items() if ok]
    # All the right answers and nothing else.
    correct = chosen == set(right)
    if data.get("game"):
        game = (
            Game.objects.filter(
                pk=data["game"], collection=collection, user=request.user
            ).first()
            if request.user.is_authenticated
            else None
        )
        if game is None:
            raise Http404
        # Only published cards are scored; a second answer changes nothing.
        if card.active and game.answers.count() < game.total:
            GameAnswer.objects.get_or_create(
                game=game, card=card, defaults={"correct": correct}
            )
    return {
        "correct": correct,
        "right": right,
        "card": card,
    }
