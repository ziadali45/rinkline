"""Domain layer for laser_show: constants, pure rules, validators, specs.

Split from ``laser_show_services`` so the declarative half (what the
tables are and which writes refuse) reads separately from the
transactional service functions; ``laser_show_services`` re-exports
these names for existing callers, and ``laser_show`` wires the CLI.
"""

from __future__ import annotations

from datetime import timedelta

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
