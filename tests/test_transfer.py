"""Ownership transfer: owner proposes, moderator accepts (spec §11)."""

from __future__ import annotations

import pytest

from apps.audit.models import ChangeLog
from apps.collections_app import services
from apps.collections_app.errors import ServiceError
from apps.collections_app.models import OwnershipTransfer
from tests.factories import client_for, make_collection, make_member, make_user

BASE = "/api/v1/collections/reglement-wp/transfer/"


@pytest.fixture
def env(db):
    c = make_collection()
    owner = make_member(c, "o@x.be", "owner")
    mod = make_member(c, "m@x.be")
    mod.max_collections = 1
    mod.save()
    return c, owner, mod


def _code(fn, *a) -> str:
    with pytest.raises(ServiceError) as exc:
        fn(*a)
    return exc.value.code


def _member_id(c, user) -> int:
    return c.members.get(user=user).pk


def test_propose_and_accept_swaps_the_roles(env) -> None:
    c, owner, mod = env
    services.propose_transfer(c, owner, _member_id(c, mod))
    assert (
        _code(services.propose_transfer, c, owner, _member_id(c, mod))
        == "transfer_pending"
    )
    services.accept_transfer(c, mod)
    roles = dict(c.members.values_list("user__email", "role"))
    assert roles == {"o@x.be": "moderator", "m@x.be": "owner"}
    assert not OwnershipTransfer.objects.exists()
    actions = list(
        ChangeLog.objects.filter(object_type="member")
        .values_list("field", flat=True)
        .order_by("id")
    )
    assert actions == ["transfer_proposed", "role", "role"]


def test_only_the_owner_proposes_and_only_to_a_moderator(env) -> None:
    c, owner, mod = env
    assert _code(services.propose_transfer, c, mod, _member_id(c, owner)) == "forbidden"
    assert (
        _code(services.propose_transfer, c, owner, _member_id(c, owner))
        == "not_a_moderator"
    )


def test_only_the_target_accepts_or_declines(env) -> None:
    c, owner, mod = env
    services.propose_transfer(c, owner, _member_id(c, mod))
    other = make_member(c, "x@x.be")
    assert _code(services.accept_transfer, c, other) == "no_pending_transfer"
    services.decline_transfer(c, mod)
    assert not OwnershipTransfer.objects.exists()
    assert _code(services.accept_transfer, c, mod) == "no_pending_transfer"


def test_owner_cancels(env) -> None:
    c, owner, mod = env
    services.propose_transfer(c, owner, _member_id(c, mod))
    services.cancel_transfer(c, owner)
    assert _code(services.accept_transfer, c, mod) == "no_pending_transfer"


def test_accept_checks_the_target_limit(env) -> None:
    c, owner, mod = env
    mod.max_collections = 0
    mod.save()
    services.propose_transfer(c, owner, _member_id(c, mod))
    assert _code(services.accept_transfer, c, mod) == "collection_limit_reached"
    assert c.members.get(user=owner).role == "owner"


def test_removing_the_target_drops_the_proposal(env) -> None:
    c, owner, mod = env
    services.propose_transfer(c, owner, _member_id(c, mod))
    services.remove_member(c, owner, _member_id(c, mod))
    assert not OwnershipTransfer.objects.exists()


def test_api_flow_and_incoming_list(env) -> None:
    c, owner, mod = env
    resp = client_for(owner).post(
        BASE, {"member_id": _member_id(c, mod)}, format="json"
    )
    assert resp.status_code == 201, resp.content
    assert (
        client_for(owner)
        .get("/api/v1/collections/reglement-wp/")
        .json()["pending_transfer"]["to_email"]
        == "m@x.be"
    )
    incoming = client_for(mod).get("/api/v1/transfers/incoming/").json()
    assert [(t["collection"], t["from_email"]) for t in incoming] == [
        ("reglement-wp", "o@x.be")
    ]
    assert client_for(mod).post(BASE + "accept/").status_code == 200
    assert client_for(mod).get("/api/v1/collections/").json()[0]["role"] == "owner"


def test_api_cancel_and_decline(env) -> None:
    c, owner, mod = env
    client_for(owner).post(BASE, {"member_id": _member_id(c, mod)}, format="json")
    assert client_for(mod).post(BASE + "decline/").status_code == 204
    client_for(owner).post(BASE, {"member_id": _member_id(c, mod)}, format="json")
    assert client_for(owner).delete(BASE).status_code == 204
    assert (
        client_for(mod).post(BASE + "accept/").json()["code"] == "no_pending_transfer"
    )


def test_stranger_sees_nothing(env) -> None:
    stranger = make_user("s@x.be")
    assert client_for(stranger).get(BASE).status_code == 404
    assert client_for(stranger).get("/api/v1/transfers/incoming/").json() == []


def test_incoming_list_needs_the_second_factor_for_members(env) -> None:
    _, _, mod = env
    resp = client_for(mod, mfa=False).get("/api/v1/transfers/incoming/")
    assert resp.status_code == 403 and resp.json()["code"] == "mfa_required"


def test_concurrent_proposals_give_transfer_pending_not_500(env) -> None:
    """S4: the one-proposal constraint must surface as a coded 400."""
    from unittest import mock

    from django.db import IntegrityError

    c, owner, mod = env
    with mock.patch(
        "apps.collections_app.services.OwnershipTransfer.objects.create",
        side_effect=IntegrityError("duplicate"),
    ):
        assert (
            _code(services.propose_transfer, c, owner, _member_id(c, mod))
            == "transfer_pending"
        )


@pytest.mark.skipif(
    __import__("django.db").db.connection.vendor != "postgresql", reason="row locks"
)
@pytest.mark.django_db(transaction=True)
def test_accept_and_remove_racing_keep_exactly_one_owner() -> None:
    """S1: accept and remove-member serialise on the collection row."""
    import threading

    from django.db import connections

    c = make_collection()
    owner = make_member(c, "o@x.be", "owner")
    mod = make_member(c, "m@x.be")
    mod.max_collections = 1
    mod.save()
    services.propose_transfer(c, owner, _member_id(c, mod))
    member_id = _member_id(c, mod)
    barrier = threading.Barrier(2)

    def run(fn) -> None:
        try:
            barrier.wait()
            fn()
        except ServiceError:
            pass
        finally:
            connections.close_all()

    threads = [
        threading.Thread(target=run, args=(lambda: services.accept_transfer(c, mod),)),
        threading.Thread(
            target=run, args=(lambda: services.remove_member(c, owner, member_id),)
        ),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert c.members.filter(role="owner").count() == 1
