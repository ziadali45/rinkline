"""Secondary coolant brine: glycol strength is freeze protection.

Rules unique to this slice:
- Strength is measured in tenths of a percent by refractometer and
  the freeze point is read from the ethylene-glycol table below by
  exact linear interpolation between whole-percent points, never a
  guessed curve. A reading outside the table is refused.
- A circuit is safe only while its freeze point sits at least
  5.0 C below the coldest evaporator temperature it must survive;
  a weaker mix is flagged, not silently accepted.
- Top-ups record litres of neat glycol and water separately, and
  the predicted strength after mixing is exact volume-weighted
  arithmetic. A top-up that would pass circuit volume is refused.
- Losses are accounted: unexplained volume drop between readings
  beyond the tolerance opens a leak investigation in the same
  transaction as the reading that revealed it.
- Circuit names and the freeze table are viewer-safe. Readings and
  top-ups need an operator; circuits, leak closure, and the cost
  summary need a manager.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, money, ref, stamp, status, text

# Ethylene glycol freeze points, tenths of a degree C, by whole percent.
FREEZE_TABLE_TENTHS = {
    20: -78,
    25: -107,
    30: -147,
    35: -193,
    40: -247,
    45: -312,
    50: -365,
}
SAFETY_MARGIN_TENTHS = 50  # freeze point 5.0 C below duty temperature
LOSS_TOLERANCE_LITRES = 25


def freeze_point_tenths(strength_tenths_pct: int) -> int:
    """Interpolated freeze point for a strength in tenths of a percent."""
    whole, remainder = divmod(strength_tenths_pct, 10)
    if whole not in FREEZE_TABLE_TENTHS or (remainder and whole + 1 not in FREEZE_TABLE_TENTHS):
        raise ValidationError(
            f"glycol strength {strength_tenths_pct / 10:.1f}% is outside the freeze table"
        )
    low = FREEZE_TABLE_TENTHS[whole]
    if not remainder:
        return low
    high = FREEZE_TABLE_TENTHS[whole + 1]
    return low + (high - low) * remainder // 10


def is_safe(strength_tenths_pct: int, duty_temp_tenths_c: int) -> bool:
    """Safe when the freeze point clears duty temperature by the margin."""
    return freeze_point_tenths(strength_tenths_pct) <= duty_temp_tenths_c - SAFETY_MARGIN_TENTHS


def mixed_strength_tenths(
    volume_litres: int, strength_tenths_pct: int, glycol_litres: int, water_litres: int
) -> int:
    """Volume-weighted strength after a top-up, exact integer tenths."""
    total = volume_litres + glycol_litres + water_litres
    if total < 1:
        raise ValidationError("circuit volume must be at least 1 litre")
    glycol_tenths = volume_litres * strength_tenths_pct + glycol_litres * 1000
    return glycol_tenths // total


def _validate_circuit(_store: Store, values: Record) -> None:
    if int(values["volume_litres"]) > int(values["capacity_litres"]):
        raise ValidationError("brine volume exceeds circuit capacity")
    freeze_point_tenths(int(values["strength_tenths_pct"]))


def _validate_reading(store: Store, values: Record) -> None:
    circuit = store.get("brine_circuits", int(values["circuit_id"]))
    if circuit["status"] == "decommissioned" and "id" not in values:
        raise ConflictError(f"circuit {circuit['code']} is decommissioned")
    freeze_point_tenths(int(values["strength_tenths_pct"]))
    if int(values["volume_litres"]) > int(circuit["capacity_litres"]):
        raise ValidationError("reading volume exceeds circuit capacity")


def _validate_topup(store: Store, values: Record) -> None:
    circuit = store.get("brine_circuits", int(values["circuit_id"]))
    added = int(values["glycol_litres"]) + int(values["water_litres"])
    if added < 1 and "id" not in values:
        raise ValidationError("a top-up must add glycol, water, or both")
    if int(circuit["volume_litres"]) + added > int(circuit["capacity_litres"]):
        raise ValidationError("top-up passes circuit capacity")


def _validate_leak(store: Store, values: Record) -> None:
    store.get("brine_circuits", int(values["circuit_id"]))
    if int(values["loss_litres"]) < 1:
        raise ValidationError("loss_litres must be at least 1")


CIRCUIT_SPEC = Spec(
    table="brine_circuits",
    fields=(
        text("code", max_length=20),
        text("serves", max_length=60),
        count("capacity_litres", minimum=1, maximum=1_000_000),
        count("volume_litres", maximum=1_000_000),
        count("strength_tenths_pct", minimum=200, maximum=500),
        count("duty_temp_tenths_c", minimum=-600, maximum=0),
        status("running", ("running", "isolated", "decommissioned")),
    ),
    unique=("code",),
    transitions={
        "running": ("isolated", "decommissioned"),
        "isolated": ("running", "decommissioned"),
    },
    validate=_validate_circuit,
)

READING_SPEC = Spec(
    table="brine_readings",
    fields=(
        ref("circuit_id"),
        stamp("recorded_at"),
        text("recorded_by", max_length=60),
        count("strength_tenths_pct", minimum=200, maximum=500),
        count("volume_litres", maximum=1_000_000),
        count("temp_tenths_c", minimum=-600, maximum=600),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
    validate=_validate_reading,
)

TOPUP_SPEC = Spec(
    table="brine_topups",
    fields=(
        ref("circuit_id"),
        stamp("topped_at"),
        count("glycol_litres", maximum=100_000, default=0),
        count("water_litres", maximum=100_000, default=0),
        money("cost_cents", default=0),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
    validate=_validate_topup,
)

LEAK_SPEC = Spec(
    table="brine_leaks",
    fields=(
        ref("circuit_id"),
        stamp("opened_at"),
        count("loss_litres", maximum=1_000_000),
        text("suspected_area", max_length=80, required=False, default=""),
        stamp("closed_at", required=False),
        text("resolution", max_length=120, required=False, default=""),
        status("open", ("open", "closed")),
    ),
    transitions={"open": ("closed",)},
    validate=_validate_leak,
)

SPECS = {s.table: s for s in (CIRCUIT_SPEC, READING_SPEC, TOPUP_SPEC, LEAK_SPEC)}

catalogue = commands.catalogue_of(
    freeze_table_pct=sorted(FREEZE_TABLE_TENTHS),
    safety_margin_tenths_c=SAFETY_MARGIN_TENTHS,
    loss_tolerance_litres=LOSS_TOLERANCE_LITRES,
)
add_circuit = commands.creator(
    "brine_circuits",
    (
        "code",
        "serves",
        "capacity_litres",
        "volume_litres",
        "strength_tenths_pct",
        "duty_temp_tenths_c",
    ),
)
list_circuits = commands.lister("brine_circuits", order="code", filters=("status",))


@commands.options(
    "circuit_id", "recorded_at", "strength_tenths_pct", "volume_litres", "temp_tenths_c"
)
def record(ctx: commands.Context, args: commands.Args) -> Record:
    """Record a refractometer reading; a big loss opens a leak case."""
    circuit = ctx.store.get("brine_circuits", commands.require_int(args, "circuit_id"))
    commands.require_date(args, "recorded_at")
    volume = commands.require_int(args, "volume_litres")
    strength = commands.require_int(args, "strength_tenths_pct")
    with ctx.store.transaction():
        reading = ctx.store.create(
            "brine_readings",
            {
                "circuit_id": circuit["id"],
                "recorded_at": args["recorded_at"],
                "recorded_by": ctx.actor.name,
                "strength_tenths_pct": strength,
                "volume_litres": volume,
                "temp_tenths_c": commands.require_int(args, "temp_tenths_c"),
            },
        )
        ctx.store.update(
            "brine_circuits",
            int(circuit["id"]),
            {"volume_litres": volume, "strength_tenths_pct": strength},
        )
        loss = int(circuit["volume_litres"]) - volume
        reading["freeze_point_tenths_c"] = freeze_point_tenths(strength)
        reading["safe"] = is_safe(strength, int(circuit["duty_temp_tenths_c"]))
        reading["leak_opened"] = loss > LOSS_TOLERANCE_LITRES
        if reading["leak_opened"]:
            leak = ctx.store.create(
                "brine_leaks",
                {
                    "circuit_id": circuit["id"],
                    "opened_at": args["recorded_at"],
                    "loss_litres": loss,
                },
            )
            reading["leak_id"] = leak["id"]
    return reading


@commands.options("circuit_id", "topped_at", "glycol_litres", "water_litres", "cost_cents")
def topup(ctx: commands.Context, args: commands.Args) -> Record:
    """Top up a circuit; predicted strength is volume-weighted exact."""
    circuit = ctx.store.get("brine_circuits", commands.require_int(args, "circuit_id"))
    commands.require_date(args, "topped_at")
    glycol = commands.optional_int(args, "glycol_litres", 0)
    water = commands.optional_int(args, "water_litres", 0)
    with ctx.store.transaction():
        entry = ctx.store.create(
            "brine_topups",
            {
                "circuit_id": circuit["id"],
                "topped_at": args["topped_at"],
                "glycol_litres": glycol,
                "water_litres": water,
                "cost_cents": commands.optional_int(args, "cost_cents", 0),
            },
        )
        strength = mixed_strength_tenths(
            int(circuit["volume_litres"]), int(circuit["strength_tenths_pct"]), glycol, water
        )
        ctx.store.update(
            "brine_circuits",
            int(circuit["id"]),
            {
                "volume_litres": int(circuit["volume_litres"]) + glycol + water,
                "strength_tenths_pct": strength,
            },
        )
    entry["predicted_strength_tenths_pct"] = strength
    entry["freeze_point_tenths_c"] = freeze_point_tenths(strength)
    return entry


@commands.options("id", "closed_at", "resolution")
def close_leak(ctx: commands.Context, args: commands.Args) -> Record:
    """Close a leak investigation with its resolution (manager)."""
    commands.require_date(args, "closed_at")
    return ctx.store.transition(
        "brine_leaks",
        commands.require_int(args, "id"),
        "closed",
        {"closed_at": args["closed_at"], "resolution": commands.require(args, "resolution")},
    )


@commands.options()
def alerts(ctx: commands.Context, _args: commands.Args) -> list[Record]:
    """Running circuits whose mix is too weak for their duty."""
    rows: list[Record] = []
    for circuit in ctx.store.list("brine_circuits", where={"status": "running"}):
        strength = int(circuit["strength_tenths_pct"])
        if not is_safe(strength, int(circuit["duty_temp_tenths_c"])):
            rows.append(
                {
                    "code": circuit["code"],
                    "serves": circuit["serves"],
                    "strength_tenths_pct": strength,
                    "freeze_point_tenths_c": freeze_point_tenths(strength),
                    "duty_temp_tenths_c": circuit["duty_temp_tenths_c"],
                }
            )
    return rows


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Top-up cost, losses, and open leaks over a window (manager)."""
    topups = commands.window_rows(ctx.store, "brine_topups", "topped_at", args, status="recorded")
    leaks = ctx.store.list("brine_leaks")
    circuits = ctx.store.list("brine_circuits")
    return {
        "circuits": len(circuits),
        "unsafe_circuits": len(alerts(ctx, {})),
        "topups": len(topups),
        "glycol_litres": commands.total_cents(topups, "glycol_litres"),
        "water_litres": commands.total_cents(topups, "water_litres"),
        "cost_cents": commands.total_cents(topups, "cost_cents"),
        "open_leaks": commands.count_where(leaks, "status", "open"),
        "loss_litres": commands.total_cents(leaks, "loss_litres"),
    }


COMMANDS = (
    commands.cmd("brine catalogue", "Freeze table and safety margin.", catalogue),
    commands.cmd("brine circuits", "List brine circuits.", list_circuits),
    commands.cmd("brine alerts", "Circuits too weak for duty.", alerts),
    commands.cmd("brine circuit-add", "Add a circuit (manager).", add_circuit),
    commands.cmd("brine record", "Record a strength reading.", record),
    commands.cmd("brine topup", "Top up glycol or water.", topup),
    commands.cmd("brine leak-close", "Close a leak case (manager).", close_leak),
    commands.cmd("brine summary", "Brine cost and losses (manager).", summary),
)
