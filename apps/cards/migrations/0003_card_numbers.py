"""Card numbers: each card gets the number its code ends with (`WP-086` → 86);
a code without one gets the next number after the collection's highest. The
collection's last_number becomes its highest card number."""

from django.db import migrations, models
from django.db.models import Max, Q


def _number(code):
    _, sep, digits = str(code).rpartition("-")
    return int(digits) if sep and digits.isdigit() and int(digits) > 0 else None


def fill(apps, schema_editor):
    Flashcard = apps.get_model("cards", "Flashcard")
    Collection = apps.get_model("collections_app", "Collection")
    for collection in Collection.objects.all():
        cards = list(Flashcard.objects.filter(collection=collection).order_by("pk"))
        used, pending = set(), []
        for card in cards:
            n = _number(card.code)
            if n is None or n in used:
                pending.append(card)
                continue
            used.add(n)
            Flashcard.objects.filter(pk=card.pk).update(number=n)
        top = max(used, default=0)
        for card in pending:
            top += 1
            Flashcard.objects.filter(pk=card.pk).update(number=top)
        last = Flashcard.objects.filter(collection=collection).aggregate(m=Max("number"))["m"] or 0
        Collection.objects.filter(pk=collection.pk).update(last_number=last)


class Migration(migrations.Migration):
    dependencies = [
        ("cards", "0002_import_fields"),
        ("collections_app", "0005_last_number"),
    ]

    operations = [
        migrations.AddField(
            model_name="flashcard",
            name="number",
            field=models.PositiveIntegerField(null=True),
        ),
        migrations.RunPython(fill, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="flashcard",
            name="number",
            field=models.PositiveIntegerField(),
        ),
        migrations.AlterModelOptions(
            name="flashcard", options={"ordering": ["collection_id", "number"]}
        ),
        migrations.AddConstraint(
            model_name="flashcard",
            constraint=models.UniqueConstraint(
                fields=("collection", "number"), name="card_number_unique"
            ),
        ),
        migrations.AddConstraint(
            model_name="flashcard",
            constraint=models.CheckConstraint(
                condition=Q(number__gte=1), name="card_number_min_1"
            ),
        ),
    ]
