"""Lockers waitlist domain: constants, pure rules, validators, and specs.

Split from ``lockers_waitlist`` so the declarative half reads separately
from the service and CLI layer; ``lockers_waitlist`` re-exports these
names for existing callers.
"""

from __future__ import annotations

from rinkline.errors import ConflictError
from rinkline.lockers_reports import (
    MONTHLY_RENT_CENTS,
)
from rinkline.store import Record, Spec, Store, count, stamp, status, text

OFFER_HOURS = 48
LIVE_WAITLIST_STATUSES = ("waiting", "offered")


def _validate_waitlist(store: Store, values: Record) -> None:
    # Same-holder match is case-insensitive in SQL; size, zone,
    # and live status narrow in the same bound query.
    rows = store.list_lower(
        "locker_waitlist",
        "holder_name",
        str(values["holder_name"]),
        where={
            "size": values["size"],
            "zone": values["zone"],
            "status": LIVE_WAITLIST_STATUSES,
        },
    )
    if any(other["id"] != values.get("id") for other in rows):
        raise ConflictError(
            f"{values['holder_name']!r} already queues for a {values['size']} "
            f"locker in {values['zone']}"
        )


WAITLIST_SPEC = Spec(
    table="locker_waitlist",
    fields=(
        text("holder_name"),
        text("size", choices=tuple(MONTHLY_RENT_CENTS)),
        text("zone", 40),
        stamp("joined_at"),
        count("offered_locker_id", minimum=1, required=False),
        stamp("offer_expires_at", required=False),
        status("waiting", ("waiting", "offered", "accepted", "cancelled", "expired")),
    ),
    transitions={
        "waiting": ("offered", "cancelled"),
        "offered": ("accepted", "cancelled", "expired"),
    },
    before_create=_validate_waitlist,
)

SPECS = {WAITLIST_SPEC.table: WAITLIST_SPEC}
