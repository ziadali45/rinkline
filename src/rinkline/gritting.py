"""Winter gritting: salt, forecasts, and the car park surface.

Rules unique to this slice:
- Gritting is triggered by forecast road-surface temperature, not
  air temperature and not habit: at or under 1.0 C surface, salt
  goes down before the freeze; a run recorded against a warmer
  forecast needs a recorded reason.
- Salt quantity is exact: spread rate in grams per square metre
  times treated area, rounded up to whole kilograms, and stock
  cannot go negative. A run that would pass stock is refused
  inside the same transaction that would have deducted it.
- Residual salt counts: a second run inside the residual window
  after rain-free hours uses the reduced rate, computed here,
  so the car park is not salted twice at full rate by rota.
- The salt barn stock is reconciled by delivery and usage; a
  delivery cannot pass barn capacity, and stock on hand is the
  stored figure every run and delivery moves exactly once.
- Spreaders are calibrated against a target rate: the measured
  rate from a tray test must sit within the stated tolerance
  percent, or the calibration is recorded as failed and the
  spreader is flagged in the summary until it passes.
- Stock cover is computed, not felt: days of stock at the
  average run size in the window, and a reorder quantity that
  refills to capacity, both in exact kilograms.
- The service functions take a store and typed values; the CLI
  handlers only parse and delegate.
- Routes and trigger are viewer-safe. Runs and calibrations
  need an operator; deliveries, stock, calibrations register,
  and the season summary need a manager.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text

TRIGGER_SURFACE_TENTHS_C = 10
FULL_RATE_G_PER_M2 = 15
RESIDUAL_RATE_G_PER_M2 = 8
RESIDUAL_WINDOW_HOURS = 12
CALIBRATION_TOLERANCE_PCT = 10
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


def calibration_error_pct(target_g_per_m2: int, measured_g_per_m2: int) -> int:
    """Signed spreader error in whole percent of target, exact."""
    if target_g_per_m2 < 1:
        raise ValidationError("target rate must be at least 1")
    return (measured_g_per_m2 - target_g_per_m2) * 100 // target_g_per_m2


def calibration_passes(target_g_per_m2: int, measured_g_per_m2: int) -> bool:
    """True when measured rate sits inside the tolerance percent."""
    return abs(calibration_error_pct(target_g_per_m2, measured_g_per_m2)) <= (
        CALIBRATION_TOLERANCE_PCT
    )


def stock_cover_runs(stock_kg: int, average_run_kg: int) -> int:
    """Whole further runs the stock covers at the average run size."""
    if average_run_kg < 1:
        raise ValidationError("average run must be at least 1 kg")
    return stock_kg // average_run_kg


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
    expected = salt_kg(int(values["area_m2"]), int(values["rate_g_per_m2"]))
    if int(values["salt_kg"]) != expected:
        raise ValidationError(f"salt_kg must be the computed {expected}")


def _validate_delivery(store: Store, values: Record) -> None:
    barn = store.get("salt_barns", int(values["barn_id"]))
    if int(barn["stock_kg"]) + int(values["kg"]) > int(barn["capacity_kg"]):
        raise ValidationError("delivery passes barn capacity")


def _validate_calibration(_store: Store, values: Record) -> None:
    verdict = (
        "pass"
        if calibration_passes(int(values["target_g_per_m2"]), int(values["measured_g_per_m2"]))
        else "fail"
    )
    if values["verdict"] != verdict:
        raise ValidationError(f"verdict must be {verdict} for those rates")


BARN_SPEC = spec(
    "salt_barns",
    name=text(max_length=60),
    capacity_kg=count(minimum=1, maximum=1_000_000),
    stock_kg=count(maximum=1_000_000, default=0),
    status=status("active", ("active", "closed")),
    unique=("name",),
    transitions={"active": ("closed",)},
)

RUN_SPEC = spec(
    "gritting_runs",
    barn_id=ref(),
    ran_at=stamp(),
    route=text(choices=ROUTES),
    area_m2=count(minimum=1, maximum=1_000_000),
    forecast_surface_tenths_c=count(minimum=-300, maximum=300),
    rate_g_per_m2=count(minimum=1, maximum=100),
    salt_kg=count(maximum=1_000_000, default=0),
    reason=text(max_length=120, required=False, default=""),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_run,
)

DELIVERY_SPEC = spec(
    "salt_deliveries",
    barn_id=ref(),
    delivered_at=stamp(),
    kg=count(minimum=1, maximum=1_000_000),
    cost_cents=money(default=0),
    supplier_ref=text(max_length=60),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_delivery,
)

CALIBRATION_SPEC = spec(
    "gritting_calibrations",
    spreader_code=text(max_length=20),
    calibrated_at=stamp(),
    target_g_per_m2=count(minimum=1, maximum=100),
    measured_g_per_m2=count(minimum=1, maximum=100),
    verdict=text(choices=("pass", "fail")),
    calibrated_by=text(max_length=60),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_calibration,
)

SPECS = {s.table: s for s in (BARN_SPEC, RUN_SPEC, DELIVERY_SPEC, CALIBRATION_SPEC)}


# -- service layer ---------------------------------------------------
def record_run(
    store: Store,
    barn_id: int,
    ran_at: str,
    route: str,
    area_m2: int,
    forecast_surface_tenths_c: int,
    reason: str = "",
    rained_since: bool = False,
) -> Record:
    """Record a run; rate, salt, and stock deduction are exact."""
    barn = store.get("salt_barns", barn_id)
    ran = parse_ts(ran_at, "ran_at")
    previous = store.latest("gritting_runs", where={"barn_id": barn["id"]}, order="ran_at")
    hours: int | None = None
    if previous is not None:
        hours = int((ran - parse_ts(str(previous["ran_at"]))).total_seconds() // 3600)
    rate = rate_for(hours, rained_since)
    kg = salt_kg(area_m2, rate)
    with store.transaction():
        entry = store.create(
            "gritting_runs",
            {
                "barn_id": barn["id"],
                "ran_at": ran_at,
                "route": route,
                "area_m2": area_m2,
                "forecast_surface_tenths_c": forecast_surface_tenths_c,
                "rate_g_per_m2": rate,
                "salt_kg": kg,
                "reason": reason,
            },
        )
        store.update("salt_barns", int(barn["id"]), {"stock_kg": int(barn["stock_kg"]) - kg})
    entry["stock_remaining_kg"] = int(barn["stock_kg"]) - kg
    entry["residual_rate"] = rate == RESIDUAL_RATE_G_PER_M2
    return entry


def record_delivery(
    store: Store,
    barn_id: int,
    delivered_at: str,
    kg: int,
    cost_cents: int,
    supplier_ref: str,
) -> Record:
    """Record a delivery; stock rises by exactly the delivered kg."""
    barn = store.get("salt_barns", barn_id)
    parse_ts(delivered_at, "delivered_at")
    with store.transaction():
        entry = store.create(
            "salt_deliveries",
            {
                "barn_id": barn["id"],
                "delivered_at": delivered_at,
                "kg": kg,
                "cost_cents": cost_cents,
                "supplier_ref": supplier_ref,
            },
        )
        store.update("salt_barns", int(barn["id"]), {"stock_kg": int(barn["stock_kg"]) + kg})
    entry["stock_kg"] = int(barn["stock_kg"]) + kg
    entry["cost_per_kg_cents"] = cost_cents // kg if kg else 0
    return entry


def record_calibration(
    store: Store,
    spreader_code: str,
    calibrated_at: str,
    target_g_per_m2: int,
    measured_g_per_m2: int,
    calibrated_by: str,
) -> Record:
    """Tray-test a spreader; verdict computed from the tolerance."""
    parse_ts(calibrated_at, "calibrated_at")
    verdict = "pass" if calibration_passes(target_g_per_m2, measured_g_per_m2) else "fail"
    entry = store.create(
        "gritting_calibrations",
        {
            "spreader_code": spreader_code,
            "calibrated_at": calibrated_at,
            "target_g_per_m2": target_g_per_m2,
            "measured_g_per_m2": measured_g_per_m2,
            "verdict": verdict,
            "calibrated_by": calibrated_by,
        },
    )
    entry["error_pct"] = calibration_error_pct(target_g_per_m2, measured_g_per_m2)
    return entry


def season_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Season salt usage, cost, stock cover, and calibration state."""
    runs = store.list_between(
        "gritting_runs",
        "ran_at",
        format_ts(start),
        format_ts(end),
        where={"status": "recorded"},
    )
    deliveries = store.list_between(
        "salt_deliveries",
        "delivered_at",
        format_ts(start),
        format_ts(end),
        where={"status": "recorded"},
    )
    calibrations = store.list_between(
        "gritting_calibrations",
        "calibrated_at",
        format_ts(start),
        format_ts(end),
        where={"status": "recorded"},
    )
    barns = store.list("salt_barns")
    used = commands.total_cents(runs, "salt_kg")
    stock = commands.total_cents(barns, "stock_kg")
    capacity = commands.total_cents(barns, "capacity_kg")
    average = used // len(runs) if runs else 0
    return {
        "runs": len(runs),
        "salt_used_kg": used,
        "area_treated_m2": commands.total_cents(runs, "area_m2"),
        "deliveries": len(deliveries),
        "salt_delivered_kg": commands.total_cents(deliveries, "kg"),
        "salt_cost_cents": commands.total_cents(deliveries, "cost_cents"),
        "stock_kg": stock,
        "capacity_kg": capacity,
        "reorder_kg": max(0, capacity - stock),
        "average_run_kg": average,
        "stock_cover_runs": stock_cover_runs(stock, average) if average else 0,
        "by_route": commands.counts_by(runs, "route", ROUTES),
        "calibrations": len(calibrations),
        "calibrations_failed": commands.count_where(calibrations, "verdict", "fail"),
        "spreaders_failed": sorted(
            {str(r["spreader_code"]) for r in calibrations if r["verdict"] == "fail"}
        ),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    routes=ROUTES,
    trigger_surface_tenths_c=TRIGGER_SURFACE_TENTHS_C,
    full_rate_g_per_m2=FULL_RATE_G_PER_M2,
    residual_rate_g_per_m2=RESIDUAL_RATE_G_PER_M2,
    calibration_tolerance_pct=CALIBRATION_TOLERANCE_PCT,
)
add_barn = commands.creator("salt_barns", ("name", "capacity_kg", "stock_kg"))
list_barns = commands.lister("salt_barns", order="name", filters=("status",))
list_calibrations = commands.lister(
    "gritting_calibrations", order="calibrated_at", filters=("status", "verdict")
)


@commands.options(
    "barn_id", "ran_at", "route", "area_m2", "forecast_surface_tenths_c", "reason", "rained_since"
)
def run(ctx: commands.Context, args: commands.Args) -> Record:
    """Record a gritting run; rate and salt computed, stock exact."""
    commands.require_date(args, "ran_at")
    return record_run(
        ctx.store,
        commands.require_int(args, "barn_id"),
        args["ran_at"],
        commands.require(args, "route"),
        commands.require_int(args, "area_m2"),
        commands.require_int(args, "forecast_surface_tenths_c"),
        commands.optional(args, "reason"),
        commands.flag_value(args, "rained_since"),
    )


@commands.options("barn_id", "delivered_at", "kg", "cost_cents", "supplier_ref")
def deliver(ctx: commands.Context, args: commands.Args) -> Record:
    """Record a salt delivery into the barn (manager)."""
    commands.require_date(args, "delivered_at")
    return record_delivery(
        ctx.store,
        commands.require_int(args, "barn_id"),
        args["delivered_at"],
        commands.require_int(args, "kg"),
        commands.optional_int(args, "cost_cents", 0),
        commands.require(args, "supplier_ref"),
    )


@commands.options("spreader_code", "calibrated_at", "target_g_per_m2", "measured_g_per_m2")
def calibrate(ctx: commands.Context, args: commands.Args) -> Record:
    """Tray-test a spreader against its target rate."""
    commands.require_date(args, "calibrated_at")
    return record_calibration(
        ctx.store,
        commands.require(args, "spreader_code"),
        args["calibrated_at"],
        commands.require_int(args, "target_g_per_m2"),
        commands.require_int(args, "measured_g_per_m2"),
        ctx.actor.name,
    )


@commands.options("area_m2", "residual")
def quote(_ctx: commands.Context, args: commands.Args) -> Record:
    """Salt needed for an area at full or residual rate."""
    area = commands.require_int(args, "area_m2")
    rate = RESIDUAL_RATE_G_PER_M2 if commands.flag_value(args, "residual") else FULL_RATE_G_PER_M2
    return {"area_m2": area, "rate_g_per_m2": rate, "salt_kg": salt_kg(area, rate)}


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Season salt usage and cost over a window (manager)."""
    start, end = commands.date_window(args)
    return season_summary(ctx.store, start, end)


COMMANDS = commands.registry(
    "gritting",
    ("catalogue", "Routes and trigger.", catalogue),
    ("quote", "Salt needed for an area.", quote),
    ("run", "Record a gritting run.", run),
    ("calibrate", "Tray-test a spreader.", calibrate),
    ("barns", "Salt barns (manager).", list_barns),
    ("barn-add", "Add a salt barn (manager).", add_barn),
    ("deliver", "Salt delivery (manager).", deliver),
    ("calibrations", "Spreader calibrations (manager).", list_calibrations),
    ("summary", "Season summary (manager).", summary),
)
