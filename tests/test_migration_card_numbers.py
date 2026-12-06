"""The card-number migration on existing data (prod had WP-01 … WP-86)."""

from __future__ import annotations

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

BEFORE = [("cards", "0002_import_fields"), ("collections_app", "0004_import_fields")]
AFTER = [("cards", "0003_card_numbers")]


@pytest.mark.django_db(transaction=True)
def test_numbers_come_from_the_codes_and_last_number_is_the_highest() -> None:
    executor = MigrationExecutor(connection)
    executor.migrate(BEFORE)
    old = executor.loader.project_state(BEFORE).apps
    Collection = old.get_model("collections_app", "Collection")
    CardStatus = old.get_model("collections_app", "CardStatus")
    Flashcard = old.get_model("cards", "Flashcard")
    c = Collection.objects.create(slug="wp", code_prefix="WP", code_digits=2)
    status = CardStatus.objects.create(collection=c, key="draft", is_initial=True)
    for code in ("WP-01", "WP-86", "OLD-NAME"):
        Flashcard.objects.create(collection=c, code=code, status=status)

    executor = MigrationExecutor(connection)
    executor.migrate(AFTER)
    new = executor.loader.project_state(AFTER).apps
    Flashcard = new.get_model("cards", "Flashcard")
    Collection = new.get_model("collections_app", "Collection")
    numbers = dict(Flashcard.objects.values_list("code", "number"))
    assert numbers == {"WP-01": 1, "WP-86": 86, "OLD-NAME": 87}
    assert Collection.objects.get(slug="wp").last_number == 87

    MigrationExecutor(connection).migrate(executor.loader.graph.leaf_nodes())
