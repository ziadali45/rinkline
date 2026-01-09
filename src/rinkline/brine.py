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
from rinkline.brine_domain import CIRCUIT_SPEC as CIRCUIT_SPEC
from rinkline.brine_domain import FREEZE_TABLE_TENTHS as FREEZE_TABLE_TENTHS
from rinkline.brine_domain import LEAK_SPEC as LEAK_SPEC
from rinkline.brine_domain import LOSS_TOLERANCE_LITRES as LOSS_TOLERANCE_LITRES
from rinkline.brine_domain import READING_SPEC as READING_SPEC
from rinkline.brine_domain import SAFETY_MARGIN_TENTHS as SAFETY_MARGIN_TENTHS
from rinkline.brine_domain import SPECS as SPECS
from rinkline.brine_domain import TOPUP_SPEC as TOPUP_SPEC
from rinkline.brine_domain import _validate_circuit as _validate_circuit
from rinkline.brine_domain import _validate_leak as _validate_leak
from rinkline.brine_domain import _validate_reading as _validate_reading
from rinkline.brine_domain import _validate_topup as _validate_topup
from rinkline.brine_domain import freeze_point_tenths as freeze_point_tenths
from rinkline.brine_domain import is_safe as is_safe
from rinkline.brine_domain import mixed_strength_tenths as mixed_strength_tenths
from rinkline.store import Record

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
