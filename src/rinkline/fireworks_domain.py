"""Domain layer for fireworks: constants, pure rules, validators, specs.

Split from ``fireworks_services`` so the declarative half (what the
tables are and which writes refuse) reads separately from the
transactional service functions; the services module re-exports
these names for existing callers.
"""

from __future__ import annotations

from datetime import timedelta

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
