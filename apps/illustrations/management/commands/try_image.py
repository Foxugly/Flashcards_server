"""Draw a card's saved scene with a chosen image service, into a file.

To compare services before switching: the card and its gallery do not change, and
Claude does not check the image. The call is billed and recorded as usual.

    manage.py try_image WP-004 --collection reglement-wp --actor <email> \
        --provider openai --output /tmp/try.jpg
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from apps.accounts.models import User
from apps.ai import images
from apps.ai.image_types import ImageAIError
from apps.cards.models import Flashcard
from apps.collections_app.errors import ServiceError
from apps.illustrations import jobs, services


class Command(BaseCommand):
    help = "Draw a card's scene into a file, with a chosen image service (billed)."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("card", help="Card code")
        parser.add_argument("--collection", required=True, help="Collection slug")
        parser.add_argument("--actor", required=True, help="Email of a member")
        parser.add_argument("--provider", required=True, choices=["openai", "gemini"])
        parser.add_argument("--output", required=True, help="File to write")

    def handle(self, *args: Any, **opts: Any) -> None:
        card = Flashcard.objects.filter(
            collection__slug=opts["collection"], code=opts["card"]
        ).first()
        actor = User.objects.filter(email__iexact=opts["actor"]).first()
        if card is None or actor is None:
            raise CommandError("No such card or user.")
        try:
            row = services.prepared(card, actor)
            image, plan = services.sources(row)
            result = images.generate(
                row.prompt, image=image, plan=plan, provider=opts["provider"]
            )
        except ServiceError as exc:
            raise CommandError(exc.detail) from exc
        except ImageAIError as exc:
            if exc.usage is not None:
                jobs.bill(actor, card.collection, exc.usage, "try_image", "refused")
            raise CommandError(f"{exc.code} (see the log)") from exc
        jobs.bill(actor, card.collection, result, "try_image", "ok")
        Path(opts["output"]).write_bytes(result.data)
        self.stdout.write(
            f"{opts['output']}: {result.model}, {result.input_tokens} tokens in, "
            f"{result.output_tokens} out"
        )
