"""Service layer for fireworks: specs, pure rules, domain logic.

Split from ``fireworks`` so the declarative and transactional
half reads separately from the CLI wiring; ``fireworks``
re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline.dates import format_ts, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, specs_of
from rinkline.units import grams_from_kg as grams_from_kg

DISPLAY_STATUSES = ("scheduled", "confirmed", "fired", "cancelled")
SHELL_KINDS = ("shell", "cake", "mine", "roman_candle", "fountain")
WIND_LIMIT_KMH = 30
MISFIRE_WAIT_MINUTES = 30
LICENCE_VALID_DAYS = 365
MAX_DISPLAY_MINUTES = 30
# Fallout distance by largest calibre, whole metres: the crowd
# line steps with shell size, stated as exact bands.
FALLOUT_BANDS = ((50, 50), (75, 75), (100, 100), (150, 150), (200, 200))


def fallout_metres(calibre_mm: int) -> int:
    """Crowd-line distance for a shell calibre, whole metres."""
    if calibre_mm < 1:
        raise ValidationError("calibre_mm must be positive")
    for limit, metres in FALLOUT_BANDS:
        if calibre_mm <= limit:
            return metres
    raise ValidationError(f"calibre_mm over {FALLOUT_BANDS[-1][0]} is not fired from this site")


def wind_passes(wind_kmh: int) -> bool:
    """Whether the measured wind is inside the firing limit."""
    if wind_kmh < 0:
        raise ValidationError("wind_kmh must not be negative")
    return wind_kmh <= WIND_LIMIT_KMH


def licence_valid_until(issued_at: str) -> str:
    """Last date a firer's licence covers, exact days after issue."""
    return format_ts(parse_ts(issued_at, "issued_at") + timedelta(days=LICENCE_VALID_DAYS))


def misfire_clear_at(misfired_at: str) -> str:
    """Earliest approach after a misfire, exact minutes after."""
    moment = parse_ts(misfired_at, "misfired_at") + timedelta(minutes=MISFIRE_WAIT_MINUTES)
    return format_ts(moment)


def _display(store: Store, display_id: int) -> Record:
    return store.get("firework_displays", display_id)


def _check_display(store: Store, values: Record) -> None:
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "firework display")
    minutes = int((ends - starts).total_seconds()) // 60
    if minutes > MAX_DISPLAY_MINUTES:
        raise ValidationError(f"a display runs at most {MAX_DISPLAY_MINUTES} minutes: {minutes}")
    needed = fallout_metres(int(values["max_calibre_mm"]))
    if int(values["fallout_metres"]) < needed:
        raise ValidationError(
            f"fallout_metres must be at least the computed {needed} for this calibre"
        )
    if starts > parse_ts(licence_valid_until(str(values["licence_issued_at"]))):
        raise ValidationError("the firer's licence lapses before this display")
    if creating(values):
        clash = store.overlapping(
            "firework_displays",
            starts,
            ends,
            where={"site_label": values["site_label"]},
            skip_statuses=("cancelled",),
        )
        if clash is not None:
            raise ConflictError(
                f"site {values['site_label']!r} already hosts display #{clash['id']} then"
            )


def _check_shell(store: Store, values: Record) -> None:
    display = _display(store, int(values["display_id"]))
    if int(values["calibre_mm"]) > int(display["max_calibre_mm"]):
        raise ValidationError(
            f"calibre_mm passes the display's stated maximum {display['max_calibre_mm']}"
        )
    if creating(values) and display["status"] not in ("scheduled", "confirmed"):
        raise ConflictError(f"display {display['title']!r} is {display['status']}")


def _check_weather(store: Store, values: Record) -> None:
    display = _display(store, int(values["display_id"]))
    expected = 1 if wind_passes(int(values["wind_kmh"])) else 0
    if int(values["passed"]) != expected:
        raise ValidationError(
            f"passed must be the computed {expected}; the wind limit is {WIND_LIMIT_KMH} km/h"
        )
    if parse_ts(str(values["checked_at"])) > parse_ts(str(display["starts_at"])):
        raise ValidationError("the weather check finishes before the display starts")


def _check_ticket(store: Store, values: Record) -> None:
    display = _display(store, int(values["display_id"]))
    expected = int(display["ticket_cents"]) * int(values["seats"])
    if int(values["total_cents"]) != expected:
        raise ValidationError(f"total_cents must be the computed {expected}")
    if not creating(values):
        return
    if display["status"] not in ("scheduled", "confirmed"):
        raise ConflictError(f"display {display['title']!r} is {display['status']}")
    sold = store.sum_field(
        "firework_tickets",
        "seats",
        {"display_id": display["id"], "status": ("booked", "checked_in")},
    )
    if sold + int(values["seats"]) > int(display["capacity"]):
        raise ConflictError(
            f"display {display['title']!r} has {sold} seats sold; capacity is {display['capacity']}"
        )
    if parse_ts(str(values["booked_at"])) >= parse_ts(str(display["starts_at"])):
        raise ValidationError("tickets cannot be sold after the display starts")


def _check_misfire(store: Store, values: Record) -> None:
    display = _display(store, int(values["display_id"]))
    if parse_ts(str(values["approached_at"])) < parse_ts(
        misfire_clear_at(str(values["misfired_at"]))
    ):
        raise ValidationError(
            f"a misfire is approached after {MISFIRE_WAIT_MINUTES} minutes, not before"
        )
    if creating(values) and display["status"] != "fired":
        raise ConflictError(f"display {display['title']!r} is {display['status']}, not fired")


DISPLAY_SPEC = spec(
    "firework_displays",
    title=text(max_length=80),
    site_label=text(max_length=80),
    starts_at=stamp(),
    ends_at=stamp(),
    firer_name=text(),
    licence_issued_at=stamp(),
    max_calibre_mm=count(minimum=1, maximum=500),
    fallout_metres=count(minimum=1, maximum=1_000),
    ticket_cents=money(),
    capacity=count(minimum=1, maximum=20_000),
    status=status("scheduled", DISPLAY_STATUSES),
    transitions={
        "scheduled": ("confirmed", "cancelled"),
        "confirmed": ("fired", "cancelled"),
    },
    validate=_check_display,
)

SHELL_SPEC = recorded_spec(
    "firework_shells",
    display_id=ref(),
    kind=text(choices=SHELL_KINDS),
    calibre_mm=count(minimum=1, maximum=500),
    quantity=count(minimum=1, maximum=10_000),
    nec_grams=count(minimum=1, maximum=10_000_000),
    cost_cents=money(),
    validate=_check_shell,
)

WEATHER_SPEC = recorded_spec(
    "firework_weather_checks",
    display_id=ref(),
    checked_at=stamp(),
    wind_kmh=count(maximum=300),
    passed=flag(),
    checker_name=text(),
    validate=_check_weather,
)

TICKET_SPEC = spec(
    "firework_tickets",
    display_id=ref(),
    buyer_name=text(),
    buyer_email=email("buyer_email"),
    seats=count(minimum=1, maximum=100),
    total_cents=money(),
    refunded_cents=money(default=0),
    booked_at=stamp(),
    status=status("booked", ("booked", "checked_in", "cancelled", "no_show")),
    transitions={"booked": ("checked_in", "cancelled", "no_show")},
    validate=_check_ticket,
)

MISFIRE_SPEC = recorded_spec(
    "firework_misfires",
    display_id=ref(),
    misfired_at=stamp(),
    approached_at=stamp(),
    disposal=text(choices=("soaked", "destroyed", "returned_to_supplier")),
    handled_by=text(),
    validate=_check_misfire,
)

SPECS = specs_of(DISPLAY_SPEC, SHELL_SPEC, WEATHER_SPEC, TICKET_SPEC, MISFIRE_SPEC)


def confirm_display(store: Store, display_id: int, confirmed_at: str) -> Record:
    """Confirm only with a passing weather check and shells loaded."""
    display = store.get_in("firework_displays", display_id, ("scheduled",), "display")
    parse_ts(confirmed_at, "confirmed_at")
    checks = store.count(
        "firework_weather_checks",
        {"display_id": display_id, "status": "recorded", "passed": 1},
    )
    if not checks:
        raise ConflictError("no passing weather check is recorded for this display")
    shells = store.count("firework_shells", {"display_id": display_id, "status": "recorded"})
    if not shells:
        raise ConflictError("a display confirms with its shells loaded, not empty")
    row = store.transition("firework_displays", display_id, "confirmed")
    row["fallout_metres"] = display["fallout_metres"]
    return row


def record_weather_check(
    store: Store, display_id: int, checked_at: str, wind_kmh: int, checker_name: str
) -> Record:
    """Record the wind measurement; the verdict is computed."""
    return store.add(
        "firework_weather_checks",
        display_id=display_id,
        checked_at=checked_at,
        wind_kmh=wind_kmh,
        passed=1 if wind_passes(wind_kmh) else 0,
        checker_name=checker_name,
    )


def book_tickets(
    store: Store,
    display_id: int,
    buyer_name: str,
    buyer_email: str,
    seats: int,
    booked_at: str,
) -> Record:
    """Sell seats against capacity in the creating transaction."""
    display = _display(store, display_id)
    row = store.add(
        "firework_tickets",
        display_id=display_id,
        buyer_name=buyer_name,
        buyer_email=buyer_email,
        seats=seats,
        total_cents=int(display["ticket_cents"]) * seats,
        booked_at=booked_at,
    )
    sold = store.sum_field(
        "firework_tickets",
        "seats",
        {"display_id": display_id, "status": ("booked", "checked_in")},
    )
    row["seats_sold"] = sold
    row["seats_left"] = int(display["capacity"]) - sold
    return row


def cancel_display(store: Store, display_id: int, cancelled_at: str) -> Record:
    """Venue cancellation: every live ticket refunds in full."""
    store.get_in("firework_displays", display_id, ("scheduled", "confirmed"), "display")
    parse_ts(cancelled_at, "cancelled_at")
    refunded = 0
    with store.transaction():
        for ticket in store.list(
            "firework_tickets", where={"display_id": display_id, "status": "booked"}
        ):
            amount = int(ticket["total_cents"])
            store.transition(
                "firework_tickets", int(ticket["id"]), "cancelled", {"refunded_cents": amount}
            )
            refunded += amount
        row = store.transition("firework_displays", display_id, "cancelled")
    row["refunded_cents"] = refunded
    return row


def display_position(store: Store, display_id: int) -> Record:
    """Shells, explosive weight, seats, and money for one display."""
    display = _display(store, display_id)
    sold = store.sum_field(
        "firework_tickets",
        "seats",
        {"display_id": display_id, "status": ("booked", "checked_in")},
    )
    return {
        "display_id": display_id,
        "title": display["title"],
        "status": display["status"],
        "fallout_metres": display["fallout_metres"],
        "shells": store.sum_field(
            "firework_shells", "quantity", {"display_id": display_id, "status": "recorded"}
        ),
        "nec_grams": store.sum_field(
            "firework_shells", "nec_grams", {"display_id": display_id, "status": "recorded"}
        ),
        "shell_cost_cents": store.sum_field(
            "firework_shells", "cost_cents", {"display_id": display_id, "status": "recorded"}
        ),
        "seats_sold": sold,
        "seats_left": int(display["capacity"]) - sold,
        "takings_cents": store.sum_field(
            "firework_tickets",
            "total_cents",
            {"display_id": display_id, "status": ("booked", "checked_in")},
        ),
        "refunded_cents": store.sum_field(
            "firework_tickets", "refunded_cents", {"display_id": display_id}
        ),
        "weather_passed": store.count(
            "firework_weather_checks",
            {"display_id": display_id, "status": "recorded", "passed": 1},
        ),
        "misfires": store.count(
            "firework_misfires", {"display_id": display_id, "status": "recorded"}
        ),
    }


def fireworks_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Displays, shells, seats, and refunds over a window."""
    window = store.window(start, end)
    return {
        "displays": window.count("firework_displays", "starts_at"),
        "displays_by_status": window.groups(
            "firework_displays", "status", DISPLAY_STATUSES, "starts_at"
        ),
        "shells_by_kind": store.group_counts(
            "firework_shells", "kind", where={"status": "recorded"}, choices=SHELL_KINDS
        ),
        "nec_grams": store.sum_field("firework_shells", "nec_grams", {"status": "recorded"}),
        "seats_sold": window.total(
            "firework_tickets", "seats", "booked_at", status=("booked", "checked_in")
        ),
        "takings_cents": window.total(
            "firework_tickets", "total_cents", "booked_at", status=("booked", "checked_in")
        ),
        "refunded_cents": window.total("firework_tickets", "refunded_cents", "booked_at"),
        "misfires": window.count("firework_misfires", "misfired_at", status="recorded"),
    }


def quote_display(calibre_mm: int, wind_kmh: int, ticket_cents: int, seats: int) -> Record:
    """Fallout, wind verdict, and ticket money (viewer-safe)."""
    if ticket_cents < 1 or seats < 1:
        raise ValidationError("ticket_cents and seats must be positive")
    return {
        "fallout_metres": fallout_metres(calibre_mm),
        "wind_passes": wind_passes(wind_kmh),
        "total_cents": ticket_cents * seats,
    }
