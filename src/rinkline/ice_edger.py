"""Ice edger: the corner machine the resurfacer cannot reach.

Rules unique to this slice:
- The resurfacer leaves a ridge along the boards. The edger
  shaves it in passes, and each pass takes at most 3 mm: deeper
  cuts gouge the corner and expose paint. Pass depth is stated
  in exact millimetres and the total shaved is computed.
- Edge height is measured against the sheet datum in millimetres.
  A corner more than 8 mm proud of the sheet catches skates, so
  the survey flags it before the next session, not after a fall.
- The edger blade is a consumable with a stated life in working
  minutes. Past that life it tears instead of cutting, so a run
  that would cross the limit is refused until the blade is
  changed and the change is recorded with its cost.
- Battery machines state charge in basis points; a run starting
  under a quarter charge risks dying mid-corner with the blade
  down, so it is refused rather than rescued.
- The catalogue and machine list are viewer-safe. Runs and
  surveys need an operator; buying machines, blade money, and
  the summary need a manager.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text

CORNERS = ("north_east", "north_west", "south_east", "south_west", "players_gate", "zamboni_gate")
MAX_PASS_MM = 3
PROUD_LIMIT_MM = 8
MIN_CHARGE_BPS = 2500
BLADE_LIFE_MINUTES = 600


def passes_needed(proud_mm: int) -> int:
    """Passes to bring a proud corner back to datum, 3 mm each."""
    if proud_mm < 0 or proud_mm > 60:
        raise ValidationError("proud_mm must sit between 0 and 60")
    return -(-proud_mm // MAX_PASS_MM)


def corner_verdict(proud_mm: int) -> str:
    """Whether a surveyed corner is safe, due, or dangerous."""
    if proud_mm < 0 or proud_mm > 60:
        raise ValidationError("proud_mm must sit between 0 and 60")
    if proud_mm > PROUD_LIMIT_MM:
        return "catches_skates"
    if proud_mm > 3:
        return "due_edging"
    return "flush"


def blade_remaining_minutes(used_minutes: int) -> int:
    """Working minutes left before the blade tears, never negative."""
    if used_minutes < 0:
        raise ValidationError("used_minutes cannot be negative")
    return max(0, BLADE_LIFE_MINUTES - used_minutes)


EDGER_SPEC = spec(
    "ice_edgers",
    code=text(max_length=20),
    blade_used_minutes=count(maximum=100_000, default=0),
    charge_bps=count(maximum=10_000, default=10_000),
    status=status("ready", ("ready", "running", "blade_due", "retired")),
    unique=("code",),
    transitions={
        "ready": ("running", "blade_due", "retired"),
        "running": ("ready", "blade_due"),
        "blade_due": ("ready", "retired"),
    },
)

RUN_SPEC = spec(
    "edger_runs",
    edger_id=ref(),
    corner=text(choices=CORNERS),
    proud_before_mm=count(maximum=60),
    passes=count(minimum=1, maximum=20),
    shaved_mm=count(maximum=60),
    minutes=count(minimum=1, maximum=240),
    started_at=stamp(),
    operator_name=text(max_length=80),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

SURVEY_SPEC = spec(
    "corner_surveys",
    corner=text(choices=CORNERS),
    proud_mm=count(maximum=60),
    surveyed_at=stamp(),
    surveyor_name=text(max_length=80),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

BLADE_SPEC = spec(
    "edger_blade_changes",
    edger_id=ref(),
    changed_at=stamp(),
    cost_cents=money(),
    fitter_name=text(max_length=80),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

SPECS = {s.table: s for s in (EDGER_SPEC, RUN_SPEC, SURVEY_SPEC, BLADE_SPEC)}


# -- service layer ---------------------------------------------------
def add_edger(store: Store, code: str, charge_bps: int) -> Record:
    """Add an edger with a fresh blade and a stated charge."""
    entry = store.create("ice_edgers", {"code": code, "charge_bps": charge_bps})
    entry["blade_life_minutes"] = BLADE_LIFE_MINUTES
    return entry


def run_edger(
    store: Store,
    edger_id: int,
    corner: str,
    proud_before_mm: int,
    passes: int,
    minutes: int,
    started_at: str,
    operator_name: str,
) -> Record:
    """Run the edger on one corner within blade and charge limits."""
    parse_ts(started_at, "started_at")
    shaved = min(proud_before_mm, passes * MAX_PASS_MM)
    with store.transaction():
        edger = store.get_in("ice_edgers", edger_id, ("ready",), "ice edger")
        if int(edger["charge_bps"]) < MIN_CHARGE_BPS:
            raise ConflictError(
                f"edger {edger['code']} charge {edger['charge_bps']} bps is under a quarter"
            )
        if int(edger["blade_used_minutes"]) + minutes > BLADE_LIFE_MINUTES:
            raise ConflictError(f"edger {edger['code']} blade would cross its life mid-run")
        entry = store.create(
            "edger_runs",
            {
                "edger_id": edger_id,
                "corner": corner,
                "proud_before_mm": proud_before_mm,
                "passes": passes,
                "shaved_mm": shaved,
                "minutes": minutes,
                "started_at": started_at,
                "operator_name": operator_name,
            },
        )
        used = int(edger["blade_used_minutes"]) + minutes
        store.update(
            "ice_edgers",
            edger_id,
            {
                "blade_used_minutes": used,
                "charge_bps": max(0, int(edger["charge_bps"]) - minutes * 25),
                "status": "blade_due" if used >= BLADE_LIFE_MINUTES else "ready",
            },
        )
    entry["proud_after_mm"] = proud_before_mm - shaved
    entry["verdict_after"] = corner_verdict(proud_before_mm - shaved)
    entry["blade_remaining_minutes"] = blade_remaining_minutes(used)
    return entry


def survey_corner(
    store: Store, corner: str, proud_mm: int, surveyed_at: str, surveyor_name: str
) -> Record:
    """Survey one corner against the sheet datum."""
    parse_ts(surveyed_at, "surveyed_at")
    entry = store.create(
        "corner_surveys",
        {
            "corner": corner,
            "proud_mm": proud_mm,
            "surveyed_at": surveyed_at,
            "surveyor_name": surveyor_name,
        },
    )
    entry["verdict"] = corner_verdict(proud_mm)
    entry["passes_needed"] = passes_needed(proud_mm)
    return entry


def change_blade(
    store: Store, edger_id: int, changed_at: str, cost_cents: int, fitter_name: str
) -> Record:
    """Fit a fresh blade; the used-minutes counter resets."""
    parse_ts(changed_at, "changed_at")
    with store.transaction():
        edger = store.get("ice_edgers", edger_id)
        if edger["status"] == "retired":
            raise ConflictError(f"edger {edger['code']} is retired")
        entry = store.create(
            "edger_blade_changes",
            {
                "edger_id": edger_id,
                "changed_at": changed_at,
                "cost_cents": cost_cents,
                "fitter_name": fitter_name,
            },
        )
        store.update("ice_edgers", edger_id, {"blade_used_minutes": 0, "status": "ready"})
    entry["blade_life_minutes"] = BLADE_LIFE_MINUTES
    return entry


def charge_edger(store: Store, edger_id: int, charge_bps: int, at: str) -> Record:
    """Record a charge level after plugging the machine in."""
    parse_ts(at, "at")
    edger = store.get("ice_edgers", edger_id)
    if edger["status"] == "retired":
        raise ConflictError(f"edger {edger['code']} is retired")
    return store.update("ice_edgers", edger_id, {"charge_bps": charge_bps})


def edger_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Runs, shaved millimetres, and blade money over a window."""
    return {
        "runs": store.count_between("edger_runs", "started_at", start, end),
        "shaved_mm": store.sum_between("edger_runs", "shaved_mm", "started_at", start, end),
        "working_minutes": store.sum_between("edger_runs", "minutes", "started_at", start, end),
        "runs_by_corner": store.group_counts(
            "edger_runs", "corner", window=("started_at", start, end), choices=CORNERS
        ),
        "surveys": store.count_between("corner_surveys", "surveyed_at", start, end),
        "dangerous_surveys": sum(
            1
            for row in store.between("corner_surveys", "surveyed_at", start, end)
            if int(row["proud_mm"]) > PROUD_LIMIT_MM
        ),
        "blade_changes": store.count_between("edger_blade_changes", "changed_at", start, end),
        "blade_cost_cents": store.sum_between(
            "edger_blade_changes", "cost_cents", "changed_at", start, end
        ),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    corners=CORNERS,
    max_pass_mm=MAX_PASS_MM,
    proud_limit_mm=PROUD_LIMIT_MM,
    min_charge_bps=MIN_CHARGE_BPS,
    blade_life_minutes=BLADE_LIFE_MINUTES,
)
list_edgers = commands.lister("ice_edgers", order="code", filters=("status",))
add = commands.delegate(add_edger, "code", "charge_bps:int=10000")
run = commands.delegate(
    run_edger,
    "edger_id:int",
    "corner",
    "proud_before_mm:int",
    "passes:int",
    "minutes:int",
    "started_at",
    "operator_name",
)
survey = commands.delegate(survey_corner, "corner", "proud_mm:int", "surveyed_at", "surveyor_name")
blade = commands.delegate(
    change_blade, "edger_id:int", "changed_at", "cost_cents:int", "fitter_name"
)
charge = commands.delegate(charge_edger, "id:int", "charge_bps:int", "at")
summary = commands.delegate(edger_summary, "window")

COMMANDS = commands.registry(
    "edger",
    ("catalogue", "Corners, pass depth, blade life.", catalogue),
    ("machines", "Ice edger machines.", list_edgers),
    ("add", "Add an edger (manager).", add),
    ("run", "Edge one corner.", run),
    ("survey", "Survey a corner height.", survey),
    ("blade-change", "Fit a fresh blade (manager).", blade),
    ("charge", "Record battery charge.", charge),
    ("summary", "Ice edger summary (manager).", summary),
)
