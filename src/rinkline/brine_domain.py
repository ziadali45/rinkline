"""Brine domain: freeze table, mixing strength, and specs.

Freeze points by strength, the safety margin, loss tolerance,
circuit/reading/topup/leak validators, and specs, split from
the CLI handlers that record readings and close leaks.
"""

from __future__ import annotations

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
    # Table points sit every five percent; interpolate linearly
    # between the bracketing points in exact tenths.
    low_pct = strength_tenths_pct // 50 * 5
    offset = strength_tenths_pct - low_pct * 10
    if low_pct not in FREEZE_TABLE_TENTHS or (offset and low_pct + 5 not in FREEZE_TABLE_TENTHS):
        raise ValidationError(
            f"glycol strength {strength_tenths_pct / 10:.1f}% is outside the freeze table"
        )
    low = FREEZE_TABLE_TENTHS[low_pct]
    if not offset:
        return low
    high = FREEZE_TABLE_TENTHS[low_pct + 5]
    return low + (high - low) * offset // 50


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
