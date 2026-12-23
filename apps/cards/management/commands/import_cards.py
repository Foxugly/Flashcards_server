"""`manage.py import_cards <deck dir> --collection <slug> --actor <owner email>`."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError, CommandParser

from apps.cards.importer import DeckError, import_deck
from apps.collections_app.models import Collection


class Command(BaseCommand):
    help = (
        "Create or update the cards of a deck (cards.json + illustrations), keyed on "
        "the card id. Re-runnable; --dry-run shows what would change."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("deck", help="Directory holding cards.json")
        parser.add_argument("--collection", required=True, help="Collection slug")
        parser.add_argument("--actor", required=True, help="Owner email (change log)")
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args: Any, **opts: Any) -> None:
        collection = Collection.objects.filter(slug=opts["collection"]).first()
        if collection is None:
            raise CommandError(f"No collection {opts['collection']!r}.")
        actor = (
            get_user_model()
            .objects.filter(email=opts["actor"].strip().lower(), is_active=True)
            .first()
        )
        if actor is None:
            raise CommandError(f"No active account {opts['actor']!r}.")
        try:
            report = import_deck(
                Path(opts["deck"]), collection, actor, dry_run=opts["dry_run"]
            )
        except DeckError as exc:
            raise CommandError(str(exc)) from exc
        prefix = "[dry run] " if opts["dry_run"] else ""
        for code, fields in report.updated.items():
            self.stdout.write(f"{prefix}{code}: {', '.join(fields)}")
        if report.skipped_archived:
            self.stdout.write(
                f"{prefix}archived, skipped: {', '.join(report.skipped_archived)}"
            )
        if report.kept:
            self.stdout.write(f"{prefix}chosen image kept: {', '.join(report.kept)}")
        self.stdout.write(
            f"{prefix}created {len(report.created)}, updated {len(report.updated)}, "
            f"unchanged {report.unchanged}, images {len(report.images)}, "
            f"categories created {len(report.categories_created)}"
        )
