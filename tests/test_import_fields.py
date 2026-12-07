"""Fields the water-polo deck needs (import plan): sanction, reference, code
digits, a chosen code at creation, the image source fingerprint."""

from __future__ import annotations

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from apps.cards import services
from apps.cards.codes import assign_number, format_code
from apps.collections_app import services as coll_services
from apps.collections_app.errors import ServiceError
from tests.factories import client_for, make_collection, make_member

SVG = (
    b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 4 4"><rect width="4"/></svg>'
)


@pytest.fixture
def env(db):
    c = make_collection()
    return c, make_member(c, "o@x.be", "owner"), make_member(c, "m@x.be")


def test_code_digits_drive_the_code(env) -> None:
    c, owner, _ = env
    c.code_digits = 2
    c.save()
    assert format_code(c, assign_number(c)) == "WP-01"
    assert format_code(c, 100) == "WP-100"


def test_owner_sets_code_digits_in_the_options(env) -> None:
    c, owner, moderator = env
    coll_services.update_collection(c, owner, data={"code_digits": 2})
    c.refresh_from_db()
    assert c.code_digits == 2
    with pytest.raises(ServiceError) as exc:
        coll_services.update_collection(c, owner, data={"code_digits": 0})
    assert exc.value.code == "invalid_code_digits"
    resp = client_for(owner).get(f"/api/v1/collections/{c.slug}/")
    assert resp.json()["code_digits"] == 2


def test_image_source_fingerprint_is_kept_and_cleared(env, settings, tmp_path) -> None:
    settings.MEDIA_ROOT = tmp_path
    c, owner, _ = env
    card = services.create_card(c, owner)
    services.set_image(
        card, owner, SimpleUploadedFile("a.svg", SVG), source_sha256="ab" * 32
    )
    card.refresh_from_db()
    assert card.image.name.endswith(".svg")
    assert card.image_source_sha256 == "ab" * 32
    services.clear_image(card, owner)
    card.refresh_from_db()
    assert card.image_source_sha256 == ""


def test_the_back_is_only_the_explanation(env) -> None:
    c, owner, _ = env
    services.create_card(
        c, owner, translations={"fr": {"title": "Q", "explanation": "E"}}
    )
    body = client_for(owner).get(f"/api/v1/collections/{c.slug}/cards/WP-001/").json()
    assert "reference" not in body
    assert body["translations"]["fr"] == {
        "title": "Q",
        "content": "",
        "explanation": "E",
    }
