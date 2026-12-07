"""The back of a card is one translated text, the explanation: the former sanction
and rule reference are merged into it (migration + importer)."""

from __future__ import annotations

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from apps.cards.verso import merge_verso

BEFORE = [
    ("cards", "0004_image_prompts"),
    ("audit", "0002_append_only_trigger"),
    ("accounts", "0002_user_max_collections"),
    ("collections_app", "0006_image_prompts"),
]
AFTER = [("cards", "0005_merge_verso")]


def test_merge_appends_the_sanction_and_the_reference() -> None:
    assert (
        merge_verso("Le joueur est exclu.", "Exclu pour le match", "Art. 17.4.1", "fr")
        == "Le joueur est exclu.\n\nSanction : Exclu pour le match (Art. 17.4.1)"
    )
    assert merge_verso("Uitleg.", "Uitsluiting", "", "nl") == (
        "Uitleg.\n\nSanctie: Uitsluiting"
    )
    assert merge_verso("Why.", "", "Art. 5", "en") == "Why.\n\nReference: Art. 5"
    assert merge_verso("", "", "", "fr") == ""
    assert merge_verso("Seule.", " ", "", "fr") == "Seule."


@pytest.mark.django_db(transaction=True)
def test_migration_merges_every_language_and_logs_it() -> None:
    executor = MigrationExecutor(connection)
    executor.migrate(BEFORE)
    old = executor.loader.project_state(BEFORE).apps
    User = old.get_model("accounts", "User")
    Collection = old.get_model("collections_app", "Collection")
    Member = old.get_model("collections_app", "CollectionMember")
    CardStatus = old.get_model("collections_app", "CardStatus")
    Flashcard = old.get_model("cards", "Flashcard")
    Text = old.get_model("cards", "FlashcardTranslation")
    owner = User.objects.create(email="o@x.be", max_collections=0)
    c = Collection.objects.create(slug="wp", code_prefix="WP")
    Member.objects.create(collection=c, user=owner, role="owner")
    status = CardStatus.objects.create(collection=c, key="draft", is_initial=True)
    card = Flashcard.objects.create(
        collection=c, code="WP-001", number=1, status=status, reference="Art. 1"
    )
    Text.objects.create(
        master=card, language_code="fr", title="Q", explanation="E", sanction="S"
    )
    Text.objects.create(master=card, language_code="nl", title="V", explanation="U")
    plain = Flashcard.objects.create(
        collection=c, code="WP-002", number=2, status=status
    )
    Text.objects.create(master=plain, language_code="fr", title="Q2", explanation="E2")

    executor = MigrationExecutor(connection)
    executor.migrate(AFTER)
    new = executor.loader.project_state(AFTER).apps
    Text = new.get_model("cards", "FlashcardTranslation")
    ChangeLog = new.get_model("audit", "ChangeLog")
    got = dict(
        Text.objects.filter(master__number=1).values_list(
            "language_code", "explanation"
        )
    )
    assert got == {
        "fr": "E\n\nSanction : S (Art. 1)",
        "nl": "U\n\nReferentie: Art. 1",
    }
    assert Text.objects.get(master__number=2).explanation == "E2"
    rows = ChangeLog.objects.filter(field="explanation")
    assert sorted(rows.values_list("language", flat=True)) == ["fr", "nl"]
    assert {r.actor_id for r in rows} == {owner.pk}

    MigrationExecutor(connection).migrate(executor.loader.graph.leaf_nodes())
