"""PostgreSQL: refuse any UPDATE or DELETE on the change log (spec §5)."""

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
CREATE TRIGGER audit_changelog_no_truncate
    BEFORE TRUNCATE ON audit_changelog
    FOR EACH STATEMENT EXECUTE FUNCTION flashcards_changelog_immutable();
"""

REVERSE = """
DROP TRIGGER IF EXISTS audit_changelog_no_truncate ON audit_changelog;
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
