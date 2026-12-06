"""Append-only change log (spec §5)."""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.db import DatabaseError, connection, transaction

from apps.audit.models import ChangeLog, ChangeLogImmutable
from apps.audit.recorder import ChangeRecorder
from apps.collections_app.models import Category, Collection

User = get_user_model()


@pytest.fixture
def ctx(db):
    c = Collection(slug="c", code_prefix="C")
    c.set_current_language("fr")
    c.name = "C"
    c.save()
    return c, User.objects.create_user("a@x.be")


def _row(c, actor) -> ChangeLog:
    rec = ChangeRecorder(actor, c)
    rec.field(c, "max_level", 3, 4, object_type="collection")
    rec.flush()
    return ChangeLog.objects.get()


def test_recorder_writes_one_row_per_changed_field(ctx) -> None:
    c, actor = ctx
    rec = ChangeRecorder(actor, c)
    rec.field(c, "max_level", 3, 4, object_type="collection")
    rec.field(c, "name", "A", "A", object_type="collection", language="fr")
    rec.field(c, "name", "A", "B", object_type="collection", language="nl")
    rec.flush()
    rows = list(ChangeLog.objects.order_by("id"))
    assert [(r.field, r.language, r.before, r.after) for r in rows] == [
        ("max_level", "", 3, 4),
        ("name", "nl", "A", "B"),
    ]
    assert len({r.request_id for r in rows}) == 1
    assert all(r.actor == actor and r.collection == c for r in rows)


def test_recorder_created_and_action(ctx) -> None:
    c, actor = ctx
    cat = Category.objects.create(collection=c)
    rec = ChangeRecorder(actor, c)
    rec.created(cat, {"sort_order": 0}, object_type="category")
    rec.action(cat, "delete", object_type="category")
    rec.flush()
    assert list(ChangeLog.objects.order_by("id").values_list("action", "after")) == [
        ("create", {"sort_order": 0}),
        ("delete", None),
    ]


def test_changelog_cannot_be_updated(ctx) -> None:
    row = _row(*ctx)
    row.after = 99
    with pytest.raises(ChangeLogImmutable):
        row.save()
    with pytest.raises(ChangeLogImmutable):
        ChangeLog.objects.filter(pk=row.pk).update(after=99)


def test_changelog_cannot_be_deleted(ctx) -> None:
    row = _row(*ctx)
    with pytest.raises(ChangeLogImmutable):
        row.delete()
    with pytest.raises(ChangeLogImmutable):
        ChangeLog.objects.all().delete()


@pytest.mark.skipif(connection.vendor != "postgresql", reason="PostgreSQL trigger")
def test_postgres_trigger_blocks_raw_update_and_delete(ctx) -> None:
    row = _row(*ctx)
    table = ChangeLog._meta.db_table
    for sql in (f"UPDATE {table} SET field = 'x'", f"DELETE FROM {table}"):
        with pytest.raises(DatabaseError), transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(sql)
    assert ChangeLog.objects.get(pk=row.pk).field == "max_level"
