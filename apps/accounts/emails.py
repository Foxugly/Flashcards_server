"""Transactional mails, rendered in the user's UI language (spec §7).

Mails go out on a background thread (FLASHCARDS_MAIL_ASYNC, on by default):
the response time of register / resend / reset then does not tell whether an
account exists. Tests send synchronously (settings_test).
The greeting never echoes user-supplied text: the address is not verified yet.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

from django.conf import settings
from django.core.mail import send_mail
from django.template import Context
from django.template.loader import get_template

from apps.accounts.email_tokens import make_confirmation_key, make_key

LOGGER = logging.getLogger("apps.accounts.emails")


def _send(template: str, lang: str, email: str, path: str) -> None:
    link = f"{settings.FRONTEND_URL}/{lang}/{path}"
    text = get_template(f"accounts/email/{template}.{lang}.txt").template.render(
        Context({"link": link}, autoescape=False)
    )
    subject, _, body = text.partition("\n")
    send_mail(subject.strip(), body.lstrip("\r\n"), None, [email])


def _dispatch(job: Callable[[], None]) -> threading.Thread | None:
    if not settings.FLASHCARDS_MAIL_ASYNC:
        job()
        return None

    def run() -> None:
        try:
            job()
        except Exception:  # noqa: BLE001 - logged (and sent to Sentry)
            LOGGER.exception("transactional mail failed")

    thread = threading.Thread(target=run, name="flashcards-mail", daemon=True)
    thread.start()
    return thread


def _lang(user: Any) -> str:
    return user.ui_language if user.ui_language in ("fr", "nl", "en") else "fr"


def send_confirmation(user: Any) -> threading.Thread | None:
    # Keys are built now, on the request thread (they hash the user's state).
    path = f"confirm/{make_confirmation_key(user)}"
    lang, email = _lang(user), user.email
    return _dispatch(lambda: _send("confirm", lang, email, path))


def send_password_reset(user: Any) -> threading.Thread | None:
    path = f"reset/{make_key(user)}"
    lang, email = _lang(user), user.email
    return _dispatch(lambda: _send("reset", lang, email, path))
