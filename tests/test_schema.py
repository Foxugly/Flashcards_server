from __future__ import annotations

from pathlib import Path

import pytest
from django.core.management import call_command

COMMITTED = Path(__file__).resolve().parent.parent / "openapi-schema.yaml"


def _norm(text: str) -> str:
    return text.replace("\r\n", "\n")


@pytest.mark.django_db
def test_committed_schema_is_current(tmp_path: Path) -> None:
    out = tmp_path / "schema.yaml"
    call_command("spectacular", "--file", str(out), "--validate", "--fail-on-warn")
    assert COMMITTED.is_file(), "run: manage.py spectacular --file openapi-schema.yaml"
    assert _norm(COMMITTED.read_text(encoding="utf-8")) == _norm(
        out.read_text(encoding="utf-8")
    ), (
        "openapi-schema.yaml is stale: regenerate it with "
        "`python manage.py spectacular --file openapi-schema.yaml --validate`"
    )


def test_paginated_endpoints_declare_the_page_envelope() -> None:
    import yaml

    schema = yaml.safe_load(COMMITTED.read_text(encoding="utf-8"))
    base = "/api/v1/collections/{slug}"
    for path, ref in [
        (f"{base}/cards/", "PaginatedCardListItemList"),
        (f"{base}/changelog/", "PaginatedChangeLogOutList"),
        (f"{base}/cards/{{code}}/changelog/", "PaginatedChangeLogOutList"),
    ]:
        ok = schema["paths"][path]["get"]["responses"]["200"]
        body = ok["content"]["application/json"]
        assert body["schema"]["$ref"].endswith(ref), path
        props = schema["components"]["schemas"][ref]["properties"]
        assert {"count", "next", "previous", "results"} <= set(props)


def test_transition_schemas_name_the_from_field() -> None:
    import yaml

    schema = yaml.safe_load(COMMITTED.read_text(encoding="utf-8"))
    schemas = schema["components"]["schemas"]
    assert {"from", "to"} <= set(schemas["TransitionOut"]["properties"])
    assert "from_" not in schemas["TransitionOut"]["properties"]
    assert {"from", "to"} <= set(schemas["TransitionIn"]["properties"])
