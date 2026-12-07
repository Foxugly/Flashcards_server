"""Run a job on a background thread (no Celery here), or in line in tests."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

from django.conf import settings
from django.db import connections

LOGGER = logging.getLogger(__name__)


def spawn(name: str, job: Callable[[], None]) -> None:
    if not settings.FLASHCARDS_AI_ASYNC:
        job()
        return

    def run() -> None:
        try:
            job()
        except Exception:  # noqa: BLE001 - logged (and sent to Sentry)
            LOGGER.exception("%s failed", name)
        finally:
            # A thread's connection is never reused by a request: close it.
            connections.close_all()

    threading.Thread(target=run, name=name, daemon=True).start()
