from __future__ import annotations

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import transaction

from apps.collections_app.models import Collection, CollectionMember
from apps.collections_app.workflow import install_default_workflow


class Command(BaseCommand):
    help = "Create a collection and its owner (an existing, confirmed account)."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--slug", required=True)
        parser.add_argument("--prefix", required=True)
        parser.add_argument("--owner", required=True, help="owner's email")
        parser.add_argument("--name-fr", required=True)
        parser.add_argument("--languages", default="fr,nl,en")

    def handle(self, *args: object, **o: object) -> None:
        email = str(o["owner"]).strip().lower()
        owner = (
            get_user_model().objects.filter(email=email, email_confirmed=True).first()
        )
        if owner is None:
            raise CommandError(f"No confirmed account for {email!r}.")
        collection = Collection(
            slug=str(o["slug"]),
            code_prefix=str(o["prefix"]),
            languages=[c.strip() for c in str(o["languages"]).split(",") if c.strip()],
        )
        collection.set_current_language("fr")
        collection.name = str(o["name_fr"])
        collection.full_clean()
        with transaction.atomic():
            collection.save()
            CollectionMember.objects.create(
                collection=collection, user=owner, role=CollectionMember.OWNER
            )
            install_default_workflow(collection)
        self.stdout.write(
            self.style.SUCCESS(f"Collection {collection.slug!r} created.")
        )
