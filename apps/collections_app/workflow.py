"""Workflow helpers (spec §4bis): defaults, initial status, who may move a card."""

from __future__ import annotations

from typing import Any

from django.db import transaction

from apps.collections_app.models import CardStatus, Collection, StatusTransition
from apps.collections_app.permissions import is_owner, membership

#: key, sort_order, colour, initial, allows_active, names
DEFAULT_STATUSES = [
    (
        "draft",
        10,
        "#64748B",
        True,
        False,
        {"fr": "Brouillon", "nl": "Concept", "en": "Draft"},
    ),
    (
        "to_validate",
        20,
        "#D97706",
        False,
        False,
        {"fr": "À valider", "nl": "Te valideren", "en": "To validate"},
    ),
    (
        "validated",
        30,
        "#059669",
        False,
        True,
        {"fr": "Validé", "nl": "Gevalideerd", "en": "Validated"},
    ),
]

#: from, to, button labels
DEFAULT_TRANSITIONS = [
    (
        "draft",
        "to_validate",
        {
            "fr": "Envoyer en validation",
            "nl": "Ter validatie sturen",
            "en": "Send for validation",
        },
    ),
    (
        "to_validate",
        "validated",
        {"fr": "Valider", "nl": "Valideren", "en": "Validate"},
    ),
    (
        "to_validate",
        "draft",
        {
            "fr": "Renvoyer en brouillon",
            "nl": "Terug naar concept",
            "en": "Back to draft",
        },
    ),
    (
        "validated",
        "draft",
        {
            "fr": "Renvoyer en brouillon",
            "nl": "Terug naar concept",
            "en": "Back to draft",
        },
    ),
]


@transaction.atomic
def install_default_workflow(collection: Collection) -> None:
    """Create the default statuses and transitions; no-op if any status exists."""
    if collection.statuses.exists():
        return
    by_key: dict[str, CardStatus] = {}
    for key, order, color, initial, allows_active, names in DEFAULT_STATUSES:
        status = CardStatus(
            collection=collection,
            key=key,
            sort_order=order,
            color=color,
            is_initial=initial,
            allows_active=allows_active,
        )
        for lang, name in names.items():
            status.set_current_language(lang)
            status.name = name
        status.save()
        by_key[key] = status
    for source, target, labels in DEFAULT_TRANSITIONS:
        t = StatusTransition(
            collection=collection, from_status=by_key[source], to_status=by_key[target]
        )
        for lang, label in labels.items():
            t.set_current_language(lang)
            t.label = label
        t.save()


def initial_status(collection: Collection) -> CardStatus:
    return collection.statuses.get(is_initial=True)


def can_take(user: Any, transition: StatusTransition) -> bool:
    if transition.allowed_roles == StatusTransition.OWNER:
        return is_owner(user, transition.collection)
    return getattr(user, "is_superuser", False) or (
        membership(user, transition.collection) is not None
    )


def allowed_transitions(user: Any, card: Any) -> list[StatusTransition]:
    """Transitions out of the card's status that `user` may take."""
    candidates = StatusTransition.objects.filter(
        collection_id=card.collection_id, from_status_id=card.status_id
    ).select_related("to_status", "collection")
    return [t for t in candidates if can_take(user, t)]
