"""Run a job on a background thread (no Celery here), or in line in tests."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

from django.conf import settings
from django.db import close_old_connections, connection, connections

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


def refresh_connection() -> None:
    """Between two long Claude calls of a background job: drop a connection the
    database may have closed meanwhile. A no-op inside a transaction (a job run in
    line, as in tests)."""
    if not connection.in_atomic_block:
        close_old_connections()
