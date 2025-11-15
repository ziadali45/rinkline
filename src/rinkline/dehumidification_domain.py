"""Domain layer for dehumidification: constants, rules, validators, specs.

Split from the service/CLI module, which re-exports these names.
"""

from __future__ import annotations

import math

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, ref, stamp, status, text

BANDS = (("dry", 45), ("target", 55), ("humid", 65), ("fog_risk", 100))
TARGET_RH_PCT = 55
FOG_RISK_RH_PCT = 66


def dew_point_tenths_c(temp_tenths_c: int, rh_pct: int) -> int:
    """Magnus dew point in tenths of a degree, rounded half away."""
    if not 1 <= rh_pct <= 100:
        raise ValidationError(f"rh_pct must be 1-100: {rh_pct}")
    temp_c = temp_tenths_c / 10.0
    alpha = math.log(rh_pct / 100.0) + (17.625 * temp_c) / (243.04 + temp_c)
    dew_c = 243.04 * alpha / (17.625 - alpha)
    scaled = dew_c * 10.0
    return math.floor(scaled + 0.5) if scaled >= 0 else math.ceil(scaled - 0.5)


def humidity_band(rh_pct: int) -> str:
    """Policy band for a relative humidity percent."""
    if not 0 <= rh_pct <= 100:
        raise ValidationError(f"rh_pct must be 0-100: {rh_pct}")
    for name, ceiling in BANDS:
        if rh_pct <= ceiling:
            return name
    return "fog_risk"


def efficiency_litres_per_kwh(water_litres: int, energy_kwh_tenths: int) -> int:
    """Exact milli-litres per kilowatt-hour, floored."""
    if energy_kwh_tenths <= 0:
        return 0
    return water_litres * 10_000 // energy_kwh_tenths


def _validate_unit(_store: Store, values: Record) -> None:
    if int(values["capacity_litres_per_day"]) < 1:
        raise ValidationError("capacity_litres_per_day must be at least 1")


def _validate_reading(store: Store, values: Record) -> None:
    unit = store.get("dehumidifiers", int(values["unit_id"]))
    if unit["status"] != "running" and "id" not in values:
        raise ConflictError(f"dehumidifier {unit['code']} is {unit['status']}")
    expected_dew = dew_point_tenths_c(int(values["temp_tenths_c"]), int(values["rh_pct"]))
    if abs(int(values["dew_point_tenths_c"]) - expected_dew) > 1:
        raise ValidationError(f"dew_point_tenths_c must be {expected_dew} for this reading")
    if values["band"] != humidity_band(int(values["rh_pct"])):
        raise ValidationError("band does not match the humidity policy")


def _validate_cycle(store: Store, values: Record) -> None:
    unit = store.get("dehumidifiers", int(values["unit_id"]))
    if values["status"] == "running" and unit["status"] != "running" and "id" not in values:
        raise ConflictError(f"dehumidifier {unit['code']} is {unit['status']}")
    if values.get("ended_at") and parse_ts(str(values["ended_at"])) <= parse_ts(
        str(values["started_at"])
    ):
        raise ValidationError("cycle ended_at must be after started_at")
    if values["status"] == "completed" and not values.get("ended_at"):
        raise ValidationError("completed cycles need ended_at")


UNIT_SPEC = Spec(
    table="dehumidifiers",
    fields=(
        text("code", max_length=20),
        ref("sheet_id"),
        count("capacity_litres_per_day", minimum=1, maximum=100_000),
        text("desiccant", choices=("silica_gel", "lithium_chloride", "refrigerant")),
        status("running", ("running", "maintenance", "fault", "retired")),
    ),
    unique=("code",),
    transitions={
        "running": ("maintenance", "fault", "retired"),
        "maintenance": ("running", "retired"),
        "fault": ("running", "maintenance", "retired"),
    },
    validate=_validate_unit,
)

READING_SPEC = Spec(
    table="humidity_readings",
    fields=(
        ref("unit_id"),
        stamp("recorded_at"),
        count("temp_tenths_c", minimum=-400, maximum=600),
        count("rh_pct", minimum=1, maximum=100),
        count("dew_point_tenths_c", minimum=-600, maximum=600),
        text("band", choices=tuple(name for name, _ceiling in BANDS)),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
    validate=_validate_reading,
)

CYCLE_SPEC = Spec(
    table="regeneration_cycles",
    fields=(
        ref("unit_id"),
        stamp("started_at"),
        stamp("ended_at", required=False),
        count("water_removed_litres", maximum=100_000, default=0),
        count("energy_kwh_tenths", maximum=1_000_000, default=0),
        status("running", ("running", "completed", "aborted")),
    ),
    transitions={"running": ("completed", "aborted")},
    validate=_validate_cycle,
)

SPECS = {spec.table: spec for spec in (UNIT_SPEC, READING_SPEC, CYCLE_SPEC)}
