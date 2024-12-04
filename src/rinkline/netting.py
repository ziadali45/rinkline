"""Spectator netting: sections, inspections, and repairs.

Rules unique to this slice:
- Netting protects spectators from pucks: mesh aperture at most
  40 mm, and a section whose measured aperture exceeds that is
  failed on the spot, whatever the inspector typed as the result.
- Each section is inspected monthly; an inspection records broken
  strands counted exactly. More than five broken strands, or any
  broken strand at a fixing point, takes the section out of
  service until repaired.
- A repair replaces a measured area in square metres (tenths);
  replacing more area than the section holds is refused, and the
  section returns to service only with a passing re-inspection
  after the repair date.
- Netting age matters: sections older than ten years are named
  for replacement in the summary, because UV does not care about
  inspection results.
- Inspection registers name staff: manager reads, operator
  records.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating

MAX_APERTURE_MM = 40
MAX_BROKEN_STRANDS = 5
INSPECTION_DAYS = 30
REPLACEMENT_AGE_DAYS = 10 * 365
ZONES = ("behind_goals", "sides", "above_glass", "warmup_area")


def section_area_tenths_m2(length_mm: int, height_mm: int) -> int:
    """Section area in tenths of a square metre, exact."""
    if length_mm < 1 or height_mm < 1:
        raise ValidationError("section dimensions must be positive")
    return length_mm * height_mm // 100_000


def inspection_passes(aperture_mm: int, broken_strands: int, fixing_broken: bool) -> bool:
    return (
        aperture_mm <= MAX_APERTURE_MM
        and broken_strands <= MAX_BROKEN_STRANDS
        and not fixing_broken
    )


def _section(store: Store, section_id: int) -> Record:
    return store.get("netting_sections", section_id)


def _validate_section(_store: Store, values: Record) -> None:
    if int(values["aperture_mm"]) > MAX_APERTURE_MM:
        raise ValidationError(
            f"mesh aperture must be at most {MAX_APERTURE_MM} mm for puck protection"
        )
    values["area_tenths_m2"] = section_area_tenths_m2(
        int(values["length_mm"]), int(values["height_mm"])
    )


def _validate_inspection(store: Store, values: Record) -> None:
    section = _section(store, int(values["section_id"]))
    passed = inspection_passes(
        int(values["aperture_mm"]),
        int(values["broken_strands"]),
        bool(values["fixing_broken"]),
    )
    values["result"] = "pass" if passed else "fail"
    if creating(values) and parse_ts(str(values["inspected_at"])) < parse_ts(
        str(section["installed_at"])
    ):
        raise ValidationError("inspected_at cannot precede installed_at")


def _validate_repair(store: Store, values: Record) -> None:
    if not creating(values):
        return
    section = _section(store, int(values["section_id"]))
    if int(values["area_tenths_m2"]) > int(section["area_tenths_m2"]):
        raise ValidationError("repair area exceeds the section area")
    if parse_ts(str(values["repaired_at"])) < parse_ts(str(section["installed_at"])):
        raise ValidationError("repaired_at cannot precede installed_at")


SECTION_SPEC = spec(
    "netting_sections",
    code=text(max_length=20),
    zone=text(choices=ZONES),
    length_mm=count(minimum=100, maximum=100_000),
    height_mm=count(minimum=100, maximum=20_000),
    area_tenths_m2=count(minimum=0, maximum=100_000, default=0),
    aperture_mm=count(minimum=1, maximum=200),
    installed_at=stamp(),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    transitions={
        "in_service": ("out_of_service", "retired"),
        "out_of_service": ("in_service", "retired"),
    },
    validate=_validate_section,
)

INSPECTION_SPEC = spec(
    "netting_inspections",
    section_id=ref(),
    inspected_at=stamp(),
    inspector_name=text(),
    aperture_mm=count(minimum=1, maximum=200),
    broken_strands=count(minimum=0, maximum=1_000),
    fixing_broken=count(minimum=0, maximum=1, default=0),
    result=text(choices=("pass", "fail"), required=False, default="pass"),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_inspection,
)

REPAIR_SPEC = spec(
    "netting_repairs",
    section_id=ref(),
    repaired_at=stamp(),
    area_tenths_m2=count(minimum=1, maximum=100_000),
    cost_cents=money(default=0),
    repaired_by=text(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_repair,
)

SPECS = {s.table: s for s in (SECTION_SPEC, INSPECTION_SPEC, REPAIR_SPEC)}


# -- service layer ---------------------------------------------------
def inspect_section(
    store: Store,
    section_id: int,
    inspected_at: str,
    inspector_name: str,
    aperture_mm: int,
    broken_strands: int,
    fixing_broken: bool,
) -> Record:
    """Inspect; a failure takes the section out of service at once."""
    parse_ts(inspected_at, "inspected_at")
    with store.transaction():
        row = store.create(
            "netting_inspections",
            {
                "section_id": section_id,
                "inspected_at": inspected_at,
                "inspector_name": inspector_name,
                "aperture_mm": aperture_mm,
                "broken_strands": broken_strands,
                "fixing_broken": 1 if fixing_broken else 0,
            },
        )
        section = _section(store, section_id)
        if row["result"] == "fail" and section["status"] == "in_service":
            store.transition("netting_sections", section_id, "out_of_service")
        elif row["result"] == "pass" and section["status"] == "out_of_service":
            repairs = [
                r
                for r in store.list("netting_repairs", where={"section_id": section_id})
                if r["status"] == "recorded"
                and parse_ts(str(r["repaired_at"])) <= parse_ts(inspected_at)
            ]
            if repairs:
                store.transition("netting_sections", section_id, "in_service")
    row["section_status"] = _section(store, section_id)["status"]
    return row


def section_position(store: Store, section_id: int, at: datetime) -> Record:
    """Age, last inspection, and due state for one section."""
    section = _section(store, section_id)
    inspections = [
        row
        for row in store.list(
            "netting_inspections", where={"section_id": section_id}, order="inspected_at"
        )
        if row["status"] == "recorded"
    ]
    last = inspections[-1] if inspections else None
    due = None
    if last is not None:
        due = format_ts(parse_ts(str(last["inspected_at"])) + timedelta(days=INSPECTION_DAYS))
    age_days = (at - parse_ts(str(section["installed_at"]))).days
    return {
        "section_id": section_id,
        "code": section["code"],
        "zone": section["zone"],
        "status": section["status"],
        "area_tenths_m2": section["area_tenths_m2"],
        "age_days": age_days,
        "replacement_due": age_days > REPLACEMENT_AGE_DAYS,
        "last_result": last["result"] if last else None,
        "next_inspection_due_at": due,
        "inspection_overdue": last is None or at > parse_ts(str(due)),
    }


def netting_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Inspections, failures, and repairs over a window (manager)."""
    inspections = store.list_between(
        "netting_inspections",
        "inspected_at",
        format_ts(start),
        format_ts(end),
        where={"status": "recorded"},
    )
    repairs = store.list_between(
        "netting_repairs",
        "repaired_at",
        format_ts(start),
        format_ts(end),
        where={"status": "recorded"},
    )
    sections = store.list("netting_sections")
    return {
        "sections": len(sections),
        "out_of_service": commands.count_where(sections, "status", "out_of_service"),
        "inspections": len(inspections),
        "failures": commands.count_where(inspections, "result", "fail"),
        "broken_strands_found": commands.total_cents(inspections, "broken_strands"),
        "repairs": len(repairs),
        "repair_cost_cents": commands.total_cents(repairs, "cost_cents"),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    zones=ZONES,
    max_aperture_mm=MAX_APERTURE_MM,
    max_broken_strands=MAX_BROKEN_STRANDS,
    inspection_days=INSPECTION_DAYS,
    replacement_age_days=REPLACEMENT_AGE_DAYS,
)
list_sections = commands.lister("netting_sections", order="code", filters=("zone", "status"))
add_section = commands.creator(
    "netting_sections",
    ("code", "zone", "length_mm", "height_mm", "aperture_mm", "installed_at"),
)
list_inspections = commands.lister(
    "netting_inspections",
    order="inspected_at",
    filters=("result",),
    int_filters=("section_id",),
)
repair = commands.creator(
    "netting_repairs",
    ("section_id", "repaired_at", "area_tenths_m2", "cost_cents", "repaired_by"),
)
list_repairs = commands.lister("netting_repairs", order="repaired_at", int_filters=("section_id",))


@commands.options(
    "section_id",
    "inspected_at",
    "inspector_name",
    "aperture_mm",
    "broken_strands",
    "fixing_broken",
)
def inspect(ctx: commands.Context, args: commands.Args) -> Record:
    """Inspect a netting section; failure removes it from service."""
    return inspect_section(
        ctx.store,
        commands.require_int(args, "section_id"),
        commands.require(args, "inspected_at"),
        commands.require(args, "inspector_name"),
        commands.require_int(args, "aperture_mm"),
        commands.require_int(args, "broken_strands"),
        commands.flag_value(args, "fixing_broken"),
    )


@commands.options("section_id", "at")
def position(ctx: commands.Context, args: commands.Args) -> Record:
    """Position of one netting section at a date."""
    return section_position(
        ctx.store,
        commands.require_int(args, "section_id"),
        commands.require_date(args, "at"),
    )


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Netting summary over a window (manager)."""
    start, end = commands.date_window(args)
    return netting_summary(ctx.store, start, end)


COMMANDS = commands.registry(
    "netting",
    ("catalogue", "Zones, aperture limit, inspection interval.", catalogue),
    ("sections", "Netting sections.", list_sections),
    ("section-add", "Register a netting section (manager).", add_section),
    ("inspect", "Inspect a section.", inspect),
    ("inspections", "Inspection register (manager).", list_inspections),
    ("position", "Section position at a date.", position),
    ("repair", "Record a netting repair.", repair),
    ("repairs", "Repair register (manager).", list_repairs),
    ("summary", "Netting summary over a window (manager).", summary),
)
