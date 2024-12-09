"""Para ice hockey sleds: fitting, blades, and maintenance.

Rules unique to this slice:
- A sled bucket is fitted to the athlete: bucket width in
  millimetres must clear hip width by 10-40 mm — tighter traps,
  wider slides — and the fitting records both measurements.
- Blades sit 30-40 mm apart under the bucket; spacing outside
  that band is refused at fitting, not discovered on the ice.
- Sticks come in pairs with picks; a pair is issued together and
  returned together, and a broken pick takes the pair out of
  service until repaired.
- Sled frames are inspected monthly for cracks at the welds; a
  cracked frame is retired, never welded back into service.
- Athlete measurements are sensitive: manager-only registers,
  public catalogue.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, ref, spec, stamp, status, text
from rinkline.store_spec import creating

BUCKET_CLEARANCE_MIN_MM = 10
BUCKET_CLEARANCE_MAX_MM = 40
BLADE_SPACING_MIN_MM = 30
BLADE_SPACING_MAX_MM = 40
INSPECTION_DAYS = 30
FRAME_MATERIALS = ("aluminium", "steel", "titanium")


def bucket_fits(hip_width_mm: int, bucket_width_mm: int) -> bool:
    clearance = bucket_width_mm - hip_width_mm
    return BUCKET_CLEARANCE_MIN_MM <= clearance <= BUCKET_CLEARANCE_MAX_MM


def blade_spacing_legal(spacing_mm: int) -> bool:
    return BLADE_SPACING_MIN_MM <= spacing_mm <= BLADE_SPACING_MAX_MM


def _sled(store: Store, sled_id: int) -> Record:
    return store.get("para_sleds", sled_id)


def _validate_sled(_store: Store, values: Record) -> None:
    if not blade_spacing_legal(int(values["blade_spacing_mm"])):
        raise ValidationError(
            f"blade spacing must be {BLADE_SPACING_MIN_MM}-{BLADE_SPACING_MAX_MM} mm"
        )


def _validate_fitting(store: Store, values: Record) -> None:
    sled = _sled(store, int(values["sled_id"]))
    if not bucket_fits(int(values["hip_width_mm"]), int(sled["bucket_width_mm"])):
        clearance = int(sled["bucket_width_mm"]) - int(values["hip_width_mm"])
        raise ValidationError(
            f"bucket clearance is {clearance} mm; fitting needs "
            f"{BUCKET_CLEARANCE_MIN_MM}-{BUCKET_CLEARANCE_MAX_MM} mm"
        )
    values["clearance_mm"] = int(sled["bucket_width_mm"]) - int(values["hip_width_mm"])
    if creating(values) and sled["status"] != "available":
        raise ConflictError(f"sled #{sled['id']} is {sled['status']}, not available")


def _validate_inspection(store: Store, values: Record) -> None:
    sled = _sled(store, int(values["sled_id"]))
    if parse_ts(str(values["inspected_at"])) < parse_ts(str(sled["acquired_at"])):
        raise ValidationError("inspected_at cannot precede acquired_at")
    if values["result"] == "cracked" and not str(values["notes"]).strip():
        raise ValidationError("a cracked frame inspection names the weld")


SLED_SPEC = spec(
    "para_sleds",
    code=text(max_length=20),
    frame_material=text(choices=FRAME_MATERIALS),
    bucket_width_mm=count(minimum=200, maximum=600),
    blade_spacing_mm=count(minimum=1, maximum=200),
    acquired_at=stamp(),
    status=status("available", ("available", "issued", "repair", "retired")),
    transitions={
        "available": ("issued", "repair", "retired"),
        "issued": ("available", "repair"),
        "repair": ("available", "retired"),
    },
    validate=_validate_sled,
)

FITTING_SPEC = spec(
    "sled_fittings",
    sled_id=ref(),
    athlete_name=text(),
    hip_width_mm=count(minimum=150, maximum=600),
    clearance_mm=count(minimum=0, maximum=200, default=0),
    fitted_at=stamp(),
    fitted_by=text(),
    status=status("fitted", ("fitted", "superseded")),
    transitions={"fitted": ("superseded",)},
    validate=_validate_fitting,
)

INSPECTION_SPEC = spec(
    "sled_inspections",
    sled_id=ref(),
    inspected_at=stamp(),
    inspector_name=text(),
    result=text(choices=("pass", "repair_needed", "cracked")),
    notes=text(max_length=300, required=False, default=""),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_inspection,
)

SPECS = {s.table: s for s in (SLED_SPEC, FITTING_SPEC, INSPECTION_SPEC)}


# -- service layer ---------------------------------------------------
def fit_sled(
    store: Store,
    sled_id: int,
    athlete_name: str,
    hip_width_mm: int,
    fitted_at: str,
    fitted_by: str,
) -> Record:
    """Fit and issue a sled; prior fitting is superseded."""
    parse_ts(fitted_at, "fitted_at")
    with store.transaction():
        for row in store.list("sled_fittings", where={"sled_id": sled_id, "status": "fitted"}):
            store.transition("sled_fittings", int(row["id"]), "superseded")
        fitting = store.create(
            "sled_fittings",
            {
                "sled_id": sled_id,
                "athlete_name": athlete_name,
                "hip_width_mm": hip_width_mm,
                "fitted_at": fitted_at,
                "fitted_by": fitted_by,
            },
        )
        store.transition("para_sleds", sled_id, "issued")
    return fitting


def inspect_sled(
    store: Store,
    sled_id: int,
    inspected_at: str,
    inspector_name: str,
    result: str,
    notes: str = "",
) -> Record:
    """Inspect a frame; cracked retires, repair_needed repairs."""
    parse_ts(inspected_at, "inspected_at")
    with store.transaction():
        row = store.create(
            "sled_inspections",
            {
                "sled_id": sled_id,
                "inspected_at": inspected_at,
                "inspector_name": inspector_name,
                "result": result,
                "notes": notes,
            },
        )
        sled = _sled(store, sled_id)
        if result == "cracked" and sled["status"] != "retired":
            if sled["status"] == "issued":
                store.transition("para_sleds", sled_id, "repair")
            store.transition("para_sleds", sled_id, "retired")
        elif result == "repair_needed" and sled["status"] in ("available", "issued"):
            store.transition("para_sleds", sled_id, "repair")
    row["sled_status"] = _sled(store, sled_id)["status"]
    return row


def sled_position(store: Store, sled_id: int, at: datetime) -> Record:
    """Fitting, inspection freshness, and state for one sled."""
    sled = _sled(store, sled_id)
    inspections = [
        row
        for row in store.list("sled_inspections", where={"sled_id": sled_id}, order="inspected_at")
        if row["status"] == "recorded"
    ]
    last = inspections[-1] if inspections else None
    due = None
    if last is not None:
        due = format_ts(parse_ts(str(last["inspected_at"])) + timedelta(days=INSPECTION_DAYS))
    fittings = store.list("sled_fittings", where={"sled_id": sled_id, "status": "fitted"})
    return {
        "sled_id": sled_id,
        "code": sled["code"],
        "status": sled["status"],
        "bucket_width_mm": sled["bucket_width_mm"],
        "blade_spacing_mm": sled["blade_spacing_mm"],
        "fitted_athlete": fittings[-1]["athlete_name"] if fittings else None,
        "last_inspection_result": last["result"] if last else None,
        "inspection_due_at": due,
        "inspection_overdue": last is None or at > parse_ts(str(due)),
    }


def sleds_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Fittings and inspections over a window (manager)."""
    fittings = store.list_between("sled_fittings", "fitted_at", format_ts(start), format_ts(end))
    inspections = store.list_between(
        "sled_inspections",
        "inspected_at",
        format_ts(start),
        format_ts(end),
        where={"status": "recorded"},
    )
    sleds = store.list("para_sleds")
    return {
        "sleds": len(sleds),
        "available": commands.count_where(sleds, "status", "available"),
        "issued": commands.count_where(sleds, "status", "issued"),
        "fittings": len(fittings),
        "inspections": len(inspections),
        "cracked_frames": commands.count_where(inspections, "result", "cracked"),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    frame_materials=FRAME_MATERIALS,
    bucket_clearance_mm=[BUCKET_CLEARANCE_MIN_MM, BUCKET_CLEARANCE_MAX_MM],
    blade_spacing_mm=[BLADE_SPACING_MIN_MM, BLADE_SPACING_MAX_MM],
    inspection_days=INSPECTION_DAYS,
)
list_sleds = commands.lister("para_sleds", order="code", filters=("status", "frame_material"))
add_sled = commands.creator(
    "para_sleds",
    ("code", "frame_material", "bucket_width_mm", "blade_spacing_mm", "acquired_at"),
)
list_fittings = commands.lister(
    "sled_fittings",
    order="fitted_at",
    filters=("athlete_name", "status"),
    int_filters=("sled_id",),
)
list_inspections = commands.lister(
    "sled_inspections",
    order="inspected_at",
    filters=("result",),
    int_filters=("sled_id",),
)
return_sled = commands.dated_transitioner("para_sleds", "available")


@commands.options("sled_id", "athlete_name", "hip_width_mm", "fitted_at")
def fit(ctx: commands.Context, args: commands.Args) -> Record:
    """Fit and issue a sled to an athlete (manager)."""
    return fit_sled(
        ctx.store,
        commands.require_int(args, "sled_id"),
        commands.require(args, "athlete_name"),
        commands.require_int(args, "hip_width_mm"),
        commands.require(args, "fitted_at"),
        ctx.actor.name,
    )


@commands.options("sled_id", "inspected_at", "result", "notes")
def inspect(ctx: commands.Context, args: commands.Args) -> Record:
    """Inspect a sled frame (manager)."""
    return inspect_sled(
        ctx.store,
        commands.require_int(args, "sled_id"),
        commands.require(args, "inspected_at"),
        ctx.actor.name,
        commands.require(args, "result"),
        args.get("notes", ""),
    )


@commands.options("sled_id", "at")
def position(ctx: commands.Context, args: commands.Args) -> Record:
    """Position of one sled at a date (manager)."""
    return sled_position(
        ctx.store,
        commands.require_int(args, "sled_id"),
        commands.require_date(args, "at"),
    )


@commands.options("hip_width_mm", "bucket_width_mm")
def quote(_ctx: commands.Context, args: commands.Args) -> Record:
    hip = commands.require_int(args, "hip_width_mm")
    bucket = commands.require_int(args, "bucket_width_mm")
    return {
        "hip_width_mm": hip,
        "bucket_width_mm": bucket,
        "clearance_mm": bucket - hip,
        "fits": bucket_fits(hip, bucket),
    }


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Sled summary over a window (manager)."""
    start, end = commands.date_window(args)
    return sleds_summary(ctx.store, start, end)


COMMANDS = commands.registry(
    "sleds",
    ("catalogue", "Clearance and blade spacing bands.", catalogue),
    ("quote", "Whether a bucket fits a hip width.", quote),
    ("list", "Sled register (manager).", list_sleds),
    ("add", "Register a sled (manager).", add_sled),
    ("fit", "Fit and issue a sled (manager).", fit),
    ("fittings", "Fitting register (manager).", list_fittings),
    ("return", "Return an issued sled (manager).", return_sled),
    ("inspect", "Inspect a sled frame (manager).", inspect),
    ("inspections", "Inspection register (manager).", list_inspections),
    ("position", "Sled position at a date (manager).", position),
    ("summary", "Sled summary over a window (manager).", summary),
)
