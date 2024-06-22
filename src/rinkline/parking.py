"""Parking permits and stays: zones, grace, caps, and EV discipline.

Rules unique to this slice:
- Four zones price differently per started hour: accessible 50
  cents, standard 150, premium 300, EV 200. The first 15 minutes
  are free grace; after that each started hour bills in full, and
  a stay never bills more than ten hours however long it runs.
- EV bays are for charging, not storage: a stay past four hours in
  the EV zone adds a flat 1,000-cent overstay charge on top of the
  hourly charge, so the cap cannot make hogging a charger cheap.
- Permits price by whole days with commitment tiers: under 30 days
  full daily rate, 30-89 days 20% off, 90+ days 35% off, exact to
  the cent. Daily rate is eight hourly units of the zone.
- A stay covered by a paid-up active permit for the same plate and
  zone, covering both entry and exit, charges zero and records the
  permit it used. A permit that expires mid-stay does not cover
  the stay; the hourly charge applies in full.
- One plate cannot be parked twice at once, and cannot hold two
  overlapping active permits in the same zone.
- Plates and holder emails are personal data: permit and stay
  reads need an operator, the permit register and revenue summary
  need a manager, and only counts and quotes are viewer-safe.
"""

from __future__ import annotations

import math
import re

from rinkline import commands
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


@commands.options("zone", "entered_at", "exited_at")
def quote(_ctx: commands.Context, args: commands.Args) -> Record:
    return stay_charge_cents(
        commands.require(args, "zone"),
        commands.require(args, "entered_at"),
        commands.require(args, "exited_at"),
    )


@commands.options("plate", "holder_name", "holder_email", "zone", "starts_at", "ends_at")
def add_permit(ctx: commands.Context, args: commands.Args) -> Record:
    permit = ctx.store.create(
        "parking_permits",
        {key: commands.require(args, key) for key in add_permit.options},  # type: ignore[attr-defined]
    )
    permit["balance_cents"] = int(permit["price_cents"]) - int(permit["paid_cents"])
    return permit


list_permits = commands.lister("parking_permits", order="starts_at", filters=("zone", "status"))
list_stays = commands.lister("parking_stays", order="entered_at", filters=("zone", "status"))


@commands.options("id", "amount_cents", "at")
def pay_permit(ctx: commands.Context, args: commands.Args) -> Record:
    permit = commands.get_guarded(
        ctx, "parking_permits", args, ("active",), "permit #{id} is {status}"
    )
    amount = commands.require_payment_cents(args)
    paid = commands.paid_total_cents(permit, amount, "price_cents", "price")
    updated = ctx.store.update("parking_permits", int(permit["id"]), {"paid_cents": paid})
    updated["balance_cents"] = int(permit["price_cents"]) - paid
    return updated


@commands.options("id", "at")
def cancel_permit(ctx: commands.Context, args: commands.Args) -> Record:
    permit = commands.get_guarded(
        ctx, "parking_permits", args, ("active",), "permit #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    starts = parse_ts(str(permit["starts_at"]))
    ends = parse_ts(str(permit["ends_at"]))
    if at >= ends:
        raise ConflictError("permit has already ended; expire it instead")
    total_minutes = minutes_between(starts, ends)
    unused = min(total_minutes, max(0.0, minutes_between(at, ends)))
    refund = round(int(permit["paid_cents"]) * unused / total_minutes) if total_minutes else 0
    done = ctx.store.transition("parking_permits", int(permit["id"]), "cancelled")
    done["refund_cents"] = refund
    done["unused_minutes"] = round(unused, 1)
    return done


@commands.options("plate", "zone", "entered_at")
def enter(ctx: commands.Context, args: commands.Args) -> Record:
    return ctx.store.create(
        "parking_stays",
        {
            "plate": commands.require(args, "plate"),
            "zone": commands.require(args, "zone"),
            "entered_at": commands.require(args, "entered_at"),
        },
    )


def _covering_permit(store: Store, stay: Record, exited_at: str) -> Record | None:
    """Paid-up active permit covering the whole stay, if one exists."""
    entered = parse_ts(str(stay["entered_at"]))
    exited = parse_ts(exited_at, "exited_at")
    for permit in store.list(
        "parking_permits", where={"plate": stay["plate"], "zone": stay["zone"], "status": "active"}
    ):
        if int(permit["paid_cents"]) < int(permit["price_cents"]):
            continue
        if parse_ts(str(permit["starts_at"])) <= entered and exited <= parse_ts(
            str(permit["ends_at"])
        ):
            return permit
    return None


@commands.options("id", "exited_at")
def exit_stay(ctx: commands.Context, args: commands.Args) -> Record:
    stay = commands.get_guarded(ctx, "parking_stays", args, ("parked",), "stay #{id} is {status}")
    exited_at = commands.require(args, "exited_at")
    priced = stay_charge_cents(str(stay["zone"]), str(stay["entered_at"]), exited_at)
    permit = _covering_permit(ctx.store, stay, exited_at)
    charge = 0 if permit is not None else int(priced["charge_cents"])
    done = ctx.store.transition(
        "parking_stays",
        int(stay["id"]),
        "exited",
        {
            "exited_at": exited_at,
            "charge_cents": charge,
            "permit_id": permit["id"] if permit is not None else None,
        },
    )
    done.update(priced)
    done["charge_cents"] = charge
    done["covered_by_permit"] = permit["id"] if permit is not None else None
    return done


@commands.options()
def occupancy(ctx: commands.Context, _args: commands.Args) -> Record:
    """Parked counts per zone against spaces; no plates, viewer-safe."""
    parked = ctx.store.list("parking_stays", where={"status": "parked"})
    zones: dict[str, Record] = {}
    for zone in ZONES:
        used = sum(1 for row in parked if row["zone"] == zone)
        zones[zone] = {
            "spaces": ZONE_SPACES[zone],
            "parked": used,
            "free": ZONE_SPACES[zone] - used,
            "occupancy_pct": round(100.0 * used / ZONE_SPACES[zone], 1),
        }
    return {"zones": zones, "parked_total": len(parked)}


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    stays = commands.window_rows(ctx.store, "parking_stays", "entered_at", args)
    exited = [row for row in stays if row["status"] == "exited"]
    permits = commands.window_rows(ctx.store, "parking_permits", "starts_at", args)
    by_zone: dict[str, Record] = {}
    for row in exited:
        bucket = by_zone.setdefault(
            str(row["zone"]), {"stays": 0, "charge_cents": 0, "permit_covered": 0}
        )
        bucket["stays"] += 1
        bucket["charge_cents"] += int(row["charge_cents"])
        if row["permit_id"] is not None:
            bucket["permit_covered"] += 1
    return {
        "stays_entered": len(stays),
        "stays_exited": len(exited),
        "stay_charge_cents": commands.total_cents(exited, "charge_cents"),
        "permits_started": len(permits),
        "permit_price_cents": commands.total_cents(permits, "price_cents"),
        "permit_paid_cents": commands.total_cents(permits, "paid_cents"),
        "by_zone": by_zone,
    }


COMMANDS = (
    commands.cmd("parking quote", "Stay charge with grace, cap, EV overstay.", quote),
    commands.cmd("parking permit", "Issue a priced parking permit.", add_permit),
    commands.cmd("parking permits", "List permits (holders, manager).", list_permits),
    commands.cmd("parking permit-pay", "Pay toward a permit.", pay_permit),
    commands.cmd("parking permit-cancel", "Cancel; unused share refunded.", cancel_permit),
    commands.cmd("parking enter", "Record a vehicle entering.", enter),
    commands.cmd("parking exit", "Exit and charge, or permit-cover.", exit_stay),
    commands.cmd("parking stays", "List stays (plates, operator).", list_stays),
    commands.cmd("parking occupancy", "Parked counts per zone, no plates.", occupancy),
    commands.cmd("parking summary", "Parking revenue over a window (manager).", summary),
)
