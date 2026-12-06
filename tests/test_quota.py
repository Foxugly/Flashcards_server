"""Creating collections within User.max_collections (spec §11)."""

from __future__ import annotations

from io import StringIO

import pytest
from django.core.management import call_command

from apps.collections_app import services
from apps.collections_app.errors import ServiceError
from tests.factories import client_for, make_user

DATA = {"slug": "mine", "code_prefix": "MY", "translations": {"fr": {"name": "Mine"}}}


def _create(user, **extra):
    return client_for(user).post(
        "/api/v1/collections/", {**DATA, **extra}, format="json"
    )


@pytest.mark.django_db
def test_default_limit_is_zero() -> None:
    player = make_user("p@x.be")
    assert player.max_collections == 0
    resp = _create(player)
    assert resp.status_code == 400 and resp.json()["code"] == "collection_limit_reached"


@pytest.mark.django_db
def test_within_limit_the_creator_becomes_owner() -> None:
    user = make_user("u@x.be", max_collections=1)
    resp = _create(user)
    assert resp.status_code == 201, resp.content
    from apps.collections_app.models import Collection

    c = Collection.objects.get(slug="mine")
    assert c.members.get().user == user and c.members.get().role == "owner"
    second = _create(user, slug="mine-2")
    assert second.json()["code"] == "collection_limit_reached"


@pytest.mark.django_db
def test_non_superuser_cannot_name_another_owner() -> None:
    user = make_user("u@x.be", max_collections=1)
    make_user("other@x.be")
    resp = _create(user, owner_email="other@x.be")
    assert resp.status_code == 403


@pytest.mark.django_db
def test_superuser_unlimited_and_may_name_the_owner() -> None:
    root = make_user("r@x.be", is_superuser=True)
    make_user("o@x.be")
    assert _create(root, owner_email="o@x.be").status_code == 201
    assert _create(root, slug="mine-2").status_code == 201


@pytest.mark.django_db
def test_unconfirmed_account_cannot_create() -> None:
    user = make_user("u@x.be", max_collections=1, email_confirmed=False)
    with pytest.raises(ServiceError) as exc:
        services.create_collection(
            user, slug="x", code_prefix="X", translations={"fr": {"name": "X"}}
        )
    assert exc.value.code == "forbidden"


@pytest.mark.django_db
def test_me_shows_limit_and_usage() -> None:
    user = make_user("u@x.be", max_collections=2)
    _create(user)
    me = client_for(user).get("/api/v1/auth/me/").json()["user"]
    assert (me["max_collections"], me["owned_collections"]) == (2, 1)


@pytest.mark.django_db
def test_set_collection_limit_command() -> None:
    user = make_user("u@x.be")
    call_command("set_collection_limit", "U@x.be", "3", stdout=StringIO())
    user.refresh_from_db()
    assert user.max_collections == 3
