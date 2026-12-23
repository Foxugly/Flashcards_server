"""`manage.py set_image_prompts <file.json> --collection <slug> --actor <owner email>`.

The file: `{"image_guidelines": "…", "image_avoid": "…", "image_plan": "plan.png",
"cards": {"<code>": "…"}}` (every key optional; the plan sits next to the file). Only
empty fields are filled, so a prompt edited in the SPA is kept; `--force` overwrites.
Every write goes through the services (change log)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import transaction

from apps.cards import services
from apps.cards.images import clean_image
from apps.cards.models import Flashcard
from apps.collections_app import services as coll_services
from apps.collections_app.errors import ServiceError
from apps.collections_app.models import Collection

COLLECTION_FIELDS = ("image_guidelines", "image_avoid")


def _new_plan(
    file: Path, name: Any, collection: Collection, force: bool
) -> SimpleUploadedFile | None:
    """The plan to write; None when absent, kept, or already the same image."""
    if not isinstance(name, str) or (collection.image_plan and not force):
        return None
    try:
        data = (file.parent / name).read_bytes()
    except OSError as exc:
        raise CommandError(f"Unreadable plan: {exc}") from exc
    if collection.image_plan:
        with collection.image_plan.open("rb") as f:
            current = f.read()
        if clean_image(SimpleUploadedFile(name, data)).read() == current:
            return None
    return SimpleUploadedFile(name, data)


class _DryRun(Exception):
    pass


class Command(BaseCommand):
    help = "Load illustration prompts (collection guidelines + one scene per card)."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("file", help="JSON file")
        parser.add_argument("--collection", required=True, help="Collection slug")
        parser.add_argument("--actor", required=True, help="Owner email (change log)")
        parser.add_argument("--force", action="store_true", help="Overwrite texts")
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
            data = json.loads(Path(opts["file"]).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise CommandError(f"Unreadable file: {exc}") from exc
        if not isinstance(data, dict):
            raise CommandError("The file must hold a JSON object.")
        prompts = data.get("cards") or {}
        if not isinstance(prompts, dict) or not all(
            isinstance(v, str) for v in prompts.values()
        ):
            raise CommandError('"cards" must map card codes to texts.')
        cards = {c.code: c for c in Flashcard.objects.filter(collection=collection)}
        unknown = sorted(set(prompts) - set(cards))
        if unknown:
            raise CommandError(f"Unknown cards: {', '.join(unknown)}")

        force, dry = opts["force"], opts["dry_run"]
        written: list[str] = []
        try:
            with transaction.atomic():
                patch = {
                    f: data[f]
                    for f in COLLECTION_FIELDS
                    if isinstance(data.get(f), str)
                    and data[f] != getattr(collection, f)
                    and (force or not getattr(collection, f))
                }
                if patch:
                    coll_services.update_collection(collection, actor, data=patch)
                    written += list(patch)
                for code in sorted(prompts, key=lambda k: cards[k].number):
                    card, text = cards[code], prompts[code]
                    if text == card.image_prompt or (card.image_prompt and not force):
                        continue
                    services.update_card(card, actor, data={"image_prompt": text})
                    written.append(code)
                # Last: a file written to the storage is not rolled back.
                plan = _new_plan(
                    Path(opts["file"]), data.get("image_plan"), collection, force
                )
                if plan is not None:
                    if not dry:
                        coll_services.set_image_plan(collection, actor, plan)
                    written.append("image_plan")
                if dry:
                    raise _DryRun
        except _DryRun:
            pass
        except ServiceError as exc:
            raise CommandError(f"{exc.code}: {exc}") from exc
        prefix = "[dry run] " if dry else ""
        if written:
            self.stdout.write(f"{prefix}written: {', '.join(written)}")
        self.stdout.write(f"{prefix}{len(written)} written")
