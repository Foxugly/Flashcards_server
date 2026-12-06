"""Transactional mails, rendered in the user's UI language (spec §7)."""

from __future__ import annotations

from typing import Any

from django.conf import settings
from django.core.mail import send_mail
from django.template import Context
from django.template.loader import get_template

from apps.accounts.email_tokens import make_confirmation_key, make_key


def _send(user: Any, template: str, path: str) -> None:
    lang = user.ui_language if user.ui_language in ("fr", "nl", "en") else "fr"
    link = f"{settings.FRONTEND_URL}/{lang}/{path}"
    # Plain-text mail: no HTML escaping of the user's name.
    text = get_template(f"accounts/email/{template}.{lang}.txt").template.render(
        Context({"name": user.first_name or user.email, "link": link}, autoescape=False)
    )
    subject, _, body = text.partition("\n")
    send_mail(subject.strip(), body.lstrip("\n"), None, [user.email])


def send_confirmation(user: Any) -> None:
    _send(user, "confirm", f"confirm/{make_confirmation_key(user)}")


def send_password_reset(user: Any) -> None:
    _send(user, "reset", f"reset/{make_key(user)}")
