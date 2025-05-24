"""Service layer for sheets: specs, pure rules, and domain logic.

Split from ``sheets`` so the declarative and transactional
half reads separately from the CLI wiring; ``sheets``
re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.dates import minutes_between, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Field, Record, Store, count, flag, ref, spec, stamp, status, text
from rinkline.store_spec import creating

MIN_THICKNESS_MM = 20.0
MAX_THICKNESS_MM = 60.0
THIN_ICE_MM = 25.0
MAX_SHAVE_MM = 3.0
FLOOD_LITRES_PER_M2 = 0.35
MIN_GRID_POINTS = 9
THIN_TENTHS_MM = 250
UNEVEN_SPREAD_TENTHS_MM = 100
EDGE_KINDS = ("boards", "goal_crease", "centre", "all")


def _thickness(name: str) -> Field:
    return Field(name, "float", minimum=MIN_THICKNESS_MM, maximum=MAX_THICKNESS_MM)


def survey_verdict(min_tenths_mm: int, max_tenths_mm: int) -> str:
    """Derived survey verdict: thin beats uneven beats sound."""
    if min_tenths_mm < THIN_TENTHS_MM:
        return "thin"
    if max_tenths_mm - min_tenths_mm > UNEVEN_SPREAD_TENTHS_MM:
        return "uneven"
    return "sound"


def open_sheet_window(
    store: Store, values: Record, what: str
) -> tuple[Record, datetime, datetime, float]:
    """The open sheet and window length for a sheet booking record.

    One place refuses a closed sheet and a backwards window, so
    camps, drop-ins, groups, parties, and sessions cannot drift
    apart on what booking closed ice means. Returns the sheet row
    and the exact window length in minutes.
    """
    sheet = store.get("ice_sheets", int(values["sheet_id"]))
    if sheet["status"] == "closed":
        raise ConflictError(f"sheet {sheet['name']!r} is closed")
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, what)
    return sheet, starts, ends, minutes_between(starts, ends)


def sheet_area_m2(sheet: Record) -> float:
    return float(sheet["length_m"]) * float(sheet["width_m"])


def recommended_flood_litres(sheet: Record) -> float:
    """Water for a proper flood pass over the whole surface."""
    return round(sheet_area_m2(sheet) * FLOOD_LITRES_PER_M2, 1)


def ice_quality(thickness_mm: float) -> str:
    if thickness_mm < THIN_ICE_MM:
        return "thin"
    return "heavy" if thickness_mm > 50.0 else "good"


def _validate_resurfacing(store: Store, values: Record) -> None:
    sheet = store.get("ice_sheets", int(values["sheet_id"]))
    if sheet["status"] == "closed":
        raise ConflictError(f"sheet {sheet['name']!r} is closed; reopen it before resurfacing")
    before, after = float(values["thickness_before_mm"]), float(values["thickness_after_mm"])
    if after < before - MAX_SHAVE_MM:
        raise ValidationError(
            f"one pass may shave at most {MAX_SHAVE_MM:g} mm ({before:g} -> {after:g})"
        )
    if before < THIN_ICE_MM:
        needed = recommended_flood_litres(sheet)
        if float(values["water_litres"]) < needed:
            raise ValidationError(
                f"thin ice ({before:g} mm) needs a flood of at least {needed:g} litres"
            )


def _validate_survey(store: Store, values: Record) -> None:
    store.get("ice_sheets", int(values["sheet_id"]))  # must exist
    low = int(values["min_thickness_tenths_mm"])
    high = int(values["max_thickness_tenths_mm"])
    mean = int(values["mean_thickness_tenths_mm"])
    if not low <= mean <= high:
        raise ValidationError(
            f"survey must satisfy min <= mean <= max in tenths of a mm: {low}, {mean}, {high}"
        )
    if int(values["grid_points"]) < MIN_GRID_POINTS:
        raise ValidationError(f"a survey needs at least {MIN_GRID_POINTS} grid points")


def _validate_edge_work(store: Store, values: Record) -> None:
    sheet = store.get("ice_sheets", int(values["sheet_id"]))
    if creating(values) and sheet["status"] == "closed":
        raise ConflictError(f"sheet {sheet['name']!r} is closed; no edge work until reopened")
    if int(values["minutes"]) < 5:
        raise ValidationError("edge work minutes must be at least 5")


SHEET_SPEC = spec(
    "ice_sheets",
    name=text(),
    length_m=Field("length_m", "float", minimum=10, maximum=120),
    width_m=Field("width_m", "float", minimum=8, maximum=60),
    current_thickness_mm=_thickness("current_thickness_mm"),
    status=status("active", ("active", "resurfacing", "closed")),
    last_resurfaced_at=stamp(required=False),
    unique=("name",),
    transitions={
        "active": ("resurfacing", "closed"),
        "resurfacing": ("active", "closed"),
        "closed": ("active",),
    },
)

LOG_SPEC = spec(
    "resurfacing_logs",
    sheet_id=ref(),
    operator=text(),
    thickness_before_mm=_thickness("thickness_before_mm"),
    thickness_after_mm=_thickness("thickness_after_mm"),
    water_litres=Field("water_litres", "float", minimum=0, maximum=5000),
    blade_changed=flag(),
    notes=text(max_length=500, required=False, default=""),
    before_create=_validate_resurfacing,
)

SURVEY_SPEC = spec(
    "thickness_surveys",
    sheet_id=ref(),
    surveyed_at=stamp(),
    surveyor_name=text(),
    grid_points=count(minimum=1, maximum=10_000),
    min_thickness_tenths_mm=count(minimum=100, maximum=800),
    max_thickness_tenths_mm=count(minimum=100, maximum=800),
    mean_thickness_tenths_mm=count(minimum=100, maximum=800),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_survey,
)

EDGE_WORK_SPEC = spec(
    "edge_work_logs",
    sheet_id=ref(),
    worked_at=stamp(),
    operator_name=text(),
    edge=text(choices=EDGE_KINDS),
    minutes=count(minimum=1, maximum=10_000),
    water_litres_tenths=count(maximum=100_000, default=0),
    status=status("recorded", ("recorded",)),
    validate=_validate_edge_work,
)

SPECS = {s.table: s for s in (SHEET_SPEC, LOG_SPEC, SURVEY_SPEC, EDGE_WORK_SPEC)}


# -- service layer ---------------------------------------------------
def record_survey(
    store: Store,
    sheet_id: int,
    surveyed_at: str,
    surveyor_name: str,
    grid_points: int,
    min_tenths_mm: int,
    max_tenths_mm: int,
    mean_tenths_mm: int,
) -> Record:
    """Record a grid survey; verdict and spread derived."""
    parse_ts(surveyed_at, "surveyed_at")
    entry = store.create(
        "thickness_surveys",
        {
            "sheet_id": sheet_id,
            "surveyed_at": surveyed_at,
            "surveyor_name": surveyor_name,
            "grid_points": grid_points,
            "min_thickness_tenths_mm": min_tenths_mm,
            "max_thickness_tenths_mm": max_tenths_mm,
            "mean_thickness_tenths_mm": mean_tenths_mm,
        },
    )
    entry["spread_tenths_mm"] = max_tenths_mm - min_tenths_mm
    entry["verdict"] = survey_verdict(min_tenths_mm, max_tenths_mm)
    return entry


def log_edge_work(
    store: Store,
    sheet_id: int,
    worked_at: str,
    operator_name: str,
    edge: str,
    minutes: int,
    water_litres_tenths: int = 0,
) -> Record:
    """Log hand edge work with exact minutes and water tenths."""
    parse_ts(worked_at, "worked_at")
    return store.create(
        "edge_work_logs",
        {
            "sheet_id": sheet_id,
            "worked_at": worked_at,
            "operator_name": operator_name,
            "edge": edge,
            "minutes": minutes,
            "water_litres_tenths": water_litres_tenths,
        },
    )


def thickness_summary(store: Store) -> Record:
    """Latest survey verdict per sheet; unmeasured sheets named."""
    # Latest survey per sheet is ranked in SQL (window function),
    # not by loading every survey ever taken into Python.
    latest = store.latest_by(
        "thickness_surveys", "sheet_id", "surveyed_at", where={"status": "recorded"}
    )
    rows: list[Record] = []
    for sheet in store.list("ice_sheets", order="name"):
        survey = latest.get(sheet["id"])
        rows.append(
            {
                "sheet_id": sheet["id"],
                "sheet_name": sheet["name"],
                "current_thickness_mm": sheet["current_thickness_mm"],
                "surveyed_at": survey["surveyed_at"] if survey else None,
                "verdict": (
                    survey_verdict(
                        int(survey["min_thickness_tenths_mm"]),
                        int(survey["max_thickness_tenths_mm"]),
                    )
                    if survey
                    else "unmeasured"
                ),
                "min_thickness_tenths_mm": survey["min_thickness_tenths_mm"] if survey else None,
            }
        )
    return {
        "sheets": rows,
        "thin": sum(1 for row in rows if row["verdict"] == "thin"),
        "uneven": sum(1 for row in rows if row["verdict"] == "uneven"),
        "unmeasured": sum(1 for row in rows if row["verdict"] == "unmeasured"),
        "edge_work_minutes": store.sum_field("edge_work_logs", "minutes"),
    }
