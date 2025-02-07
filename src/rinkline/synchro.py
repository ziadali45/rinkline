"""Synchronised skating: teams, elements, deductions, scores.

Rules unique to this slice:
- A programme is a list of elements (wheel, block, circle, line,
  intersection, lifts where the level allows) each with a base
  value in exact tenths of a point. The technical score is the
  sum of base values plus grades of execution, also in tenths;
  a stored total that disagrees with its elements is refused.
- Deductions are mechanical: a fall costs 10 tenths, an
  interruption 20, a costume piece on the ice 10. They are
  recorded as events with reasons and subtracted by computation,
  never typed as a lump.
- Team size is bounded by level (8-16 senior, 8-12 junior,
  8-16 novice, 6-12 juvenile); a roster outside its level is
  refused at registration, and a performance by a team whose
  roster changed that day names the skaters fielded.
- Team names and results are viewer-safe. Element sheets and
  the summary need a manager; recording elements and deductions
  needs an operator.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, ref, spec, stamp, status, text

LEVELS = ("senior", "junior", "novice", "juvenile")
ROSTER_BOUNDS = {"senior": (8, 16), "junior": (8, 12), "novice": (8, 16), "juvenile": (6, 12)}
ELEMENTS = ("wheel", "block", "circle", "line", "intersection", "lift", "creative")
DEDUCTION_KINDS = {"fall": 10, "interruption": 20, "costume_piece": 10, "time_violation": 10}
PROGRAMMES = ("short", "free")


def roster_ok(level: str, skaters: int) -> bool:
    """True when a roster size fits its level bounds."""
    try:
        low, high = ROSTER_BOUNDS[level]
    except KeyError:
        raise ValidationError(f"level must be one of {LEVELS}: {level!r}") from None
    return low <= skaters <= high


def deduction_tenths(kind: str) -> int:
    """Mechanical deduction for a kind, exact tenths."""
    try:
        return DEDUCTION_KINDS[kind]
    except KeyError:
        raise ValidationError(
            f"deduction kind must be one of {tuple(DEDUCTION_KINDS)}: {kind!r}"
        ) from None


def technical_score_tenths(elements: list[Record]) -> int:
    """Base values plus grades of execution, exact tenths."""
    return sum(
        int(row["base_value_tenths"]) + int(row["grade_tenths"])
        for row in elements
        if row["status"] == "recorded"
    )


def _validate_team(_store: Store, values: Record) -> None:
    if not roster_ok(str(values["level"]), int(values["roster_size"])):
        low, high = ROSTER_BOUNDS[str(values["level"])]
        raise ValidationError(
            f"roster {values['roster_size']} is outside {low}-{high} for {values['level']}"
        )


TEAM_SPEC = spec(
    "synchro_teams",
    name=text(max_length=80),
    level=text(choices=LEVELS),
    roster_size=count(minimum=1, maximum=40),
    status=status("active", ("active", "withdrawn")),
    unique=("name",),
    transitions={"active": ("withdrawn",), "withdrawn": ("active",)},
    validate=_validate_team,
)

PERFORMANCE_SPEC = spec(
    "synchro_performances",
    team_id=ref(),
    event_label=text(max_length=80),
    programme=text(choices=PROGRAMMES),
    skaters_fielded=count(minimum=1, maximum=40),
    performed_at=stamp(),
    status=status("skated", ("skated", "withdrawn", "void")),
    transitions={"skated": ("void",)},
)

ELEMENT_SPEC = spec(
    "synchro_elements",
    performance_id=ref(),
    element=text(choices=ELEMENTS),
    base_value_tenths=count(maximum=2_000),
    grade_tenths=count(minimum=-500, maximum=500, default=0),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

DEDUCTION_SPEC = spec(
    "synchro_deductions",
    performance_id=ref(),
    kind=text(choices=tuple(DEDUCTION_KINDS)),
    tenths=count(maximum=500),
    noted_at=stamp(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

SPECS = {s.table: s for s in (TEAM_SPEC, PERFORMANCE_SPEC, ELEMENT_SPEC, DEDUCTION_SPEC)}


# -- service layer ---------------------------------------------------
def record_performance(
    store: Store,
    team_id: int,
    event_label: str,
    programme: str,
    skaters_fielded: int,
    performed_at: str,
) -> Record:
    """Record a skate; the fielded roster must fit the level."""
    parse_ts(performed_at, "performed_at")
    team = store.get("synchro_teams", team_id)
    if team["status"] != "active":
        raise ConflictError(f"team {team['name']} is {team['status']}")
    if not roster_ok(str(team["level"]), skaters_fielded):
        low, high = ROSTER_BOUNDS[str(team["level"])]
        raise ValidationError(f"fielded {skaters_fielded} is outside {low}-{high}")
    if skaters_fielded > int(team["roster_size"]):
        raise ValidationError("cannot field more skaters than the roster holds")
    return store.create(
        "synchro_performances",
        {
            "team_id": team_id,
            "event_label": event_label,
            "programme": programme,
            "skaters_fielded": skaters_fielded,
            "performed_at": performed_at,
        },
    )


def record_element(
    store: Store, performance_id: int, element: str, base_value_tenths: int, grade_tenths: int
) -> Record:
    """Record one element with its base value and grade."""
    performance = store.get("synchro_performances", performance_id)
    if performance["status"] != "skated":
        raise ConflictError(f"performance #{performance_id} is {performance['status']}")
    entry = store.create(
        "synchro_elements",
        {
            "performance_id": performance_id,
            "element": element,
            "base_value_tenths": base_value_tenths,
            "grade_tenths": grade_tenths,
        },
    )
    entry["element_score_tenths"] = base_value_tenths + grade_tenths
    return entry


def record_deduction(store: Store, performance_id: int, kind: str, noted_at: str) -> Record:
    """Record a mechanical deduction at its fixed value."""
    parse_ts(noted_at, "noted_at")
    store.get("synchro_performances", performance_id)
    return store.create(
        "synchro_deductions",
        {
            "performance_id": performance_id,
            "kind": kind,
            "tenths": deduction_tenths(kind),
            "noted_at": noted_at,
        },
    )


def performance_score(store: Store, performance_id: int) -> Record:
    """Technical score less deductions, computed from events."""
    performance = store.get("synchro_performances", performance_id)
    elements = store.list("synchro_elements", where={"performance_id": performance_id})
    deductions = store.list(
        "synchro_deductions", where={"performance_id": performance_id, "status": "recorded"}
    )
    technical = technical_score_tenths(elements)
    deducted = sum(int(row["tenths"]) for row in deductions)
    return {
        "performance_id": performance_id,
        "team_id": performance["team_id"],
        "programme": performance["programme"],
        "elements": sum(1 for row in elements if row["status"] == "recorded"),
        "technical_tenths": technical,
        "deductions_tenths": deducted,
        "total_tenths": technical - deducted,
    }


def synchro_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Performances, elements, deductions, and teams."""
    return {
        "performances": store.count_between("synchro_performances", "performed_at", start, end),
        "by_programme": store.group_counts(
            "synchro_performances",
            "programme",
            window=("performed_at", start, end),
            choices=PROGRAMMES,
        ),
        "deductions": store.count_between("synchro_deductions", "noted_at", start, end),
        "deduction_tenths": store.sum_between(
            "synchro_deductions", "tenths", "noted_at", start, end
        ),
        "falls": store.count_between(
            "synchro_deductions", "noted_at", start, end, {"kind": "fall"}
        ),
        "teams_by_level": store.group_counts(
            "synchro_teams", "level", where={"status": "active"}, choices=LEVELS
        ),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    levels=LEVELS,
    elements=ELEMENTS,
    programmes=PROGRAMMES,
    deduction_kinds=dict(DEDUCTION_KINDS),
)
add_team = commands.creator("synchro_teams", ("name", "level", "roster_size"))
list_teams = commands.lister("synchro_teams", order="name", filters=("level", "status"))
performance = commands.delegate(
    record_performance,
    "team_id:int",
    "event_label",
    "programme",
    "skaters_fielded:int",
    "performed_at",
)
element = commands.delegate(
    record_element, "performance_id:int", "element", "base_value_tenths:int", "grade_tenths:int=0"
)
deduction = commands.delegate(record_deduction, "performance_id:int", "kind", "noted_at")
score = commands.delegate(performance_score, "id:int")
summary = commands.delegate(synchro_summary, "window")

COMMANDS = commands.registry(
    "synchro",
    ("catalogue", "Levels, elements, deductions.", catalogue),
    ("team-add", "Add a team (manager).", add_team),
    ("teams", "Synchro teams.", list_teams),
    ("performance", "Record a performance (manager).", performance),
    ("element", "Record an element.", element),
    ("deduction", "Record a deduction.", deduction),
    ("score", "Computed performance score.", score),
    ("summary", "Synchro summary (manager).", summary),
)
