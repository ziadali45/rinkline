"""The permission map: minimum role per command, pinned both ways.

Split from ``auth`` so the sensitive surface (which commands expose
personal data or move money) can be audited as one readable table.
``auth`` re-exports ``PERMISSION_MAP`` and ``assert_permission_map``.
"""

from __future__ import annotations

from rinkline.errors import ConfigError

ROLES = ("viewer", "operator", "manager", "admin")
ROLE_RANK = {role: rank for rank, role in enumerate(ROLES)}

# Minimum role per command, grouped by role so the sensitive surface is
# readable at a glance: anything exposing personal data (holder names,
# claimant names, host contacts, gift-card codes, coach rates) sits at
# operator or above, and money-moving or destructive commands at
# manager. Pinned both ways against cli.COMMANDS in tests and at
# startup via assert_permission_map().
_COMMANDS_BY_ROLE: dict[str, tuple[str, ...]] = {
    "viewer": (
        "coaches available",
        "leagues playoffs",
        "refrigeration summary",
        "refrigeration exposure",
        "lockers occupancy",
        "system health",
        "sheets list",
        "sheets show",
        "sessions list",
        "sessions show",
        "rentals list",
        "rentals recommend",
        "incidents list",
        "lessons list",
        "lessons show",
        "leagues list",
        "leagues standings",
        "teams list",
        "games list",
        "memberships plans",
        "lockers quote",
        "concessions list",
        "maintenance list",
        "refrigeration list",
        "refrigeration alerts",
        "parties quote",
    ),
    "operator": (
        "coaches availability-list",
        "lessons waitlist-join",
        "lessons waitlist-list",
        "lessons waitlist-promote",
        "lessons waitlist-accept",
        "lessons withdraw",
        "lessons milestone-record",
        "lessons progress",
        "players register",
        "players list",
        "players release",
        "players injure",
        "players return",
        "teams roster",
        "parties pay",
        "parties guests-add",
        "parties guests-rsvp",
        "parties complete",
        "refrigeration acknowledge",
        "refrigeration ack-list",
        "lost search",
        "lost transfer",
        "lost transfers",
        "giftcards topup",
        "giftcards history",
        "giftcards transfer",
        "concessions order",
        "concessions orders",
        "concessions receive",
        "concessions refund",
        "lockers inspect",
        "lockers inspections",
        "lockers renew",
        "lockers transfer",
        "lockers maintenance",
        "sheets resurface",
        "sessions admit",
        "rentals rent",
        "rentals return",
        "incidents report",
        "incidents triage",
        "incidents resolve",
        "lessons enrol",
        "lessons assess",
        "games record",
        "games forfeit",
        "memberships add",
        "memberships list",
        "memberships show",
        "memberships check",
        "memberships freeze",
        "lockers list",
        "lockers assign",
        "lockers release",
        "lockers overdue",
        "concessions sell",
        "concessions restock",
        "concessions low-stock",
        "concessions sales",
        "giftcards issue",
        "giftcards show",
        "giftcards list",
        "giftcards redeem",
        "maintenance add",
        "maintenance assign",
        "maintenance start",
        "maintenance complete",
        "refrigeration record",
        "lost report",
        "lost list",
        "lost claim",
        "lost sweep",
        "parties book",
        "parties confirm",
    ),
    "manager": (
        "coaches availability-add",
        "lessons milestone-verify",
        "teams withdraw",
        "games reschedule",
        "games cancel",
        "parties payments",
        "parties balance",
        "parties guests-list",
        "parties amend-guests",
        "refrigeration resolve-alert",
        "refrigeration cost",
        "refrigeration forecast",
        "lost attempts",
        "lost ageing",
        "giftcards freeze",
        "giftcards unfreeze",
        "giftcards expiring",
        "concessions supplier-add",
        "concessions suppliers",
        "concessions order-cancel",
        "concessions summary",
        "lockers return-to-service",
        "lockers transfers",
        "system metrics",
        "actors list",
        "sheets add",
        "sheets close",
        "sheets reopen",
        "sessions add",
        "sessions cancel",
        "sessions refund",
        "rentals add-pair",
        "rentals retire",
        "incidents escalate",
        "coaches add",
        "coaches list",
        "lessons add",
        "lessons cancel",
        "leagues add",
        "teams add",
        "games schedule",
        "memberships renew",
        "memberships cancel",
        "lockers add",
        "lockers retire",
        "concessions add",
        "concessions write-off",
        "giftcards void",
        "giftcards expire",
        "giftcards liability",
        "maintenance cancel",
        "maintenance overdue",
        "refrigeration efficiency",
        "lost dispose",
        "parties list",
        "parties show",
        "parties cancel",
    ),
    "admin": ("actors add", "actors deactivate"),
}

PERMISSION_MAP: dict[str, str] = {
    command: role for role, commands in _COMMANDS_BY_ROLE.items() for command in commands
}


def assert_permission_map(commands: set[str]) -> None:
    """Pin the map to the registry in both directions."""
    listed = [command for group in _COMMANDS_BY_ROLE.values() for command in group]
    if len(listed) != len(set(listed)):
        raise ConfigError("permission map lists a command under two roles")
    mapped = set(PERMISSION_MAP)
    if mapped != commands:
        missing = sorted(commands - mapped)
        stale = sorted(mapped - commands)
        raise ConfigError(f"permission map drift: unmapped={missing} stale={stale}")
    bad = {cmd: role for cmd, role in PERMISSION_MAP.items() if role not in ROLE_RANK}
    if bad:
        raise ConfigError(f"permission map has unknown roles: {bad}")
