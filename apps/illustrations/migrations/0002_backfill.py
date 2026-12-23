"""The gallery of the existing cards: the current image, then the older ones the
change log names, when the file is still there. Safe to run twice."""

from django.core.files.storage import default_storage
from django.db import migrations


def backfill(apps, schema_editor):
    Flashcard = apps.get_model("cards", "Flashcard")
    ChangeLog = apps.get_model("audit", "ChangeLog")
    CardImage = apps.get_model("illustrations", "CardImage")
    known = set(CardImage.objects.exclude(file="").values_list("card_id", "file"))
    for card in Flashcard.objects.all().iterator():
        #: file name -> when and by whom it became the card's image, if known
        names = {}
        logs = ChangeLog.objects.filter(
            flashcard_id=card.pk, object_type="flashcard", field="image"
        ).order_by("pk")
        for before, after, at, actor_id in logs.values_list(
            "before", "after", "at", "actor_id"
        ):
            if before:
                names.setdefault(before, (card.created_at, card.created_by_id))
            if after:
                names[after] = (at, actor_id)
        current = card.image.name if card.image else ""
        if current:
            names.setdefault(current, (card.created_at, card.created_by_id))
        for name, (at, actor_id) in names.items():
            if (card.pk, name) in known or not default_storage.exists(name):
                continue
            sha = card.image_source_sha256 if name == current else ""
            # The current image without a fingerprint was chosen by hand (upload):
            # that is what protects it from the next import.
            from_deck = bool(sha) or (name != current and name.endswith(".svg"))
            CardImage.objects.create(
                card_id=card.pk,
                file=name,
                origin="deck" if from_deck else "upload",
                state="ready",
                source_sha256=sha,
                created_by_id=actor_id,
                created_at=at,
                finished_at=at,
            )


class Migration(migrations.Migration):
    dependencies = [
        ("illustrations", "0001_initial"),
        ("audit", "0003_alter_changelog_object_type"),
    ]

    operations = [migrations.RunPython(backfill, migrations.RunPython.noop)]
