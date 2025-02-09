"""Goal frames: nets, pegs, padding, and displacement events.

Rules unique to this slice:
- A frame is a stated size (183 cm by 122 cm senior, smaller for
  youth), a net whose mesh is measured in exact millimetres, and
  pegs that hold it to the ice. Mesh wider than 45 mm lets a puck
  through the net and is refused at inspection, because a goal
  that passes through the netting starts an argument nobody wins.
- Pegs are flexible breakaway pegs: a frame that cannot move when
  a skater hits it is a wall. A frame found on rigid pegs, or with
  padding missing from a post, leaves service in the same
  transaction as the inspection that found it, and returns only
  on a passing inspection.
- Displacement is an event, not a shrug: every time a frame comes
  off its pegs in a game the attendant records the game, the
  period, and whether play was stopped. Three displacements in
  one game flag the peg set for replacement in the summary.
- Nets are replaced on wear, not on looks: each net carries an
  installed date and a stated life in months, and nets past it at
  an explicit date are listed with days overdue.
- Frame list and catalogue are viewer-safe. Inspections and
  displacement events need an operator; adding frames, net
  replacement, and the summary need a manager.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS

FRAME_SIZES = {"senior": (183, 122), "junior": (170, 115), "youth": (150, 100), "mini": (120, 90)}
PEG_KINDS = ("flexible", "breakaway", "rigid")
NET_LIFE_MONTHS = 18
MESH_MAX_MM = 45
DISPLACEMENT_FLAG_COUNT = 3


def frame_area_cm2(size: str) -> int:
    """Mouth area of a frame size in exact square centimetres."""
    try:
        width, height = FRAME_SIZES[size]
    except KeyError:
        raise ValidationError(f"size must be one of {tuple(FRAME_SIZES)}: {size!r}") from None
    return width * height


def net_due_at(installed_at: str) -> str:
    """Net replacement due date, eighteen thirty-day months out."""
    return format_ts(parse_ts(installed_at, "installed_at") + timedelta(days=30 * NET_LIFE_MONTHS))


def inspection_passes(mesh_mm: int, peg_kind: str, padding_ok: bool) -> bool:
    """True only when mesh, pegs, and padding all pass."""
    if peg_kind not in PEG_KINDS:
        raise ValidationError(f"peg_kind must be one of {PEG_KINDS}: {peg_kind!r}")
    if mesh_mm < 1:
        raise ValidationError("mesh_mm must be at least 1")
    return mesh_mm <= MESH_MAX_MM and peg_kind != "rigid" and padding_ok


def _validate_frame(_store: Store, values: Record) -> None:
    expected = frame_area_cm2(str(values["size"]))
    if int(values["mouth_area_cm2"]) != expected:
        raise ValidationError(f"mouth_area_cm2 must be the computed {expected}")


FRAME_SPEC = spec(
    "goal_frames",
    code=text(max_length=20),
    sheet_label=text(max_length=60),
    size=text(choices=tuple(FRAME_SIZES)),
    mouth_area_cm2=count(minimum=1, maximum=100_000),
    net_installed_at=stamp(),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
    validate=_validate_frame,
)

INSPECTION_SPEC = spec(
    "goal_frame_inspections",
    frame_id=ref(),
    inspected_at=stamp(),
    mesh_mm=count(minimum=1, maximum=200),
    peg_kind=text(choices=PEG_KINDS),
    padding_ok=flag(),
    passed=flag(),
    inspector_name=text(max_length=80),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

DISPLACEMENT_SPEC = spec(
    "goal_displacements",
    frame_id=ref(),
    game_label=text(max_length=80),
    period_number=count(minimum=1, maximum=6),
    occurred_at=stamp(),
    play_stopped=flag(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

NET_SPEC = spec(
    "goal_net_replacements",
    frame_id=ref(),
    replaced_at=stamp(),
    cost_cents=money(default=0),
    fitter_name=text(max_length=80),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

SPECS = {s.table: s for s in (FRAME_SPEC, INSPECTION_SPEC, DISPLACEMENT_SPEC, NET_SPEC)}


# -- service layer ---------------------------------------------------
def add_frame(
    store: Store, code: str, sheet_label: str, size: str, net_installed_at: str
) -> Record:
    """Add a frame; mouth area derives from the stated size."""
    parse_ts(net_installed_at, "net_installed_at")
    entry = store.create(
        "goal_frames",
        {
            "code": code,
            "sheet_label": sheet_label,
            "size": size,
            "mouth_area_cm2": frame_area_cm2(size),
            "net_installed_at": net_installed_at,
        },
    )
    entry["net_due_at"] = net_due_at(net_installed_at)
    return entry


def inspect_frame(
    store: Store,
    frame_id: int,
    inspected_at: str,
    mesh_mm: int,
    peg_kind: str,
    padding_ok: bool,
    inspector_name: str,
) -> Record:
    """Inspect mesh, pegs, and padding; failure sidelines the frame."""
    parse_ts(inspected_at, "inspected_at")
    passed = inspection_passes(mesh_mm, peg_kind, padding_ok)
    with store.transaction():
        frame = store.get("goal_frames", frame_id)
        if frame["status"] == "retired":
            raise ConflictError(f"frame {frame['code']} is retired")
        entry = store.create(
            "goal_frame_inspections",
            {
                "frame_id": frame_id,
                "inspected_at": inspected_at,
                "mesh_mm": mesh_mm,
                "peg_kind": peg_kind,
                "padding_ok": 1 if padding_ok else 0,
                "passed": 1 if passed else 0,
                "inspector_name": inspector_name,
            },
        )
        if not passed and frame["status"] == "in_service":
            store.transition("goal_frames", frame_id, "out_of_service")
        elif passed and frame["status"] == "out_of_service":
            store.transition("goal_frames", frame_id, "in_service")
    entry["frame_status"] = store.get("goal_frames", frame_id)["status"]
    return entry


def record_displacement(
    store: Store,
    frame_id: int,
    game_label: str,
    period_number: int,
    occurred_at: str,
    play_stopped: bool,
) -> Record:
    """Record a frame coming off its pegs during a game."""
    parse_ts(occurred_at, "occurred_at")
    frame = store.get("goal_frames", frame_id)
    if frame["status"] != "in_service":
        raise ConflictError(f"frame {frame['code']} is {frame['status']}")
    entry = store.create(
        "goal_displacements",
        {
            "frame_id": frame_id,
            "game_label": game_label,
            "period_number": period_number,
            "occurred_at": occurred_at,
            "play_stopped": 1 if play_stopped else 0,
        },
    )
    in_game = store.count(
        "goal_displacements",
        {"frame_id": frame_id, "game_label": game_label, "status": "recorded"},
    )
    entry["displacements_in_game"] = in_game
    entry["peg_set_flagged"] = in_game >= DISPLACEMENT_FLAG_COUNT
    return entry


def replace_net(
    store: Store, frame_id: int, replaced_at: str, cost_cents: int, fitter_name: str
) -> Record:
    """Replace a net; the frame's net clock restarts that day."""
    parse_ts(replaced_at, "replaced_at")
    with store.transaction():
        frame = store.get("goal_frames", frame_id)
        if frame["status"] == "retired":
            raise ConflictError(f"frame {frame['code']} is retired")
        entry = store.create(
            "goal_net_replacements",
            {
                "frame_id": frame_id,
                "replaced_at": replaced_at,
                "cost_cents": cost_cents,
                "fitter_name": fitter_name,
            },
        )
        store.update("goal_frames", frame_id, {"net_installed_at": replaced_at})
    entry["net_due_at"] = net_due_at(replaced_at)
    return entry


def nets_due(store: Store, at: datetime) -> list[Record]:
    """Nets past their stated life at an explicit date."""
    rows: list[Record] = []
    for frame in store.list("goal_frames", order="code"):
        if frame["status"] == "retired":
            continue
        due = net_due_at(str(frame["net_installed_at"]))
        if parse_ts(due) < at:
            rows.append(
                {
                    "code": frame["code"],
                    "sheet_label": frame["sheet_label"],
                    "net_installed_at": frame["net_installed_at"],
                    "due_at": due,
                    "days_overdue": (at - parse_ts(due)).days,
                }
            )
    return rows


def goal_frames_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Inspections, displacements, nets, and frames in service."""
    return {
        "inspections": store.count_between("goal_frame_inspections", "inspected_at", start, end),
        "inspections_failed": store.count_between(
            "goal_frame_inspections", "inspected_at", start, end, {"passed": 0}
        ),
        "displacements": store.count_between("goal_displacements", "occurred_at", start, end),
        "play_stopped": store.count_between(
            "goal_displacements", "occurred_at", start, end, {"play_stopped": 1}
        ),
        "nets_replaced": store.count_between("goal_net_replacements", "replaced_at", start, end),
        "net_cost_cents": store.sum_between(
            "goal_net_replacements", "cost_cents", "replaced_at", start, end
        ),
        "frames_in_service": store.count("goal_frames", {"status": "in_service"}),
        "frames_out_of_service": store.count("goal_frames", {"status": "out_of_service"}),
        "frames_by_size": store.group_counts(
            "goal_frames", "size", where={"status": "in_service"}, choices=tuple(FRAME_SIZES)
        ),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    frame_sizes={name: list(dims) for name, dims in FRAME_SIZES.items()},
    peg_kinds=PEG_KINDS,
    mesh_max_mm=MESH_MAX_MM,
    net_life_months=NET_LIFE_MONTHS,
    displacement_flag_count=DISPLACEMENT_FLAG_COUNT,
)
list_frames = commands.lister("goal_frames", order="code", filters=("size", "status"))
add = commands.delegate(add_frame, "code", "sheet_label", "size", "net_installed_at")
retire = commands.dated_transitioner("goal_frames", "retired")
inspect = commands.delegate(
    inspect_frame,
    "frame_id:int",
    "inspected_at",
    "mesh_mm:int",
    "peg_kind",
    "padding_ok:flag",
    "inspector_name",
)
displacement = commands.delegate(
    record_displacement,
    "frame_id:int",
    "game_label",
    "period_number:int",
    "occurred_at",
    "play_stopped:flag",
)
net_replace = commands.delegate(
    replace_net, "frame_id:int", "replaced_at", "cost_cents:int=0", "fitter_name"
)
due = commands.delegate(nets_due, "at:date")
summary = commands.delegate(goal_frames_summary, "window")

COMMANDS = commands.registry(
    "goalframes",
    ("catalogue", "Sizes, peg kinds, mesh limit.", catalogue),
    ("frames", "Goal frames.", list_frames),
    ("frame-add", "Add a goal frame (manager).", add),
    ("frame-retire", "Retire a goal frame (manager).", retire),
    ("inspect", "Inspect mesh, pegs, padding.", inspect),
    ("displacement", "Record a frame displacement.", displacement),
    ("net-replace", "Replace a net (manager).", net_replace),
    ("nets-due", "Nets past their life (manager).", due),
    ("summary", "Goal frames summary (manager).", summary),
)
