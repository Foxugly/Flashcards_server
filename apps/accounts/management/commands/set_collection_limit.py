from __future__ import annotations

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError, CommandParser


class Command(BaseCommand):
    help = "Set how many collections an account may own (spec §11)."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("email")
        parser.add_argument("limit", type=int)

    def handle(self, *args: object, **options: object) -> None:
        email = str(options["email"]).strip().lower()
        limit = int(options["limit"])  # type: ignore[call-overload]
        if limit < 0:
            raise CommandError("The limit cannot be negative.")
        updated = (
            get_user_model().objects.filter(email=email).update(max_collections=limit)
        )
        if not updated:
            raise CommandError(f"No account {email!r}.")
        self.stdout.write(
            self.style.SUCCESS(f"{email} may now own {limit} collection(s).")
        )
