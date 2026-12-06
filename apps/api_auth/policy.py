"""Who must pass the TOTP second factor (spec §6)."""

from __future__ import annotations

from typing import Any


def mfa_required(user: Any) -> bool:
    """The superadmin and every collection member; not plain accounts (players)."""
    if user.is_superuser:
        return True
    memberships = getattr(user, "memberships", None)
    return bool(memberships is not None and memberships.exists())
