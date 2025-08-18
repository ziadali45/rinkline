"""Service layer for laser_show: specs, pure rules, domain logic.

Split from ``laser_show`` so the declarative and transactional
half reads separately from the CLI wiring; ``laser_show``
re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import minutes_between, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, creating, recorded_spec, specs_of

LASER_CLASSES = ("class_2", "class_3r", "class_3b", "class_4")
EFFECT_KINDS = ("fog", "confetti", "pyro", "snow")
CALIBRATION_VALID_DAYS = 90
GROUP_DISCOUNT_SEATS = 10
GROUP_DISCOUNT_BASIS_POINTS = 1_500
MIN_SHOW_MINUTES = 10
MAX_SHOW_MINUTES = 180
SHOW_STATUSES = ("scheduled", "confirmed", "completed", "cancelled")


def exclusion_metres(power_milliwatts: int) -> int:
    """Audience exclusion distance by projector power, whole metres.

    The bands step with the square-root shape of beam spread:
    each doubling of power buys roughly half again the
    distance, stated as exact bands so a checker measures
    against a number, not a formula on a phone.
    """
    if power_milliwatts < 1:
        raise ValidationError("power_milliwatts must be positive")
    if power_milliwatts <= 5:
        return 3
    if power_milliwatts <= 50:
        return 6
    if power_milliwatts <= 500:
        return 10
    if power_milliwatts <= 2_000:
        return 15
    return 25


def ticket_total_cents(ticket_cents: int, seats: int) -> int:
    """Exact ticket money with the group discount in basis points."""
    if ticket_cents < 1:
        raise ValidationError("ticket_cents must be positive")
    if seats < 1:
        raise ValidationError("seats must be positive")
    gross = ticket_cents * seats
    if seats >= GROUP_DISCOUNT_SEATS:
        return gross - gross * GROUP_DISCOUNT_BASIS_POINTS // 10_000
    return gross


def refund_cents(total: int, starts_at: str, cancelled_at: str, by_venue: bool) -> int:
    """Refund ladder by notice; a venue cancellation refunds in full."""
    if total < 0:
        raise ValidationError("total must not be negative")
    if by_venue:
        return total
    notice = parse_ts(starts_at, "starts_at") - parse_ts(cancelled_at, "cancelled_at")
    if notice >= timedelta(days=7):
        return total
    if notice >= timedelta(days=2):
        return total // 2
    return 0


def calibration_valid_until(last_calibrated_at: str) -> str:
    """Last date a calibration covers, exact days after it was done."""
    moment = parse_ts(last_calibrated_at, "last_calibrated_at") + timedelta(
        days=CALIBRATION_VALID_DAYS
    )
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _projector(store: Store, projector_id: int) -> Record:
    return store.get("laser_projectors", projector_id)


def _check_projector(_store: Store, values: Record) -> None:
    exclusion_metres(int(values["power_milliwatts"]))
    if values["laser_class"] == "class_4" and int(values["power_milliwatts"]) <= 500:
        raise ValidationError("a class 4 projector is over 500 milliwatts by definition")
    if values["laser_class"] == "class_2" and int(values["power_milliwatts"]) > 5:
        raise ValidationError("a class 2 projector is at most 5 milliwatts by definition")


def _check_show(store: Store, values: Record) -> None:
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "laser show")
    minutes = int(minutes_between(starts, ends))
    if not MIN_SHOW_MINUTES <= minutes <= MAX_SHOW_MINUTES:
        raise ValidationError(
            f"a laser show runs {MIN_SHOW_MINUTES}-{MAX_SHOW_MINUTES} minutes: {minutes}"
        )
    ticket_total_cents(int(values["ticket_cents"]), 1)
    if not creating(values):
        return
    projector = _projector(store, int(values["projector_id"]))
    if projector["status"] != "in_service":
        raise ConflictError(f"projector {projector['label']!r} is {projector['status']}")
    for other in store.list("laser_shows", where={"projector_id": projector["id"]}):
        if other["status"] in ("cancelled", "completed"):
            continue
        clash = parse_ts(str(other["starts_at"])) < ends and starts < parse_ts(
            str(other["ends_at"])
        )
        if clash:
            raise ConflictError(
                f"projector {projector['label']!r} already plays show #{other['id']} then"
            )


def _seats_sold(store: Store, show_id: int) -> int:
    return sum(
        int(row["seats"])
        for row in store.list("laser_tickets", where={"show_id": show_id})
        if row["status"] in ("booked", "checked_in")
    )


def _check_ticket(store: Store, values: Record) -> None:
    show = store.get("laser_shows", int(values["show_id"]))
    expected = ticket_total_cents(int(show["ticket_cents"]), int(values["seats"]))
    if int(values["total_cents"]) != expected:
        raise ValidationError(f"total_cents must be the computed {expected}")
    if not creating(values):
        return
    if show["status"] not in ("scheduled", "confirmed"):
        raise ConflictError(f"show {show['title']!r} is {show['status']}")
    sold = _seats_sold(store, int(show["id"]))
    if sold + int(values["seats"]) > int(show["capacity"]):
        raise ConflictError(
            f"show {show['title']!r} has {sold} seats sold; capacity is {show['capacity']}"
        )
    if parse_ts(str(values["booked_at"])) >= parse_ts(str(show["starts_at"])):
        raise ValidationError("tickets cannot be sold after the show starts")


def _check_safety(store: Store, values: Record) -> None:
    show = store.get("laser_shows", int(values["show_id"]))
    projector = _projector(store, int(show["projector_id"]))
    needed = exclusion_metres(int(projector["power_milliwatts"]))
    expected = 1 if int(values["exclusion_metres"]) >= needed else 0
    if int(values["passed"]) != expected:
        raise ValidationError(
            f"passed must be the computed {expected}; this projector needs "
            f"{needed} metres of exclusion"
        )
    if creating(values) and parse_ts(str(values["checked_at"])) > parse_ts(str(show["starts_at"])):
        raise ValidationError("the safety check must finish before the show starts")


def _check_effect(store: Store, values: Record) -> None:
    if not creating(values):
        return
    show = store.get("laser_shows", int(values["show_id"]))
    if values["kind"] == "pyro" and show["status"] != "confirmed":
        raise ConflictError("pyro is loaded only for a confirmed show")
    if parse_ts(str(values["used_at"])) < parse_ts(str(show["starts_at"])):
        raise ValidationError("an effect cannot be used before the show starts")


PROJECTOR_SPEC = spec(
    "laser_projectors",
    label=text(max_length=40),
    laser_class=text(choices=LASER_CLASSES),
    power_milliwatts=count(minimum=1, maximum=50_000),
    last_calibrated_at=stamp(),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("label",),
    transitions=SERVICE_TRANSITIONS,
    validate=_check_projector,
)

SHOW_SPEC = spec(
    "laser_shows",
    projector_id=ref(),
    title=text(max_length=80),
    venue_label=text(max_length=80),
    starts_at=stamp(),
    ends_at=stamp(),
    ticket_cents=money(),
    capacity=count(minimum=1, maximum=5_000),
    status=status("scheduled", SHOW_STATUSES),
    transitions={
        "scheduled": ("confirmed", "cancelled"),
        "confirmed": ("completed", "cancelled"),
    },
    validate=_check_show,
)

TICKET_SPEC = spec(
    "laser_tickets",
    show_id=ref(),
    buyer_name=text(max_length=80),
    buyer_email=email("buyer_email"),
    seats=count(minimum=1, maximum=100),
    total_cents=money(),
    refunded_cents=money(default=0),
    booked_at=stamp(),
    status=status("booked", ("booked", "checked_in", "cancelled", "no_show")),
    transitions={"booked": ("checked_in", "cancelled", "no_show")},
    validate=_check_ticket,
)

SAFETY_SPEC = recorded_spec(
    "laser_safety_checks",
    show_id=ref(),
    checked_at=stamp(),
    checker_name=text(max_length=80),
    exclusion_metres=count(maximum=200),
    passed=flag(),
    validate=_check_safety,
)

EFFECT_SPEC = recorded_spec(
    "laser_effects",
    show_id=ref(),
    kind=text(choices=EFFECT_KINDS),
    quantity_grams=count(minimum=1, maximum=1_000_000),
    cost_cents=money(),
    used_at=stamp(),
    validate=_check_effect,
)

SPECS = specs_of(PROJECTOR_SPEC, SHOW_SPEC, TICKET_SPEC, SAFETY_SPEC, EFFECT_SPEC)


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
