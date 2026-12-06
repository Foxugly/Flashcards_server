"""Collections, members, categories (spec §3-4)."""

from __future__ import annotations

from io import StringIO

import pytest
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError, transaction

from apps.api_auth.policy import mfa_required
from apps.collections_app.models import Category, Collection, CollectionMember
from apps.collections_app.permissions import can_edit, is_owner, membership

User = get_user_model()


def _collection(**kw) -> Collection:
    c = Collection(slug=kw.pop("slug", "reglement-wp"), code_prefix="WP", **kw)
    c.set_current_language("fr")
    c.name = "Règlement WP"
    c.save()
    return c


@pytest.mark.django_db
def test_defaults() -> None:
    c = _collection()
    assert c.languages == ["fr", "nl", "en"]
    assert c.reference_language == "fr"
    assert c.max_level == 3 and c.next_number == 1


@pytest.mark.django_db
def test_one_owner_per_collection() -> None:
    c = _collection()
    a, b = User.objects.create_user("a@x.be"), User.objects.create_user("b@x.be")
    CollectionMember.objects.create(collection=c, user=a, role="owner")
    with pytest.raises(IntegrityError), transaction.atomic():
        CollectionMember.objects.create(collection=c, user=b, role="owner")


@pytest.mark.django_db
def test_member_unique() -> None:
    c = _collection()
    a = User.objects.create_user("a@x.be")
    CollectionMember.objects.create(collection=c, user=a, role="moderator")
    with pytest.raises(IntegrityError), transaction.atomic():
        CollectionMember.objects.create(collection=c, user=a, role="owner")


@pytest.mark.django_db
@pytest.mark.parametrize(
    "languages",
    [["fr", "de"], [], ["fr", "fr"], "fr"],
    ids=["de", "empty", "dup", "str"],
)
def test_languages_validation(languages) -> None:
    c = Collection(slug="x", code_prefix="X", languages=languages)
    c.set_current_language("fr")
    c.name = "X"
    with pytest.raises(ValidationError):
        c.full_clean()


@pytest.mark.django_db
@pytest.mark.parametrize("prefix", ["wp", "W-P", "", "ABCDEFGHIJK"])
def test_code_prefix_validation(prefix) -> None:
    c = Collection(slug="x", code_prefix=prefix)
    c.set_current_language("fr")
    c.name = "X"
    with pytest.raises(ValidationError):
        c.full_clean()


@pytest.mark.django_db
def test_permissions_matrix() -> None:
    c = _collection()
    owner = User.objects.create_user("o@x.be")
    mod = User.objects.create_user("m@x.be")
    stranger = User.objects.create_user("s@x.be")
    root = User.objects.create_superuser("r@x.be", "x" * 12)
    CollectionMember.objects.create(collection=c, user=owner, role="owner")
    CollectionMember.objects.create(collection=c, user=mod, role="moderator")
    assert [can_edit(u, c) for u in (owner, mod, stranger, root)] == [
        True,
        True,
        False,
        True,
    ]
    assert [is_owner(u, c) for u in (owner, mod, stranger, root)] == [
        True,
        False,
        False,
        True,
    ]
    assert membership(mod, c).role == "moderator"
    assert membership(stranger, c) is None


@pytest.mark.django_db
def test_members_need_mfa_players_do_not() -> None:
    c = _collection()
    mod = User.objects.create_user("m@x.be")
    player = User.objects.create_user("p@x.be")
    CollectionMember.objects.create(collection=c, user=mod, role="moderator")
    assert mfa_required(mod) is True
    assert mfa_required(player) is False


@pytest.mark.django_db
def test_category_translated() -> None:
    c = _collection()
    cat = Category(collection=c, sort_order=1)
    cat.set_current_language("nl")
    cat.name = "Uitsluitingen"
    cat.save()
    assert list(c.categories.all()) == [cat]
    assert cat.safe_translation_getter("name", language_code="nl") == "Uitsluitingen"


@pytest.mark.django_db
def test_create_collection_command() -> None:
    User.objects.create_user("owner@x.be", email_confirmed=True)
    out = StringIO()
    call_command(
        "create_collection",
        "--slug",
        "reglement-wp",
        "--prefix",
        "WP",
        "--owner",
        "owner@x.be",
        "--name-fr",
        "Règlement WP",
        stdout=out,
    )
    c = Collection.objects.get(slug="reglement-wp")
    assert c.members.get().user.email == "owner@x.be"
    assert c.members.get().role == "owner"
    assert c.statuses.count() == 3  # default workflow installed
