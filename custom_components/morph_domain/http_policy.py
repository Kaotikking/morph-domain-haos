"""Fail-closed HTTP authority policy for MorphDomain."""

from __future__ import annotations

from typing import Any

TRANSFER_READ_ACTIONS = frozenset({"status", "evidence", "current-snapshot", "current-sern", "current-sern-page", "current-owner-sern"})
HABITAT_READ_ACTIONS = frozenset({"list", "status", "history", "starter-status", "chronicle-page", "window",
                                  "battle-preview", "battle-history"})
_READ_ACTIONS = {
    "transfer": TRANSFER_READ_ACTIONS,
    "habitat": HABITAT_READ_ACTIONS,
}


def action_requires_admin(surface: str, action: str) -> bool:
    """Return False only for exact admitted read actions."""
    if surface == "transfer" and action in {"current-snapshot", "current-sern", "current-sern-page", "current-owner-sern"}:
        return True
    if surface == "habitat" and action in {"chronicle-page", "window"}:
        return True
    return action not in _READ_ACTIONS.get(surface, frozenset())


def admin_authorized(surface: str, action: str, user: Any) -> bool:
    """Fail closed for mutations, unknown surfaces/actions, and missing users."""
    if not action_requires_admin(surface, action):
        return True
    return user is not None and getattr(user, "is_admin", False) is True


def action_is_read(surface: str, action: str) -> bool:
    """Recognize only exact admitted read actions."""
    return action in _READ_ACTIONS.get(surface, frozenset())


def durable_write_required(surface: str, action: str, maintenance_changed: bool) -> bool:
    """Only mutation actions persist; a read never becomes maintenance."""
    return not action_is_read(surface, action)

