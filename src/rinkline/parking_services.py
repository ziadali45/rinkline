"""Service layer for parking: transactional logic over ``parking_domain``.

Split from ``parking`` so the declarative and transactional half
reads separately from the CLI wiring; ``parking`` re-exports these
names for existing callers.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.dates import minutes_between, parse_ts
from rinkline.errors import ConflictError
from rinkline.parking_domain import EV_FREE_HOURS as EV_FREE_HOURS
from rinkline.parking_domain import EV_OVERSTAY_CENTS as EV_OVERSTAY_CENTS
from rinkline.parking_domain import GRACE_MINUTES as GRACE_MINUTES
from rinkline.parking_domain import HOURLY_CENTS as HOURLY_CENTS
from rinkline.parking_domain import MAX_BILLED_HOURS as MAX_BILLED_HOURS
from rinkline.parking_domain import MAX_PERMIT_DAYS as MAX_PERMIT_DAYS
from rinkline.parking_domain import PERMIT_DAY_HOURS as PERMIT_DAY_HOURS
from rinkline.parking_domain import PERMIT_SPEC as PERMIT_SPEC
from rinkline.parking_domain import PLATE_PATTERN as PLATE_PATTERN
from rinkline.parking_domain import SPECS as SPECS
from rinkline.parking_domain import STAY_SPEC as STAY_SPEC
from rinkline.parking_domain import ZONE_SPACES as ZONE_SPACES
from rinkline.parking_domain import ZONES as ZONES
from rinkline.parking_domain import _validate_permit as _validate_permit
from rinkline.parking_domain import _validate_stay as _validate_stay
from rinkline.parking_domain import normalise_plate as normalise_plate
from rinkline.parking_domain import permit_price_cents as permit_price_cents
from rinkline.parking_domain import stay_charge_cents as stay_charge_cents
from rinkline.store import Record, Store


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
