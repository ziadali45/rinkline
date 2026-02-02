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
    holder = str(values["holder_name"]).lower()
    for other in store.list("locker_waitlist"):
        if other["status"] not in LIVE_WAITLIST_STATUSES or other["id"] == values.get("id"):
            continue
        same = (
            str(other["holder_name"]).lower() == holder
            and other["size"] == values["size"]
            and other["zone"] == values["zone"]
        )
        if same:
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
