"""Stretchers and spine boards: straps, drills, decontamination.

Rules unique to this slice:
- A spine board is only as good as its straps. Each board states
  its strap count, and an inspection that finds a frayed or
  missing strap sidelines the board in the same transaction,
  because the time to learn is not with a player strapped on.
- The board's rated load is stated in exact kilograms. A casualty
  plus kit past that load needs the bariatric board, and the
  deployment record computes the margin instead of hoping.
- Crews drill the ice extraction quarterly: board in, straps on,
  player off the ice inside a stated minute target. Drill times
  are recorded in exact seconds and a slow drill is a training
  action, not a shrug.
- After any deployment with blood or vomit, the board is
  decontaminated before it returns to the bench area, and the
  decon is recorded with the agent used and its contact minutes.
- The catalogue and board list are viewer-safe. Inspections and
  drills need an operator; deployments (which name casualties),
  board purchases, and the summary need a manager.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, ref, spec, stamp, status, text

BOARD_KINDS = ("spine_board", "scoop_stretcher", "basket_stretcher", "vacuum_mattress")
DECON_AGENTS = ("chlorine_1000ppm", "peroxide_wipe", "quaternary_spray")
MIN_STRAPS = 4
DRILL_TARGET_SECONDS = 240
DRILL_INTERVAL_DAYS = 90
DECON_CONTACT_MINUTES = 10


def load_margin_kg(rated_kg: int, casualty_kg: int, kit_kg: int) -> int:
    """Kilograms of rated load to spare, negative when overloaded."""
    if min(rated_kg, casualty_kg, kit_kg) < 0:
        raise ValidationError("loads cannot be negative")
    return rated_kg - casualty_kg - kit_kg


def drill_verdict(seconds: int) -> str:
    """Whether an extraction drill met its minute target."""
    if seconds <= 0 or seconds > 3600:
        raise ValidationError("seconds must sit between 1 and 3600")
    return "inside_target" if seconds <= DRILL_TARGET_SECONDS else "training_action"


def next_drill_due(last_drill_at: str) -> str:
    """Quarterly drill deadline from the last drill stamp."""
    return format_ts(parse_ts(last_drill_at, "last_drill_at") + timedelta(days=DRILL_INTERVAL_DAYS))


BOARD_SPEC = spec(
    "stretcher_boards",
    code=text(max_length=20),
    kind=text(choices=BOARD_KINDS),
    rated_kg=count(minimum=50, maximum=500),
    straps=count(minimum=0, maximum=12),
    status=status("ready", ("ready", "sidelined", "decontaminating", "retired")),
    unique=("code",),
    transitions={
        "ready": ("sidelined", "decontaminating", "retired"),
        "sidelined": ("ready", "retired"),
        "decontaminating": ("ready", "sidelined"),
    },
)

INSPECTION_SPEC = spec(
    "stretcher_inspections",
    board_id=ref(),
    inspected_at=stamp(),
    straps_sound=count(maximum=12),
    head_blocks_ok=count(maximum=1, default=0),
    passed=count(maximum=1, default=0),
    inspector_name=text(max_length=80),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

DEPLOYMENT_SPEC = spec(
    "stretcher_deployments",
    board_id=ref(),
    casualty_name=text(max_length=80),
    casualty_kg=count(minimum=10, maximum=400),
    kit_kg=count(maximum=100, default=0),
    deployed_at=stamp(),
    contamination=text(choices=("none", "blood", "vomit", "other")),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

DRILL_SPEC = spec(
    "extraction_drills",
    board_id=ref(),
    drilled_at=stamp(),
    seconds=count(minimum=1, maximum=3600),
    crew=text(max_length=120),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

DECON_SPEC = spec(
    "stretcher_decontaminations",
    board_id=ref(),
    cleaned_at=stamp(),
    agent=text(choices=DECON_AGENTS),
    contact_minutes=count(minimum=1, maximum=120),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

SPECS = {s.table: s for s in (BOARD_SPEC, INSPECTION_SPEC, DEPLOYMENT_SPEC, DRILL_SPEC, DECON_SPEC)}


# -- service layer ---------------------------------------------------
def add_board(store: Store, code: str, kind: str, rated_kg: int, straps: int) -> Record:
    """Add a board with its rated load and strap count."""
    if straps < MIN_STRAPS:
        raise ConflictError(f"a board needs at least {MIN_STRAPS} straps")
    return store.create(
        "stretcher_boards",
        {"code": code, "kind": kind, "rated_kg": rated_kg, "straps": straps},
    )


def inspect_board(
    store: Store,
    board_id: int,
    inspected_at: str,
    straps_sound: int,
    head_blocks_ok: bool,
    inspector_name: str,
) -> Record:
    """Inspect straps and head blocks; a shortfall sidelines it."""
    parse_ts(inspected_at, "inspected_at")
    with store.transaction():
        board = store.get("stretcher_boards", board_id)
        if board["status"] == "retired":
            raise ConflictError(f"board {board['code']} is retired")
        passed = straps_sound >= int(board["straps"]) and head_blocks_ok
        entry = store.create(
            "stretcher_inspections",
            {
                "board_id": board_id,
                "inspected_at": inspected_at,
                "straps_sound": straps_sound,
                "head_blocks_ok": 1 if head_blocks_ok else 0,
                "passed": 1 if passed else 0,
                "inspector_name": inspector_name,
            },
        )
        if not passed and board["status"] == "ready":
            store.update("stretcher_boards", board_id, {"status": "sidelined"})
        elif passed and board["status"] == "sidelined":
            store.update("stretcher_boards", board_id, {"status": "ready"})
    entry["straps_required"] = int(board["straps"])
    return entry


def deploy_board(
    store: Store,
    board_id: int,
    casualty_name: str,
    casualty_kg: int,
    kit_kg: int,
    deployed_at: str,
    contamination: str,
) -> Record:
    """Deploy a board inside its rated load; contamination quarantines."""
    parse_ts(deployed_at, "deployed_at")
    with store.transaction():
        board = store.get_in("stretcher_boards", board_id, ("ready",), "stretcher board")
        margin = load_margin_kg(int(board["rated_kg"]), casualty_kg, kit_kg)
        if margin < 0:
            raise ConflictError(f"load passes board {board['code']} rating by {-margin} kg")
        entry = store.create(
            "stretcher_deployments",
            {
                "board_id": board_id,
                "casualty_name": casualty_name,
                "casualty_kg": casualty_kg,
                "kit_kg": kit_kg,
                "deployed_at": deployed_at,
                "contamination": contamination,
            },
        )
        if contamination != "none":
            store.update("stretcher_boards", board_id, {"status": "decontaminating"})
    entry["load_margin_kg"] = margin
    return entry


def record_drill(store: Store, board_id: int, drilled_at: str, seconds: int, crew: str) -> Record:
    """Record an extraction drill against the minute target."""
    parse_ts(drilled_at, "drilled_at")
    verdict = drill_verdict(seconds)
    board = store.get("stretcher_boards", board_id)
    if board["status"] == "retired":
        raise ConflictError(f"board {board['code']} is retired")
    entry = store.create(
        "extraction_drills",
        {"board_id": board_id, "drilled_at": drilled_at, "seconds": seconds, "crew": crew},
    )
    entry["verdict"] = verdict
    entry["next_drill_due_at"] = next_drill_due(drilled_at)
    return entry


def decontaminate(
    store: Store, board_id: int, cleaned_at: str, agent: str, contact_minutes: int
) -> Record:
    """Decontaminate a board; short contact time does not clear it."""
    parse_ts(cleaned_at, "cleaned_at")
    if contact_minutes < DECON_CONTACT_MINUTES:
        raise ConflictError(
            f"contact {contact_minutes} minutes is under the {DECON_CONTACT_MINUTES} minute floor"
        )
    with store.transaction():
        board = store.get("stretcher_boards", board_id)
        if board["status"] != "decontaminating":
            raise ConflictError(f"board {board['code']} is {board['status']}")
        entry = store.create(
            "stretcher_decontaminations",
            {
                "board_id": board_id,
                "cleaned_at": cleaned_at,
                "agent": agent,
                "contact_minutes": contact_minutes,
            },
        )
        store.update("stretcher_boards", board_id, {"status": "ready"})
    return entry


def stretcher_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Inspections, deployments, drills, and decon over a window."""
    drills = store.between("extraction_drills", "drilled_at", start, end)
    return {
        "inspections": store.count_between("stretcher_inspections", "inspected_at", start, end),
        "inspection_failures": store.count_between(
            "stretcher_inspections", "inspected_at", start, end, {"passed": 0}
        ),
        "deployments": store.count_between("stretcher_deployments", "deployed_at", start, end),
        "contaminated_deployments": sum(
            1
            for row in store.between("stretcher_deployments", "deployed_at", start, end)
            if row["contamination"] != "none"
        ),
        "drills": len(drills),
        "drills_over_target": sum(
            1 for row in drills if int(row["seconds"]) > DRILL_TARGET_SECONDS
        ),
        "decontaminations": store.count_between(
            "stretcher_decontaminations", "cleaned_at", start, end
        ),
        "boards_by_kind": store.group_counts("stretcher_boards", "kind", choices=BOARD_KINDS),
        "boards_ready": store.count("stretcher_boards", {"status": "ready"}),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    board_kinds=BOARD_KINDS,
    decon_agents=DECON_AGENTS,
    min_straps=MIN_STRAPS,
    drill_target_seconds=DRILL_TARGET_SECONDS,
    drill_interval_days=DRILL_INTERVAL_DAYS,
    decon_contact_minutes=DECON_CONTACT_MINUTES,
)
list_boards = commands.lister("stretcher_boards", order="code", filters=("kind", "status"))
add = commands.delegate(add_board, "code", "kind", "rated_kg:int", "straps:int")
inspect = commands.delegate(
    inspect_board,
    "board_id:int",
    "inspected_at",
    "straps_sound:int",
    "head_blocks_ok:flag",
    "inspector_name",
)
deploy = commands.delegate(
    deploy_board,
    "board_id:int",
    "casualty_name",
    "casualty_kg:int",
    "kit_kg:int=0",
    "deployed_at",
    "contamination",
)
drill = commands.delegate(record_drill, "board_id:int", "drilled_at", "seconds:int", "crew")
decon = commands.delegate(
    decontaminate, "board_id:int", "cleaned_at", "agent", "contact_minutes:int"
)
summary = commands.delegate(stretcher_summary, "window")

COMMANDS = commands.registry(
    "stretchers",
    ("catalogue", "Board kinds, straps, drill target.", catalogue),
    ("boards", "Stretcher boards.", list_boards),
    ("add", "Add a board (manager).", add),
    ("inspect", "Inspect straps and head blocks.", inspect),
    ("deploy", "Deploy a board (manager).", deploy),
    ("drill", "Record an extraction drill.", drill),
    ("decontaminate", "Decontaminate a board.", decon),
    ("summary", "Stretcher summary (manager).", summary),
)
