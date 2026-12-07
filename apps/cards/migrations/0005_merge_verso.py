"""Merge the sanction and the rule reference into the explanation (every language),
logged in the change log under the collection owner."""

import uuid

from django.db import migrations

from apps.cards.verso import merge_verso


def merge(apps, schema_editor):
    Flashcard = apps.get_model("cards", "Flashcard")
    Text = apps.get_model("cards", "FlashcardTranslation")
    Member = apps.get_model("collections_app", "CollectionMember")
    ChangeLog = apps.get_model("audit", "ChangeLog")
    owners = dict(Member.objects.filter(role="owner").values_list("collection_id", "user_id"))
    request_id = uuid.uuid4()
    rows = []
    for card in Flashcard.objects.all().iterator():
        for text in Text.objects.filter(master=card):
            after = merge_verso(
                text.explanation, text.sanction, card.reference, text.language_code
            )
            if after == text.explanation:
                continue
            rows.append(
                ChangeLog(
                    actor_id=owners[card.collection_id],
                    collection_id=card.collection_id,
                    flashcard_id=card.pk,
                    flashcard_code=card.code,
                    object_type="flashcard",
                    object_id=card.pk,
                    action="update",
                    language=text.language_code,
                    field="explanation",
                    before=text.explanation,
                    after=after,
                    request_id=request_id,
                )
            )
            text.explanation = after
            text.save(update_fields=["explanation"])
    ChangeLog.objects.bulk_create(rows)


class Migration(migrations.Migration):
    dependencies = [
        ("cards", "0004_image_prompts"),
        ("collections_app", "0006_image_prompts"),
        ("audit", "0002_append_only_trigger"),
    ]

    operations = [migrations.RunPython(merge, migrations.RunPython.noop)]
