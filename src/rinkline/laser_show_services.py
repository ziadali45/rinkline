"""Service layer for laser_show: transactional domain logic.

Constants, pure rules, validators, and specs live in
``laser_show_domain``; this module keeps the functions that read
and write through the store and re-exports the domain names
existing callers import from here.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError
from rinkline.laser_show_domain import (
    CALIBRATION_VALID_DAYS,
    EFFECT_KINDS,
    EFFECT_SPEC,
    GROUP_DISCOUNT_BASIS_POINTS,
    GROUP_DISCOUNT_SEATS,
    LASER_CLASSES,
    MAX_SHOW_MINUTES,
    MIN_SHOW_MINUTES,
    PROJECTOR_SPEC,
    SAFETY_SPEC,
    SHOW_SPEC,
    SHOW_STATUSES,
    SPECS,
    TICKET_SPEC,
    _projector,
    _seats_sold,
    calibration_valid_until,
    exclusion_metres,
    refund_cents,
    ticket_total_cents,
)
from rinkline.store import Record, Store

__all__ = (
    "CALIBRATION_VALID_DAYS",
    "EFFECT_KINDS",
    "EFFECT_SPEC",
    "GROUP_DISCOUNT_BASIS_POINTS",
    "GROUP_DISCOUNT_SEATS",
    "LASER_CLASSES",
    "MAX_SHOW_MINUTES",
    "MIN_SHOW_MINUTES",
    "PROJECTOR_SPEC",
    "SAFETY_SPEC",
    "SHOW_SPEC",
    "SHOW_STATUSES",
    "SPECS",
    "TICKET_SPEC",
    "book_tickets",
    "buyer_history",
    "calibration_due_list",
    "calibration_valid_until",
    "cancel_show",
    "cancel_ticket",
    "confirm_show",
    "exclusion_metres",
    "laser_summary",
    "quote_tickets",
    "record_safety_check",
    "refund_cents",
    "show_position",
    "ticket_total_cents",
)


def book_tickets(
    store: Store,
    show_id: int,
    buyer_name: str,
    buyer_email: str,
    seats: int,
    booked_at: str,
) -> Record:
    """Sell seats; capacity and the group discount are computed."""
    show = store.get("laser_shows", show_id)
    row = store.add(
        "laser_tickets",
        show_id=show_id,
        buyer_name=buyer_name,
        buyer_email=buyer_email,
        seats=seats,
        total_cents=ticket_total_cents(int(show["ticket_cents"]), seats),
        booked_at=booked_at,
    )
    row["seats_sold"] = _seats_sold(store, show_id)
    row["seats_left"] = int(show["capacity"]) - int(row["seats_sold"])
    return row


def record_safety_check(
    store: Store, show_id: int, checked_at: str, checker_name: str, exclusion: int
) -> Record:
    """Record the exclusion measurement; the verdict is computed."""
    show = store.get("laser_shows", show_id)
    projector = _projector(store, int(show["projector_id"]))
    needed = exclusion_metres(int(projector["power_milliwatts"]))
    row = store.add(
        "laser_safety_checks",
        show_id=show_id,
        checked_at=checked_at,
        checker_name=checker_name,
        exclusion_metres=exclusion,
        passed=1 if exclusion >= needed else 0,
    )
    row["exclusion_needed_metres"] = needed
    return row


def confirm_show(store: Store, show_id: int, confirmed_at: str) -> Record:
    """Confirm only with fresh calibration and a passing safety check."""
    show = store.get_in("laser_shows", show_id, ("scheduled",), "show")
    projector = _projector(store, int(show["projector_id"]))
    valid_until = calibration_valid_until(str(projector["last_calibrated_at"]))
    if parse_ts(str(show["starts_at"])) > parse_ts(valid_until):
        raise ConflictError(
            f"projector {projector['label']!r} calibration lapses {valid_until}, before this show"
        )
    parse_ts(confirmed_at, "confirmed_at")
    checks = store.list("laser_safety_checks", where={"show_id": show_id, "status": "recorded"})
    if not any(int(row["passed"]) for row in checks):
        raise ConflictError("no passing safety check is recorded for this show")
    row = store.transition("laser_shows", show_id, "confirmed")
    row["seats_sold"] = _seats_sold(store, show_id)
    row["calibration_valid_until"] = valid_until
    return row


def cancel_ticket(store: Store, ticket_id: int, cancelled_at: str, by_venue: bool) -> Record:
    """Cancel tickets on the refund ladder, exact cents recorded."""
    ticket = store.get_in("laser_tickets", ticket_id, ("booked",), "ticket")
    show = store.get("laser_shows", int(ticket["show_id"]))
    refund = refund_cents(
        int(ticket["total_cents"]), str(show["starts_at"]), cancelled_at, by_venue
    )
    row = store.transition("laser_tickets", ticket_id, "cancelled", {"refunded_cents": refund})
    row["kept_cents"] = int(ticket["total_cents"]) - refund
    return row


def cancel_show(store: Store, show_id: int, cancelled_at: str) -> Record:
    """Venue cancellation: every live ticket refunds in full."""
    show = store.get_in("laser_shows", show_id, ("scheduled", "confirmed"), "show")
    refunded = 0
    with store.transaction():
        for ticket in store.list("laser_tickets", where={"show_id": show_id}):
            if ticket["status"] != "booked":
                continue
            amount = refund_cents(
                int(ticket["total_cents"]), str(show["starts_at"]), cancelled_at, True
            )
            store.transition(
                "laser_tickets", int(ticket["id"]), "cancelled", {"refunded_cents": amount}
            )
            refunded += amount
        row = store.transition("laser_shows", show_id, "cancelled")
    row["refunded_cents"] = refunded
    return row


def calibration_due_list(store: Store, at: datetime) -> list[Record]:
    """Projectors whose calibration has lapsed at an explicit date."""
    rows: list[Record] = []
    for item in store.list("laser_projectors", where={"status": "in_service"}, order="label"):
        due = calibration_valid_until(str(item["last_calibrated_at"]))
        if parse_ts(due) < at:
            rows.append(
                {
                    "label": item["label"],
                    "laser_class": item["laser_class"],
                    "last_calibrated_at": item["last_calibrated_at"],
                    "valid_until": due,
                    "days_overdue": (at - parse_ts(due)).days,
                }
            )
    return rows


def show_position(store: Store, show_id: int) -> Record:
    """Seats, money, safety, and effect costs for one show."""
    show = store.get("laser_shows", show_id)
    tickets = store.list("laser_tickets", where={"show_id": show_id})
    live = [row for row in tickets if row["status"] in ("booked", "checked_in")]
    checks = store.list("laser_safety_checks", where={"show_id": show_id, "status": "recorded"})
    effects = store.list("laser_effects", where={"show_id": show_id, "status": "recorded"})
    sold = _seats_sold(store, show_id)
    return {
        "show_id": show_id,
        "title": show["title"],
        "status": show["status"],
        "capacity": show["capacity"],
        "seats_sold": sold,
        "seats_left": int(show["capacity"]) - sold,
        "takings_cents": commands.total_cents(live, "total_cents"),
        "refunded_cents": commands.total_cents(tickets, "refunded_cents"),
        "safety_checks": len(checks),
        "safety_passed": sum(1 for row in checks if int(row["passed"])),
        "effects_cost_cents": commands.total_cents(effects, "cost_cents"),
        "effects_grams": commands.total_cents(effects, "quantity_grams"),
    }


def laser_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Shows, seats, takings, refunds, and effect costs in a window."""
    shows = store.between("laser_shows", "starts_at", start, end)
    tickets = store.between("laser_tickets", "booked_at", start, end)
    live = [row for row in tickets if row["status"] in ("booked", "checked_in")]
    effects = store.between("laser_effects", "used_at", start, end)
    return {
        "shows": len(shows),
        "shows_by_status": commands.counts_by(shows, "status", SHOW_STATUSES),
        "seats_sold": commands.total_cents(live, "seats"),
        "takings_cents": commands.total_cents(live, "total_cents"),
        "refunded_cents": commands.total_cents(tickets, "refunded_cents"),
        "effects_by_kind": commands.counts_by(effects, "kind", EFFECT_KINDS),
        "effects_cost_cents": commands.total_cents(effects, "cost_cents"),
    }


def quote_tickets(ticket_cents: int, seats: int, power_milliwatts: int) -> Record:
    """Ticket money and exclusion distance for a show (viewer-safe)."""
    return {
        "seats": seats,
        "total_cents": ticket_total_cents(ticket_cents, seats),
        "group_discount_applies": seats >= GROUP_DISCOUNT_SEATS,
        "exclusion_metres": exclusion_metres(power_milliwatts),
    }


def buyer_history(store: Store, buyer_email: str) -> list[Record]:
    """One buyer's tickets across shows, oldest booking first."""
    shows = {int(row["id"]): row for row in store.list("laser_shows")}
    rows: list[Record] = []
    for ticket in store.list("laser_tickets", order="booked_at"):
        if str(ticket["buyer_email"]).lower() != buyer_email.lower():
            continue
        show = shows[int(ticket["show_id"])]
        rows.append(
            {
                "ticket_id": ticket["id"],
                "title": show["title"],
                "starts_at": show["starts_at"],
                "seats": ticket["seats"],
                "status": ticket["status"],
                "total_cents": ticket["total_cents"],
                "refunded_cents": ticket["refunded_cents"],
            }
        )
    return rows
