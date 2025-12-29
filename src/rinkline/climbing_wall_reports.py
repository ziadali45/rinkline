"""Reports for the climbing wall: routes due and position.

Routes due for resetting, wall position, the window
summary, and the quote, split from the transactional
services in ``climbing_wall_services`` so safety reads stay
apart from bookings, ascents, and falls."""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline.climbing_wall_domain import BLOCK_MINUTES as BLOCK_MINUTES
from rinkline.climbing_wall_domain import BOOKING_STATUSES as BOOKING_STATUSES
from rinkline.climbing_wall_domain import _wall as _wall
from rinkline.climbing_wall_domain import ascent_points as ascent_points
from rinkline.climbing_wall_domain import climb_blocks as climb_blocks
from rinkline.climbing_wall_domain import climbing_fee_cents as climbing_fee_cents
from rinkline.climbing_wall_domain import wall_capacity as wall_capacity
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Record, Store


def routes_due(store: Store, at: datetime, within_days: int) -> list[Record]:
    """Open routes retiring inside a stated horizon, in SQL."""
    if not 0 <= within_days <= 365:
        raise ValidationError("within_days must be 0-365")
    rows = store.list_between(
        "climbing_routes",
        "retires_at",
        format_ts(at),
        format_ts(at + timedelta(days=within_days)),
        where={"status": "open"},
    )
    for row in rows:
        row["days_left"] = (parse_ts(str(row["retires_at"])) - at).days
    return rows


def wall_position(store: Store, wall_id: int) -> Record:
    """Routes, bookings, money, ascents, and falls for one wall."""
    wall = _wall(store, wall_id)
    bookings = store.list("climbing_bookings", where={"wall_id": wall_id})
    booking_ids = {int(row["id"]) for row in bookings}
    ascents = [
        row
        for row in store.list("climbing_ascents", where={"status": "recorded"})
        if int(row["booking_id"]) in booking_ids
    ]
    falls = [
        row
        for row in store.list("climbing_falls", where={"status": "recorded"})
        if int(row["booking_id"]) in booking_ids
    ]
    return {
        "wall_id": wall_id,
        "code": wall["code"],
        "kind": wall["kind"],
        "status": wall["status"],
        "capacity": wall_capacity(str(wall["kind"]), int(wall["lanes"])),
        "routes_open": store.count("climbing_routes", {"wall_id": wall_id, "status": "open"}),
        "bookings_by_status": store.group_counts(
            "climbing_bookings", "status", where={"wall_id": wall_id}, choices=BOOKING_STATUSES
        ),
        "paid_cents": sum(int(row["paid_cents"]) for row in bookings),
        "refunded_cents": sum(int(row["refunded_cents"]) for row in bookings),
        "ascent_points": sum(int(row["points"]) for row in ascents),
        "tops": sum(1 for row in ascents if int(row["topped"])),
        "falls": len(falls),
        "injuries": sum(1 for row in falls if int(row["injury"])),
    }


def climbing_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Bookings, climbers, money, and falls over a window."""
    window = store.window(start, end)
    bookings = window.rows("climbing_bookings", "starts_at")
    live = [row for row in bookings if row["status"] != "cancelled"]
    return {
        "bookings": len(bookings),
        "climbers": sum(int(row["party_size"]) for row in live),
        "fees_cents": sum(int(row["fee_cents"]) for row in live),
        "paid_cents": sum(int(row["paid_cents"]) for row in bookings),
        "refunded_cents": sum(int(row["refunded_cents"]) for row in bookings),
        "ascents": window.count("climbing_ascents", "climbed_at", status="recorded"),
        "ascent_points": window.total(
            "climbing_ascents", "points", "climbed_at", status="recorded"
        ),
        "falls": window.count("climbing_falls", "fell_at", status="recorded"),
        "injuries": window.count("climbing_falls", "fell_at", status="recorded", injury=1),
        "belay_failures": window.count(
            "climbing_belay_checks", "checked_at", status="recorded", passed=0
        ),
        "routes_open": store.count("climbing_routes", {"status": "open"}),
        "harnesses_hired": store.count("climbing_harnesses", {"status": "hired"}),
    }


def quote_climbing(
    block_cents: int,
    starts_at: str,
    ends_at: str,
    party_size: int,
    peak: bool,
    kind: str,
    lanes: int,
) -> Record:
    """Fee, blocks, and capacity for a party shape (viewer-safe)."""
    return {
        "fee_cents": climbing_fee_cents(block_cents, starts_at, ends_at, party_size, peak),
        "blocks": climb_blocks(starts_at, ends_at),
        "block_minutes": BLOCK_MINUTES,
        "capacity": wall_capacity(kind, lanes),
        "party_fits": party_size <= wall_capacity(kind, lanes),
    }
