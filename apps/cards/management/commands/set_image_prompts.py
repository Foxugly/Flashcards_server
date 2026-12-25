"""`manage.py set_image_prompts <file.json> --collection <slug> --actor <owner email>`.

The file: `{"image_guidelines": "…", "image_avoid": "…", "image_plan": "plan.png",
"decors": [{"name", "view", "prompt", "image"}], "cards": {"<code>": "…"},
"card_decors": {"<code>": "<decor name>"}}` (every key optional; the images sit next to
the file). Only empty fields are filled, so a prompt edited in the SPA is kept;
`--force` overwrites. A decor's image is only added: the owner validates it in the SPA.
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
from apps.illustrations import decors as decor_services
from apps.illustrations.models import Decor, DecorImage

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


class _Cards(dict[str, Flashcard]):
    """By code; a code padded otherwise (WP-06 for WP-006) means the same number."""

    def __init__(self, collection: Collection) -> None:
        cards = list(Flashcard.objects.filter(collection=collection))
        super().__init__({c.code: c for c in cards})
        self._prefix = f"{collection.code_prefix}-"
        self._numbers = {c.number: c for c in cards}

    def by_code(self, texts: dict[str, str]) -> dict[str, str]:
        found, unknown = {}, []
        for code, text in texts.items():
            digits = code.removeprefix(self._prefix)
            card = self.get(code) or (
                self._numbers.get(int(digits)) if digits.isdecimal() else None
            )
            if card is None:
                unknown.append(code)
            else:
                found[card.code] = text
        if unknown:
            raise CommandError(f"Unknown cards: {', '.join(sorted(unknown))}")
        return found


def _cards_map(data: dict[str, Any], key: str) -> dict[str, str]:
    texts = data.get(key) or {}
    if not isinstance(texts, dict) or not all(
        isinstance(v, str) for v in texts.values()
    ):
        raise CommandError(f'"{key}" must map card codes to texts.')
    return texts


def _load_decors(
    file: Path, items: Any, collection: Collection, actor: Any, force: bool, dry: bool
) -> list[str]:
    """Create the missing decors; complete (or, forced, overwrite) the others."""
    written = []
    for item in items or []:
        try:
            wanted = {k: item[k] for k in ("name", "prompt", "view")}
            data = (file.parent / item["image"]).read_bytes()
        except (OSError, KeyError, TypeError) as exc:
            raise CommandError(f"Unreadable decor: {exc!r}") from exc
        decor = collection.decors.filter(name=wanted["name"]).first()
        if decor is None:
            decor = decor_services.create_decor(collection, actor, **wanted)
            written.append(f"decor {decor.name}")
        elif force:
            before = (decor.prompt, decor.view)
            decor = decor_services.update_decor(decor, actor, data=wanted)
            if (decor.prompt, decor.view) != before:
                written.append(f"decor {decor.name}")
        upload = SimpleUploadedFile(Path(item["image"]).name, data)
        if _brings_an_image(decor, upload, force):
            if not dry:  # a file written to the storage is not rolled back
                decor_services.add_image(decor, actor, upload)
            written.append(f"image of {decor.name} (to validate)")
    return written


def _brings_an_image(decor: Decor, upload: SimpleUploadedFile, force: bool) -> bool:
    last = decor.images.filter(state=DecorImage.READY).first()
    if last is None:
        return True
    if not force:
        return False
    with last.file.open("rb") as f:
        current = f.read()
    new = clean_image(upload).read()
    upload.seek(0)
    return new != current or (last.text, last.view) != (decor.prompt, decor.view)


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
        cards = _Cards(collection)
        prompts = cards.by_code(_cards_map(data, "cards"))
        card_decors = cards.by_code(_cards_map(data, "card_decors"))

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
                written += _load_decors(
                    Path(opts["file"]),
                    data.get("decors"),
                    collection,
                    actor,
                    force,
                    dry,
                )
                named = {d.name: d.pk for d in collection.decors.all()}
                for code, name in card_decors.items():
                    card = Flashcard.objects.get(pk=cards[code].pk)
                    if name not in named:
                        raise CommandError(f"Unknown decor: {name}")
                    if card.decor_id == named[name] or (card.decor_id and not force):
                        continue
                    services.update_card(card, actor, data={"decor": named[name]})
                    written.append(f"decor of {code}")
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
