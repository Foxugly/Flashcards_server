"""PostgreSQL: refuse any UPDATE or DELETE on the change log (spec §5).

TRUNCATE is left alone: Django's test flush (TransactionTestCase) uses it, and
the ORM never issues it. The table owner can drop the trigger anyway: this
guards against application writes, not against a hostile database owner.
"""

from django.db import migrations

FORWARD = """
CREATE OR REPLACE FUNCTION flashcards_changelog_immutable() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION USING MESSAGE = 'audit_changelog is append-only: ' || TG_OP || ' refused';
END;
$$ LANGUAGE plpgsql;
CREATE TRIGGER audit_changelog_immutable
    BEFORE UPDATE OR DELETE ON audit_changelog
    FOR EACH ROW EXECUTE FUNCTION flashcards_changelog_immutable();
"""

REVERSE = """
DROP TRIGGER IF EXISTS audit_changelog_immutable ON audit_changelog;
DROP FUNCTION IF EXISTS flashcards_changelog_immutable();
"""


def _forward(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute(FORWARD)


def _reverse(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute(REVERSE)


class Migration(migrations.Migration):
    dependencies = [("audit", "0001_initial")]
    operations = [migrations.RunPython(_forward, _reverse)]
