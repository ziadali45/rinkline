"""Dasher boards and acrylic: panels, gates, and impact damage.

Rules unique to this slice:
- Each panel is a physical thing with a position around the rink,
  a material, and a height in whole millimetres. Corner panels
  and gate panels carry different rules from straight runs: a
  gate panel must declare its latch kind, a straight panel must
  not pretend to have one.
- Inspections score three separate things (board face, acrylic
  clarity, fixings) from 0 to 5. The panel grade is the worst of
  the three, never the average, because a perfect board behind
  crazed acrylic still blinds the linesperson.
- A grade of 1 or worse takes the panel out of service in the
  same transaction; returning it needs a fresh inspection grading
  3 or better, recorded after the repair date.
- Impact events are logged against the panel they hit with an
  estimated speed band; three impacts inside thirty days force an
  inspection due flag regardless of the routine interval.
- Panel register and grades are viewer-safe. Inspections and
  impacts need an operator; replacement planning needs a manager.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, ref, stamp, status, text

POSITIONS = ("straight", "corner", "gate", "bench", "penalty_box")
MATERIALS = ("hdpe", "fibreglass", "timber_core")
LATCHES = ("spring", "magnetic", "manual_bolt")
SPEED_BANDS = ("slow", "medium", "fast")
INSPECTION_INTERVAL_DAYS = 90
IMPACT_BURST_COUNT = 3
IMPACT_BURST_DAYS = 30


def panel_grade(face: int, acrylic: int, fixings: int) -> int:
    """Worst-of-three grade; averages hide the dangerous score."""
    for score in (face, acrylic, fixings):
        if not 0 <= score <= 5:
            raise ValidationError(f"inspection scores run 0-5: {score}")
    return min(face, acrylic, fixings)


def _validate_panel(_store: Store, values: Record) -> None:
    position = str(values["position"])
    latch = values.get("latch_kind")
    if position == "gate" and not latch:
        raise ValidationError("a gate panel must declare its latch_kind")
    if position != "gate" and latch:
        raise ValidationError("only gate panels have a latch_kind")
    height = int(values["height_mm"])
    if not 900 <= height <= 1_300:
        raise ValidationError(f"board height must be 900-1300 mm: {height}")


def _validate_inspection(store: Store, values: Record) -> None:
    panel = store.get("board_panels", int(values["panel_id"]))
    if values["status"] == "recorded" and panel["status"] == "retired":
        raise ConflictError(f"panel {panel['code']} is retired")
    panel_grade(
        int(values["face_score"]), int(values["acrylic_score"]), int(values["fixings_score"])
    )


def _grade_inspection(store: Store, values: Record) -> None:
    _validate_inspection(store, values)
    values["grade"] = panel_grade(
        int(values["face_score"]), int(values["acrylic_score"]), int(values["fixings_score"])
    )


PANEL_SPEC = Spec(
    table="board_panels",
    fields=(
        text("code", max_length=24),
        text("position", choices=POSITIONS),
        text("material", choices=MATERIALS),
        count("height_mm", minimum=1, maximum=3_000),
        text("latch_kind", choices=LATCHES, required=False),
        stamp("installed_at"),
        status("in_service", ("in_service", "out_of_service", "retired")),
    ),
    unique=("code",),
    transitions={
        "in_service": ("out_of_service", "retired"),
        "out_of_service": ("in_service", "retired"),
    },
    validate=_validate_panel,
)

INSPECTION_SPEC = Spec(
    table="panel_inspections",
    fields=(
        ref("panel_id"),
        stamp("inspected_at"),
        count("face_score", maximum=5),
        count("acrylic_score", maximum=5),
        count("fixings_score", maximum=5),
        count("grade", maximum=5, default=0),
        text("inspector_name", max_length=60),
        text("note", max_length=200, required=False),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
    before_create=_grade_inspection,
    before_update=_validate_inspection,
)

IMPACT_SPEC = Spec(
    table="panel_impacts",
    fields=(
        ref("panel_id"),
        stamp("hit_at"),
        text("speed_band", choices=SPEED_BANDS),
        text("description", max_length=200),
        status("logged", ("logged", "void")),
    ),
    transitions={"logged": ("void",)},
)

SPECS = {spec.table: spec for spec in (PANEL_SPEC, INSPECTION_SPEC, IMPACT_SPEC)}


@commands.options()
def catalogue(_ctx: commands.Context, _args: commands.Args) -> Record:
    """Positions, materials, and grading rule; viewer-safe."""
    return {
        "positions": list(POSITIONS),
        "materials": list(MATERIALS),
        "latches": list(LATCHES),
        "inspection_interval_days": INSPECTION_INTERVAL_DAYS,
        "grade_rule": "worst of face, acrylic, fixings",
    }


add_panel = commands.creator(
    "board_panels", ("code", "position", "material", "height_mm", "latch_kind", "installed_at")
)
list_panels = commands.lister("board_panels", order="code", filters=("position", "status"))


@commands.options(
    "panel_id",
    "inspected_at",
    "face_score",
    "acrylic_score",
    "fixings_score",
    "inspector_name",
    "note",
)
def inspect(ctx: commands.Context, args: commands.Args) -> Record:
    values: Record = {
        "panel_id": commands.require_int(args, "panel_id"),
        "inspected_at": commands.require(args, "inspected_at"),
        "face_score": commands.require_int(args, "face_score"),
        "acrylic_score": commands.require_int(args, "acrylic_score"),
        "fixings_score": commands.require_int(args, "fixings_score"),
        "inspector_name": commands.require(args, "inspector_name"),
    }
    if args.get("note"):
        values["note"] = args["note"]
    with ctx.store.transaction():
        entry = ctx.store.create("panel_inspections", values)
        panel = ctx.store.get("board_panels", int(values["panel_id"]))
        if int(entry["grade"]) <= 1 and panel["status"] == "in_service":
            ctx.store.transition("board_panels", int(panel["id"]), "out_of_service")
        return entry


@commands.options("panel_id", "hit_at", "speed_band", "description")
def log_impact(ctx: commands.Context, args: commands.Args) -> Record:
    panel = ctx.store.get("board_panels", commands.require_int(args, "panel_id"))
    if panel["status"] == "retired":
        raise ConflictError(f"panel {panel['code']} is retired")
    return ctx.store.create(
        "panel_impacts",
        {
            "panel_id": int(panel["id"]),
            "hit_at": commands.require(args, "hit_at"),
            "speed_band": commands.require(args, "speed_band"),
            "description": commands.require(args, "description"),
        },
    )


def _inspections(store: Store, panel_id: int) -> list[Record]:
    return [
        row
        for row in store.list(
            "panel_inspections", where={"panel_id": panel_id}, order="inspected_at"
        )
        if row["status"] == "recorded"
    ]


@commands.options("at")
def due(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Panels due inspection by interval or impact burst (viewer)."""
    at = commands.require_date(args, "at")
    rows: list[Record] = []
    for panel in ctx.store.list("board_panels", order="code"):
        if panel["status"] == "retired":
            continue
        history = _inspections(ctx.store, int(panel["id"]))
        last = parse_ts(str(history[-1]["inspected_at"])) if history else None
        reasons: list[str] = []
        if last is None or at > last + timedelta(days=INSPECTION_INTERVAL_DAYS):
            reasons.append("interval")
        burst_start = at - timedelta(days=IMPACT_BURST_DAYS)
        impacts = [
            row
            for row in ctx.store.list("panel_impacts", where={"panel_id": panel["id"]})
            if row["status"] == "logged"
            and burst_start <= parse_ts(str(row["hit_at"])) <= at
            and (last is None or parse_ts(str(row["hit_at"])) > last)
        ]
        if len(impacts) >= IMPACT_BURST_COUNT:
            reasons.append("impact_burst")
        if reasons:
            rows.append(
                {
                    "code": panel["code"],
                    "position": panel["position"],
                    "status": panel["status"],
                    "reasons": reasons,
                    "last_grade": history[-1]["grade"] if history else None,
                }
            )
    return rows


@commands.options("id", "at")
def return_to_service(ctx: commands.Context, args: commands.Args) -> Record:
    panel = commands.get_guarded(
        ctx, "board_panels", args, ("out_of_service",), "panel #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    history = _inspections(ctx.store, int(panel["id"]))
    fresh = [
        row
        for row in history
        if int(row["grade"]) >= 3
        and at - timedelta(days=30) <= parse_ts(str(row["inspected_at"])) <= at
    ]
    if not fresh:
        raise ConflictError("return needs an inspection grading 3+ inside 30 days")
    return ctx.store.transition("board_panels", int(panel["id"]), "in_service")


@commands.options("at")
def replacement_plan(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Panels grading 2 or worse, oldest first (manager)."""
    commands.require_date(args, "at")
    rows: list[Record] = []
    for panel in ctx.store.list("board_panels", order="installed_at"):
        if panel["status"] == "retired":
            continue
        history = _inspections(ctx.store, int(panel["id"]))
        if history and int(history[-1]["grade"]) <= 2:
            rows.append(
                {
                    "code": panel["code"],
                    "position": panel["position"],
                    "material": panel["material"],
                    "installed_at": panel["installed_at"],
                    "last_grade": history[-1]["grade"],
                }
            )
    return rows


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    inspections = [
        row
        for row in commands.window_rows(ctx.store, "panel_inspections", "inspected_at", args)
        if row["status"] == "recorded"
    ]
    impacts = [
        row
        for row in commands.window_rows(ctx.store, "panel_impacts", "hit_at", args)
        if row["status"] == "logged"
    ]
    return {
        "inspections": len(inspections),
        "grades": {
            str(grade): sum(1 for row in inspections if int(row["grade"]) == grade)
            for grade in range(6)
        },
        "impacts": len(impacts),
        "fast_impacts": sum(1 for row in impacts if row["speed_band"] == "fast"),
        "panels_out_of_service": ctx.store.count(
            "board_panels", where={"status": "out_of_service"}
        ),
    }


COMMANDS = (
    commands.cmd("panels catalogue", "Panel positions and grading.", catalogue),
    commands.cmd("panels panel-add", "Add a board panel (manager).", add_panel),
    commands.cmd("panels panels", "List board panels.", list_panels),
    commands.cmd("panels inspect", "Inspect a panel (worst-of-three).", inspect),
    commands.cmd("panels impact", "Log a panel impact.", log_impact),
    commands.cmd("panels due", "Panels due inspection.", due),
    commands.cmd("panels return", "Return a panel to service (manager).", return_to_service),
    commands.cmd("panels replacement-plan", "Low-grade panels (manager).", replacement_plan),
    commands.cmd("panels summary", "Inspection totals (manager).", summary),
)
