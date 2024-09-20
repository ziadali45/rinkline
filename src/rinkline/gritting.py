"""Winter gritting: salt, forecasts, and the car park surface.

Rules unique to this slice:
- Gritting is triggered by forecast road-surface temperature, not
  air temperature and not habit: at or under 1.0 C surface, salt
  goes down before the freeze; a run recorded against a warmer
  forecast needs a recorded reason.
- Salt quantity is exact: spread rate in grams per square metre
  times treated area, rounded up to whole kilograms, and stock
  cannot go negative. A run that would pass stock is refused.
- Residual salt counts: a second run inside the residual window
  after rain-free hours uses the reduced rate, computed here,
  so the car park is not salted twice at full rate by rota.
- The salt barn stock is reconciled by delivery and usage; a
  delivery cannot pass barn capacity.
- Routes and trigger are viewer-safe. Runs need an operator;
  deliveries, stock, and the season summary need a manager.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, money, ref, stamp, status, text

TRIGGER_SURFACE_TENTHS_C = 10
FULL_RATE_G_PER_M2 = 15
RESIDUAL_RATE_G_PER_M2 = 8
RESIDUAL_WINDOW_HOURS = 12
ROUTES = ("car_park", "entrance", "loading_bay", "footpaths", "all")


def salt_kg(area_m2: int, rate_g_per_m2: int) -> int:
    """Whole kilograms for an area at a spread rate, rounded up."""
    if area_m2 < 1 or rate_g_per_m2 < 1:
        raise ValidationError("area and rate must be at least 1")
    return -(-area_m2 * rate_g_per_m2 // 1000)


def rate_for(hours_since_last_run: int | None, rained_since: bool) -> int:
    """Spread rate: reduced while residual salt survives, else full."""
    if (
        hours_since_last_run is not None
        and hours_since_last_run <= RESIDUAL_WINDOW_HOURS
        and not rained_since
    ):
        return RESIDUAL_RATE_G_PER_M2
    return FULL_RATE_G_PER_M2


def _validate_run(store: Store, values: Record) -> None:
    if (
        int(values["forecast_surface_tenths_c"]) > TRIGGER_SURFACE_TENTHS_C
        and not str(values.get("reason") or "").strip()
        and "id" not in values
    ):
        raise ValidationError("forecast is above the gritting trigger; a reason is required")
    barn = store.get("salt_barns", int(values["barn_id"]))
    if int(values["salt_kg"]) > int(barn["stock_kg"]) and "id" not in values:
        raise ConflictError("run would pass salt stock on hand")


def _validate_delivery(store: Store, values: Record) -> None:
    barn = store.get("salt_barns", int(values["barn_id"]))
    if int(barn["stock_kg"]) + int(values["kg"]) > int(barn["capacity_kg"]):
        raise ValidationError("delivery passes barn capacity")


BARN_SPEC = Spec(
    table="salt_barns",
    fields=(
        text("name", max_length=60),
        count("capacity_kg", minimum=1, maximum=1_000_000),
        count("stock_kg", maximum=1_000_000, default=0),
        status("active", ("active", "closed")),
    ),
    unique=("name",),
    transitions={"active": ("closed",)},
)

RUN_SPEC = Spec(
    table="gritting_runs",
    fields=(
        ref("barn_id"),
        stamp("ran_at"),
        text("route", choices=ROUTES),
        count("area_m2", minimum=1, maximum=1_000_000),
        count("forecast_surface_tenths_c", minimum=-300, maximum=300),
        count("rate_g_per_m2", minimum=1, maximum=100),
        count("salt_kg", maximum=1_000_000, default=0),
        text("reason", max_length=120, required=False, default=""),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
    validate=_validate_run,
)

DELIVERY_SPEC = Spec(
    table="salt_deliveries",
    fields=(
        ref("barn_id"),
        stamp("delivered_at"),
        count("kg", minimum=1, maximum=1_000_000),
        money("cost_cents", default=0),
        text("supplier_ref", max_length=60),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
    validate=_validate_delivery,
)

SPECS = {s.table: s for s in (BARN_SPEC, RUN_SPEC, DELIVERY_SPEC)}

catalogue = commands.catalogue_of(
    routes=ROUTES,
    trigger_surface_tenths_c=TRIGGER_SURFACE_TENTHS_C,
    full_rate_g_per_m2=FULL_RATE_G_PER_M2,
    residual_rate_g_per_m2=RESIDUAL_RATE_G_PER_M2,
)
add_barn = commands.creator("salt_barns", ("name", "capacity_kg", "stock_kg"))
list_barns = commands.lister("salt_barns", order="name", filters=("status",))


@commands.options(
    "barn_id", "ran_at", "route", "area_m2", "forecast_surface_tenths_c", "reason", "rained_since"
)
def run(ctx: commands.Context, args: commands.Args) -> Record:
    """Record a gritting run; rate and salt computed, stock exact."""
    barn = ctx.store.get("salt_barns", commands.require_int(args, "barn_id"))
    ran_at = commands.require_date(args, "ran_at")
    previous = ctx.store.latest("gritting_runs", where={"barn_id": barn["id"]}, order="ran_at")
    hours: int | None = None
    if previous is not None:
        hours = int((ran_at - parse_ts(str(previous["ran_at"]))).total_seconds() // 3600)
    rate = rate_for(hours, commands.flag_value(args, "rained_since"))
    area = commands.require_int(args, "area_m2")
    kg = salt_kg(area, rate)
    with ctx.store.transaction():
        entry = ctx.store.create(
            "gritting_runs",
            {
                "barn_id": barn["id"],
                "ran_at": args["ran_at"],
                "route": commands.require(args, "route"),
                "area_m2": area,
                "forecast_surface_tenths_c": commands.require_int(
                    args, "forecast_surface_tenths_c"
                ),
                "rate_g_per_m2": rate,
                "salt_kg": kg,
                "reason": commands.optional(args, "reason"),
            },
        )
        ctx.store.update("salt_barns", int(barn["id"]), {"stock_kg": int(barn["stock_kg"]) - kg})
    entry["stock_remaining_kg"] = int(barn["stock_kg"]) - kg
    return entry


@commands.options("barn_id", "delivered_at", "kg", "cost_cents", "supplier_ref")
def deliver(ctx: commands.Context, args: commands.Args) -> Record:
    """Record a salt delivery into the barn (manager)."""
    barn = ctx.store.get("salt_barns", commands.require_int(args, "barn_id"))
    commands.require_date(args, "delivered_at")
    kg = commands.require_int(args, "kg")
    with ctx.store.transaction():
        entry = ctx.store.create(
            "salt_deliveries",
            {
                "barn_id": barn["id"],
                "delivered_at": args["delivered_at"],
                "kg": kg,
                "cost_cents": commands.optional_int(args, "cost_cents", 0),
                "supplier_ref": commands.require(args, "supplier_ref"),
            },
        )
        ctx.store.update("salt_barns", int(barn["id"]), {"stock_kg": int(barn["stock_kg"]) + kg})
    entry["stock_kg"] = int(barn["stock_kg"]) + kg
    return entry


@commands.options("area_m2", "residual")
def quote(_ctx: commands.Context, args: commands.Args) -> Record:
    """Salt needed for an area at full or residual rate."""
    area = commands.require_int(args, "area_m2")
    rate = RESIDUAL_RATE_G_PER_M2 if commands.flag_value(args, "residual") else FULL_RATE_G_PER_M2
    return {"area_m2": area, "rate_g_per_m2": rate, "salt_kg": salt_kg(area, rate)}


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Season salt usage and cost over a window (manager)."""
    runs = commands.window_rows(ctx.store, "gritting_runs", "ran_at", args, status="recorded")
    deliveries = commands.window_rows(
        ctx.store, "salt_deliveries", "delivered_at", args, status="recorded"
    )
    barns = ctx.store.list("salt_barns")
    return {
        "runs": len(runs),
        "salt_used_kg": commands.total_cents(runs, "salt_kg"),
        "area_treated_m2": commands.total_cents(runs, "area_m2"),
        "deliveries": len(deliveries),
        "salt_delivered_kg": commands.total_cents(deliveries, "kg"),
        "salt_cost_cents": commands.total_cents(deliveries, "cost_cents"),
        "stock_kg": commands.total_cents(barns, "stock_kg"),
        "by_route": {route: commands.count_where(runs, "route", route) for route in ROUTES},
    }


COMMANDS = (
    commands.cmd("gritting catalogue", "Routes and trigger.", catalogue),
    commands.cmd("gritting quote", "Salt needed for an area.", quote),
    commands.cmd("gritting run", "Record a gritting run.", run),
    commands.cmd("gritting barns", "Salt barns (manager).", list_barns),
    commands.cmd("gritting barn-add", "Add a salt barn (manager).", add_barn),
    commands.cmd("gritting deliver", "Salt delivery (manager).", deliver),
    commands.cmd("gritting summary", "Season summary (manager).", summary),
)
