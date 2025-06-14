"""Service layer for ice quality: specs, bands, and surface logic.

Split from ``ice_quality`` so the declarative and transactional
half reads separately from the CLI wiring; ``ice_quality``
re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Field, Record, Store, count, ref, spec, stamp, status, text

LIVE_STATUSES = ("planned", "in_progress")
EARLY_COMPLETION_MINUTES = 60

PASS_SMOOTHNESS = 75
FAIL_SMOOTHNESS = 50
PASS_MAX_CRACKS = 2
FAIL_CRACKS = 10
PASS_TEMP_MIN_TENTHS_C = -70
PASS_TEMP_MAX_TENTHS_C = -20
FAIL_TEMP_TENTHS_C = -10
REWORK_DELAY_HOURS = 2
REWORK_WINDOW_MINUTES = 45
SOFT_HARDNESS_SHORE_D = 55
BRITTLE_HARDNESS_SHORE_D = 75
TEMP_ZONES = ("centre", "goal_crease", "boards", "faceoff")
WARM_POINT_TENTHS_C = -10


def window_end(plan: Record) -> str:
    starts = parse_ts(str(plan["planned_at"]))
    return format_ts(starts + timedelta(minutes=int(plan["window_minutes"])))


def result_for(smoothness_score: int, crack_count: int, surface_temp_tenths_c: int) -> str:
    """Derived quality result from the three exact measurements."""
    if not 0 <= smoothness_score <= 100:
        raise ValidationError(f"smoothness_score must be 0-100: {smoothness_score}")
    if crack_count < 0:
        raise ValidationError("crack_count must not be negative")
    if (
        smoothness_score < FAIL_SMOOTHNESS
        or crack_count > FAIL_CRACKS
        or surface_temp_tenths_c > FAIL_TEMP_TENTHS_C
    ):
        return "fail"
    if (
        smoothness_score >= PASS_SMOOTHNESS
        and crack_count <= PASS_MAX_CRACKS
        and PASS_TEMP_MIN_TENTHS_C <= surface_temp_tenths_c <= PASS_TEMP_MAX_TENTHS_C
    ):
        return "pass"
    return "advisory"


def hardness_band(hardness_shore_d: int) -> str:
    """Derived hardness band: soft, sound, or brittle."""
    if not 0 <= hardness_shore_d <= 100:
        raise ValidationError(f"hardness_shore_d must be 0-100: {hardness_shore_d}")
    if hardness_shore_d < SOFT_HARDNESS_SHORE_D:
        return "soft"
    return "brittle" if hardness_shore_d > BRITTLE_HARDNESS_SHORE_D else "sound"


def _validate_check(store: Store, values: Record) -> None:
    sheet = store.get("ice_sheets", int(values["sheet_id"]))
    if values.get("plan_id") is not None:
        plan = store.get("resurfacing_schedules", int(values["plan_id"]))
        if int(plan["sheet_id"]) != int(sheet["id"]):
            raise ValidationError(
                f"plan #{plan['id']} is for sheet #{plan['sheet_id']}, not #{sheet['id']}"
            )
    values["result"] = result_for(
        int(values["smoothness_score"]),
        int(values["crack_count"]),
        int(values["surface_temp_tenths_c"]),
    )


def _validate_hardness(store: Store, values: Record) -> None:
    store.get("ice_sheets", int(values["sheet_id"]))  # must exist
    hardness_band(int(values["hardness_shore_d"]))


def _validate_temp_point(store: Store, values: Record) -> None:
    store.get("ice_sheets", int(values["sheet_id"]))  # must exist
    if int(values["depth_mm"]) > 60:
        raise ValidationError("depth_mm cannot pass the 60 mm ice slab")


CHECK_SPEC = spec(
    "ice_quality_checks",
    sheet_id=ref(),
    plan_id=count(minimum=1, required=False),
    checked_at=stamp(),
    checker_name=text(),
    smoothness_score=count(maximum=100),
    crack_count=count(maximum=1_000, default=0),
    surface_temp_tenths_c=Field("surface_temp_tenths_c", "int", minimum=-100, maximum=50),
    result=text(choices=("pass", "advisory", "fail"), default="pass"),
    notes=text(max_length=300, required=False, default=""),
    status=status("recorded", ("recorded",)),
    before_create=_validate_check,
)

HARDNESS_SPEC = spec(
    "surface_hardness_readings",
    sheet_id=ref(),
    measured_at=stamp(),
    measured_by=text(),
    hardness_shore_d=count(maximum=100),
    location=text(max_length=60),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_hardness,
)

TEMP_POINT_SPEC = spec(
    "ice_temperature_points",
    sheet_id=ref(),
    measured_at=stamp(),
    zone=text(choices=TEMP_ZONES),
    temp_tenths_c=Field("temp_tenths_c", "int", minimum=-100, maximum=50),
    depth_mm=count(maximum=60),
    status=status("recorded", ("recorded",)),
    validate=_validate_temp_point,
)

SPECS = {s.table: s for s in (CHECK_SPEC, HARDNESS_SPEC, TEMP_POINT_SPEC)}


# -- service layer ---------------------------------------------------
def record_hardness(
    store: Store,
    sheet_id: int,
    measured_at: str,
    measured_by: str,
    hardness_shore_d: int,
    location: str,
) -> Record:
    """Record a hardness reading; band derived, measurer stamped."""
    parse_ts(measured_at, "measured_at")
    entry = store.create(
        "surface_hardness_readings",
        {
            "sheet_id": sheet_id,
            "measured_at": measured_at,
            "measured_by": measured_by,
            "hardness_shore_d": hardness_shore_d,
            "location": location,
        },
    )
    entry["band"] = hardness_band(hardness_shore_d)
    return entry


def record_temp_point(
    store: Store,
    sheet_id: int,
    measured_at: str,
    zone: str,
    temp_tenths_c: int,
    depth_mm: int,
) -> Record:
    """Record a zone temperature point at an exact depth."""
    parse_ts(measured_at, "measured_at")
    entry = store.create(
        "ice_temperature_points",
        {
            "sheet_id": sheet_id,
            "measured_at": measured_at,
            "zone": zone,
            "temp_tenths_c": temp_tenths_c,
            "depth_mm": depth_mm,
        },
    )
    entry["warm"] = temp_tenths_c > WARM_POINT_TENTHS_C
    return entry


def surface_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Hardness bands and warm zones over a window (manager)."""
    hardness = store.between(
        "surface_hardness_readings",
        "measured_at",
        start,
        end,
        where={"status": "recorded"},
    )
    points = store.between("ice_temperature_points", "measured_at", start, end)
    warm = [row for row in points if int(row["temp_tenths_c"]) > WARM_POINT_TENTHS_C]
    return {
        "hardness_readings": len(hardness),
        "hardness_by_band": {
            band: sum(1 for row in hardness if hardness_band(int(row["hardness_shore_d"])) == band)
            for band in ("soft", "sound", "brittle")
        },
        "average_hardness_shore_d": (
            round(sum(int(row["hardness_shore_d"]) for row in hardness) / len(hardness), 2)
            if hardness
            else None
        ),
        "temp_points": len(points),
        "warm_points": len(warm),
        "warm_by_zone": commands.counts_by(warm, "zone", TEMP_ZONES),
        "warmest_tenths_c": max((int(row["temp_tenths_c"]) for row in points), default=None),
        "coldest_tenths_c": min((int(row["temp_tenths_c"]) for row in points), default=None),
    }
