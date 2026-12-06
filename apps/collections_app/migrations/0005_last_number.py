"""next_number (next free) → last_number (last given). The cards migration fills
last_number from the card numbers it computes."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("collections_app", "0004_import_fields")]

    operations = [
        migrations.AddField(
            model_name="collection",
            name="last_number",
            field=models.PositiveIntegerField(default=0),
        ),
        migrations.RemoveField(model_name="collection", name="next_number"),
    ]
