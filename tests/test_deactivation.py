"""Account deactivation (deploy plan A1; Renaud: keep email and name)."""

from __future__ import annotations

import pytest
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken
from rest_framework_simplejwt.tokens import RefreshToken

from apps.audit.models import ChangeLog
from apps.collections_app import services
from tests.factories import PWD, client_for, make_collection, make_member, make_user

URL = "/api/v1/auth/me/deactivate/"


@pytest.fixture
def env(db):
    c = make_collection()
    return c, make_member(c, "o@x.be", "owner"), make_member(c, "m@x.be")


def test_wrong_password_is_refused(env) -> None:
    _, _, mod = env
    resp = client_for(mod).post(URL, {"current_password": "nope"}, format="json")
    assert resp.status_code == 400 and resp.json()["code"] == "invalid_password"


def test_owner_must_transfer_first(env) -> None:
    _, owner, _ = env
    resp = client_for(owner).post(URL, {"current_password": PWD}, format="json")
    assert resp.status_code == 400 and resp.json()["code"] == "owner_must_transfer"


def test_moderator_deactivation_keeps_identity_and_leaves_collections(env) -> None:
    c, owner, mod = env
    services.propose_transfer(c, owner, c.members.get(user=mod).pk)
    token = RefreshToken.for_user(mod)
    resp = client_for(mod).post(URL, {"current_password": PWD}, format="json")
    assert resp.status_code == 204, resp.content
    mod.refresh_from_db()
    assert (mod.is_active, mod.email, mod.first_name) == (
        False,
        "m@x.be",
        mod.first_name,
    )
    assert not c.members.filter(user=mod).exists()
    from apps.collections_app.models import OwnershipTransfer

    assert not OwnershipTransfer.objects.exists()
    assert BlacklistedToken.objects.filter(token__jti=token["jti"]).exists()
    assert ChangeLog.objects.filter(object_type="member", action="delete").exists()


def test_player_can_deactivate(db) -> None:
    player = make_user("p@x.be")
    assert (
        client_for(player)
        .post(URL, {"current_password": PWD}, format="json")
        .status_code
        == 204
    )
    player.refresh_from_db()
    assert player.is_active is False


def test_superadmin_reactivates(db) -> None:
    root = make_user("r@x.be", is_superuser=True)
    gone = make_user("g@x.be", is_active=False)
    resp = client_for(root).patch(
        f"/api/v1/admin/users/{gone.pk}/", {"is_active": True}, format="json"
    )
    assert resp.status_code == 200 and resp.json()["is_active"] is True
    gone.refresh_from_db()
    assert gone.is_active is True


def test_owner_gets_the_same_answer_whatever_the_password(env) -> None:
    """No password oracle: ownership is checked first."""
    _, owner, _ = env
    resp = client_for(owner).post(URL, {"current_password": "wrong"}, format="json")
    assert resp.json()["code"] == "owner_must_transfer"


def test_deactivation_is_throttled(env, settings) -> None:
    _, _, mod = env
    settings.REST_FRAMEWORK = {
        **settings.REST_FRAMEWORK,
        "DEFAULT_THROTTLE_RATES": {
            **settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"],
            "deactivate": "2/hour",
        },
    }
    client = client_for(mod)
    codes = [
        client.post(URL, {"current_password": "nope"}, format="json").status_code
        for _ in range(3)
    ]
    assert codes == [400, 400, 429]


def test_admin_deactivation_revokes_sessions(db) -> None:
    root = make_user("r@x.be", is_superuser=True)
    user = make_user("u@x.be")
    token = RefreshToken.for_user(user)
    client_for(root).patch(
        f"/api/v1/admin/users/{user.pk}/", {"is_active": False}, format="json"
    )
    assert BlacklistedToken.objects.filter(token__jti=token["jti"]).exists()


def test_a_superadmin_cannot_be_deactivated(db) -> None:
    """Review I2: deactivating the only superadmin would lock the platform."""
    root = make_user("r@x.be", is_superuser=True)
    resp = client_for(root).post(URL, {"current_password": PWD}, format="json")
    assert (
        resp.status_code == 400
        and resp.json()["code"] == "superadmin_cannot_deactivate"
    )
    other = make_user("r2@x.be", is_superuser=True)
    url = f"/api/v1/admin/users/{other.pk}/"
    resp = client_for(root).patch(url, {"is_active": False}, format="json")
    assert (
        resp.status_code == 400
        and resp.json()["code"] == "superadmin_cannot_deactivate"
    )
    other.refresh_from_db()
    assert other.is_active is True


def test_admin_patch_is_all_or_nothing(env) -> None:
    """Review M2: a refused deactivation leaves the limit unchanged."""
    _, owner, _ = env
    root = make_user("r@x.be", is_superuser=True)
    url = f"/api/v1/admin/users/{owner.pk}/"
    body = {"max_collections": 7, "is_active": False}
    resp = client_for(root).patch(url, body, format="json")
    assert resp.status_code == 400
    owner.refresh_from_db()
    assert owner.max_collections == 0


def test_uploaded_files_are_not_world_readable(settings) -> None:
    """Review M1: fleet rule, no 'other' bits on files nginx reads via www-data."""
    assert settings.FILE_UPLOAD_PERMISSIONS == 0o640
    assert settings.FILE_UPLOAD_DIRECTORY_PERMISSIONS == 0o750
