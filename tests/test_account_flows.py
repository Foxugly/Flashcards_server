"""Register, email confirmation, password reset, profile (spec §6)."""

from __future__ import annotations

import re
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.core import mail
from rest_framework.test import APIClient

User = get_user_model()
PWD = "a-long-enough-password"
BASE = "/api/v1/auth/"


def _key(body: str, kind: str) -> str:
    match = re.search(rf"/{kind}/([A-Za-z0-9_\-]+)", body)
    assert match, body
    return match.group(1)


def _register(**extra: Any) -> Any:
    data = {"email": "new@x.be", "password": PWD, "first_name": "Ann", **extra}
    return APIClient().post(f"{BASE}register/", data, format="json")


@pytest.mark.django_db
def test_register_sends_confirmation_in_user_language() -> None:
    resp = _register(ui_language="nl")
    assert resp.status_code == 201
    user = User.objects.get(email="new@x.be")
    assert user.email_confirmed is False and user.ui_language == "nl"
    assert len(mail.outbox) == 1
    msg = mail.outbox[0]
    assert msg.to == ["new@x.be"]
    assert msg.subject.startswith("Flashcards: bevestig")
    assert "http://localhost:4200/nl/confirm/" in msg.body


@pytest.mark.django_db
def test_register_existing_email_is_silent() -> None:
    User.objects.create_user("new@x.be", PWD, email_confirmed=True)
    resp = _register(email="NEW@x.be")
    assert resp.status_code == 201
    assert resp.json() == _register(email="other@x.be").json()
    assert [m.to for m in mail.outbox] == [["other@x.be"]]


@pytest.mark.django_db
def test_password_validators_apply() -> None:
    resp = _register(password="short-pwd12")
    assert resp.status_code == 400
    # A coded error the SPA understands (prod 2026-12-06: it got non_field_errors
    # and could only show « Une erreur est survenue »).
    assert resp.json()["code"] == "invalid_password"
    assert not User.objects.exists()


@pytest.mark.django_db
def test_confirm_key_single_use_then_login_works() -> None:
    _register()
    key = _key(mail.outbox[0].body, "confirm")
    client = APIClient()
    assert (
        client.post(
            f"{BASE}confirm/", {"key": key, "password": PWD}, format="json"
        ).status_code
        == 200
    )
    assert User.objects.get(email="new@x.be").email_confirmed is True
    again = client.post(f"{BASE}confirm/", {"key": key, "password": PWD}, format="json")
    assert again.status_code == 400 and again.json()["code"] == "invalid_key"
    login = client.post(
        f"{BASE}login/", {"email": "new@x.be", "password": PWD}, format="json"
    )
    assert login.status_code == 200 and "access" in login.json()


@pytest.mark.django_db
def test_resend_always_200_and_only_mails_unconfirmed() -> None:
    User.objects.create_user("u@x.be", PWD)
    User.objects.create_user("c@x.be", PWD, email_confirmed=True)
    c = APIClient()
    for email in ("u@x.be", "c@x.be", "ghost@x.be"):
        assert (
            c.post(f"{BASE}resend/", {"email": email}, format="json").status_code == 200
        )
    assert [m.to for m in mail.outbox] == [["u@x.be"]]


@pytest.mark.django_db
def test_reset_flow_and_key_not_valid_for_confirm() -> None:
    User.objects.create_user("r@x.be", PWD, email_confirmed=True, ui_language="en")
    c = APIClient()
    assert (
        c.post(f"{BASE}password/reset/", {"email": "r@x.be"}, format="json").status_code
        == 200
    )
    assert (
        c.post(
            f"{BASE}password/reset/", {"email": "no@x.be"}, format="json"
        ).status_code
        == 200
    )
    assert len(mail.outbox) == 1
    assert mail.outbox[0].subject.startswith("Flashcards: reset")
    key = _key(mail.outbox[0].body, "reset")
    assert (
        c.post(
            f"{BASE}confirm/", {"key": key, "password": PWD}, format="json"
        ).status_code
        == 400
    )
    new = "another-long-password"
    ok = c.post(
        f"{BASE}password/reset/confirm/",
        {"key": key, "new_password": new},
        format="json",
    )
    assert ok.status_code == 200
    assert User.objects.get(email="r@x.be").check_password(new)
    reused = c.post(
        f"{BASE}password/reset/confirm/",
        {"key": key, "new_password": new + "x"},
        format="json",
    )
    assert reused.status_code == 400 and reused.json()["code"] == "invalid_key"


@pytest.mark.django_db
def test_patch_me_language() -> None:
    user = User.objects.create_user("p@x.be", PWD, email_confirmed=True)
    c = APIClient()
    c.force_authenticate(user)
    resp = c.patch(
        f"{BASE}me/", {"ui_language": "en", "first_name": "Pat"}, format="json"
    )
    assert resp.status_code == 200
    assert resp.json()["user"]["ui_language"] == "en"
    user.refresh_from_db()
    assert (user.ui_language, user.first_name) == ("en", "Pat")
    bad = c.patch(f"{BASE}me/", {"ui_language": "de"}, format="json")
    assert bad.status_code == 400


@pytest.mark.django_db
def test_mail_never_contains_the_user_supplied_name() -> None:
    _register(first_name="Visit http://evil.example now")
    assert "evil.example" not in mail.outbox[0].body


@pytest.mark.django_db
def test_reregistering_an_unconfirmed_email_replaces_the_squatter_password() -> None:
    _register(password="squatter-password-1")
    _register(password=PWD)
    user = User.objects.get(email="new@x.be")
    assert user.check_password(PWD)
    assert not user.check_password("squatter-password-1")


@pytest.mark.django_db
def test_confirm_requires_the_account_password() -> None:
    _register(password="squatter-password-1")
    key = _key(mail.outbox[0].body, "confirm")
    wrong = APIClient().post(
        f"{BASE}confirm/", {"key": key, "password": PWD}, format="json"
    )
    assert wrong.status_code == 400 and wrong.json()["code"] == "invalid_key"
    assert User.objects.get(email="new@x.be").email_confirmed is False


@pytest.mark.django_db
def test_mail_is_sent_off_the_request_thread_when_async(settings) -> None:
    import threading

    from apps.accounts import emails

    settings.FLASHCARDS_MAIL_ASYNC = True
    user = User.objects.create_user("t@x.be", PWD)
    seen: list[str] = []
    original = emails._send

    def spy(*args: Any) -> None:
        seen.append(threading.current_thread().name)
        original(*args)

    emails._send = spy
    try:
        thread = emails.send_confirmation(user)
        assert thread is not None
        thread.join(timeout=10)
    finally:
        emails._send = original
    assert seen and seen[0] != threading.current_thread().name
    assert len(mail.outbox) == 1
