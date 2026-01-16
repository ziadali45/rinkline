"""Parking domain: zone tariffs, plates, and stay specs.

Hourly zone rates, grace and EV rules, plate normalisation,
stay/permit pricing, validators, and specs, split from stays.
"""

from __future__ import annotations

import math
import re

from rinkline.dates import minutes_between, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Field, Record, Spec, Store, email, money, stamp, status, text

ZONES = ("accessible", "standard", "premium", "ev")
HOURLY_CENTS = {"accessible": 50, "standard": 150, "premium": 300, "ev": 200}
ZONE_SPACES = {"accessible": 12, "standard": 180, "premium": 40, "ev": 24}
GRACE_MINUTES = 15.0
MAX_BILLED_HOURS = 10
EV_FREE_HOURS = 4.0
EV_OVERSTAY_CENTS = 1_000
PERMIT_DAY_HOURS = 8
MAX_PERMIT_DAYS = 366.0
PLATE_PATTERN = r"[A-Z0-9][A-Z0-9-]{1,11}"


def normalise_plate(raw: str) -> str:
    """Canonical plate: upper case, spaces removed, shape checked."""
    plate = re.sub(r"\s+", "", raw.strip().upper())
    if not re.fullmatch(PLATE_PATTERN, plate):
        raise ValidationError(f"plate has an invalid shape: {raw!r}")
    return plate


def stay_charge_cents(zone: str, entered_at: str, exited_at: str) -> Record:
    """Exact charge for one stay, with the arithmetic stated.

    Grace first, then started hours, then the ten-hour cap, then
    the EV overstay flat charge past four hours.
    """
    if zone not in HOURLY_CENTS:
        raise ValidationError(f"zone must be one of {', '.join(ZONES)}: {zone!r}")
    entered = parse_ts(entered_at, "entered_at")
    exited = parse_ts(exited_at, "exited_at")
    require_order(entered, exited, "parking stay")
    minutes = minutes_between(entered, exited)
    billable = max(0.0, minutes - GRACE_MINUTES)
    started_hours = math.ceil(billable / 60.0) if billable > 0 else 0
    billed_hours = min(started_hours, MAX_BILLED_HOURS)
    hourly = billed_hours * HOURLY_CENTS[zone]
    overstay = EV_OVERSTAY_CENTS if zone == "ev" and minutes > EV_FREE_HOURS * 60 else 0
    return {
        "zone": zone,
        "minutes": round(minutes, 1),
        "grace_minutes": GRACE_MINUTES,
        "started_hours": started_hours,
        "billed_hours": billed_hours,
        "hourly_cents": hourly,
        "overstay_cents": overstay,
        "charge_cents": hourly + overstay,
    }


def permit_price_cents(zone: str, starts_at: str, ends_at: str) -> Record:
    """Permit price by whole days and commitment tier, exact cents."""
    if zone not in HOURLY_CENTS:
        raise ValidationError(f"zone must be one of {', '.join(ZONES)}: {zone!r}")
    starts = parse_ts(starts_at, "starts_at")
    ends = parse_ts(ends_at, "ends_at")
    require_order(starts, ends, "parking permit")
    days = math.ceil(minutes_between(starts, ends) / 1_440.0)
    if days > MAX_PERMIT_DAYS:
        raise ValidationError(f"a permit runs at most {MAX_PERMIT_DAYS:g} days: {days}")
    discount_pct = 35 if days >= 90 else 20 if days >= 30 else 0
    daily = HOURLY_CENTS[zone] * PERMIT_DAY_HOURS
    gross = daily * days
    price = round(gross * (100 - discount_pct) / 100)
    return {
        "zone": zone,
        "days": days,
        "daily_cents": daily,
        "discount_pct": discount_pct,
        "gross_cents": gross,
        "price_cents": price,
    }


def _validate_permit(store: Store, values: Record) -> None:
    values["plate"] = normalise_plate(str(values["plate"]))
    priced = permit_price_cents(
        str(values["zone"]), str(values["starts_at"]), str(values["ends_at"])
    )
    if int(values["price_cents"]) == 0:
        values["price_cents"] = priced["price_cents"]
    elif int(values["price_cents"]) != int(priced["price_cents"]):
        raise ValidationError("price_cents is derived from zone and dates; do not type it")
    starts = parse_ts(str(values["starts_at"]))
    ends = parse_ts(str(values["ends_at"]))
    for other in store.list(
        "parking_permits", where={"plate": values["plate"], "status": "active"}
    ):
        if values.get("id") == other["id"] or other["zone"] != values["zone"]:
            continue
        if starts < parse_ts(str(other["ends_at"])) and parse_ts(str(other["starts_at"])) < ends:
            raise ConflictError(f"plate already holds active permit #{other['id']} in this zone")


def _validate_stay(store: Store, values: Record) -> None:
    values["plate"] = normalise_plate(str(values["plate"]))
    if values.get("permit_id") is not None:
        permit = store.get("parking_permits", int(values["permit_id"]))
        if permit["plate"] != values["plate"]:
            raise ValidationError("permit plate does not match the stay plate")
    if values["status"] == "parked":
        for other in store.list(
            "parking_stays", where={"plate": values["plate"], "status": "parked"}
        ):
            if values.get("id") != other["id"]:
                raise ConflictError(f"plate is already parked in stay #{other['id']}")


PERMIT_SPEC = Spec(
    table="parking_permits",
    fields=(
        text("plate", 12),
        text("holder_name"),
        email("holder_email"),
        text("zone", choices=ZONES),
        stamp("starts_at"),
        stamp("ends_at"),
        money("price_cents", default=0),
        money("paid_cents", default=0),
        status("active", ("active", "cancelled", "expired")),
    ),
    transitions={"active": ("cancelled", "expired")},
    validate=_validate_permit,
)
STAY_SPEC = Spec(
    table="parking_stays",
    fields=(
        # Set at exit when a permit covers the stay, so not immutable.
        Field("permit_id", "int", required=False),
        text("plate", 12),
        text("zone", choices=ZONES),
        stamp("entered_at"),
        stamp("exited_at", required=False),
        money("charge_cents", default=0),
        status("parked", ("parked", "exited", "void")),
    ),
    transitions={"parked": ("exited", "void")},
    validate=_validate_stay,
)
SPECS = {spec.table: spec for spec in (PERMIT_SPEC, STAY_SPEC)}
