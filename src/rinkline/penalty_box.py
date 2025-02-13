"""Penalty box: servings, release timing, and clock checks.

Rules unique to this slice:
- A serving is a player, a team, an offence, and a length from the
  rulebook set (2, 4, 5, or 10 minutes); any other length is
  refused, because a three-minute penalty is a typing error, not
  a local rule. The release due time is computed from the start
  and stored, never typed by the attendant.
- One box holds a stated number of seated players. A serving that
  would seat more than the box holds at the same instant is
  refused inside the transaction, so two attendants cannot both
  squeeze in the last seat.
- Release is honest about why: a minor (2 or 4 minutes) may end
  early only on a power-play goal, a major or misconduct runs its
  full length, and releasing before the due time for any other
  reason is refused. Late release is recorded in exact seconds,
  because a player held past his time is a fairness complaint
  with a number attached.
- The box clock is checked against the game clock; drift beyond
  two seconds fails the check and is counted, not averaged away.
- Player names are a register: servings and the summary need a
  manager. The box list and catalogue are viewer-safe; serving,
  releasing, and clock checks need an operator.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, flag, ref, spec, stamp, status, text

OFFENCES = (
    "tripping",
    "hooking",
    "slashing",
    "boarding",
    "roughing",
    "interference",
    "delay_of_game",
    "unsportsmanlike",
    "fighting",
    "other",
)
PENALTY_MINUTES = (2, 4, 5, 10)
MINOR_MINUTES = (2, 4)
RELEASE_REASONS = ("served", "powerplay_goal", "period_end", "game_end")
CLOCK_DRIFT_LIMIT_SECONDS = 2
DEFAULT_BOX_SEATS = 4


def release_due(starts_at: str, minutes: int) -> str:
    """Due time from start plus the rulebook length, exact minutes."""
    if minutes not in PENALTY_MINUTES:
        raise ValidationError(f"penalty minutes must be one of {PENALTY_MINUTES}: {minutes}")
    return format_ts(parse_ts(starts_at, "starts_at") + timedelta(minutes=minutes))


def is_minor(minutes: int) -> bool:
    """True for a minor that a power-play goal can end early."""
    if minutes not in PENALTY_MINUTES:
        raise ValidationError(f"penalty minutes must be one of {PENALTY_MINUTES}: {minutes}")
    return minutes in MINOR_MINUTES


def clock_drift_ok(drift_seconds: int) -> bool:
    """True when box-clock drift is inside the two-second limit."""
    return abs(drift_seconds) <= CLOCK_DRIFT_LIMIT_SECONDS


def _validate_serving(store: Store, values: Record) -> None:
    box = store.get("penalty_boxes", int(values["box_id"]))
    if box["status"] != "in_use" and "id" not in values:
        raise ConflictError(f"box {box['code']} is {box['status']}")
    expected = release_due(str(values["starts_at"]), int(values["minutes"]))
    if str(values["release_due_at"]) != expected:
        raise ValidationError(f"release_due_at must be the computed {expected}")


def _validate_release(_store: Store, values: Record) -> None:
    if values["status"] == "released" and not values.get("released_at"):
        raise ValidationError("a released serving must carry released_at")
    if values["status"] == "serving" and values.get("released_at"):
        raise ValidationError("a serving still in the box has no released_at")


BOX_SPEC = spec(
    "penalty_boxes",
    code=text(max_length=20),
    sheet_label=text(max_length=60),
    seats=count(minimum=1, maximum=12, default=DEFAULT_BOX_SEATS),
    status=status("in_use", ("in_use", "closed")),
    unique=("code",),
    transitions={"in_use": ("closed",), "closed": ("in_use",)},
)

SERVING_SPEC = spec(
    "penalty_servings",
    box_id=ref(),
    player_name=text(max_length=80),
    team_name=text(max_length=80),
    offence=text(choices=OFFENCES),
    minutes=count(minimum=1, maximum=60),
    starts_at=stamp(),
    release_due_at=stamp(),
    released_at=stamp(required=False),
    release_reason=text(choices=("", *RELEASE_REASONS), required=False, default=""),
    late_seconds=count(maximum=86_400, default=0),
    status=status("serving", ("serving", "released", "void")),
    transitions={"serving": ("released", "void")},
    validate=_validate_serving,
    before_update=_validate_release,
)

CLOCK_CHECK_SPEC = spec(
    "penalty_clock_checks",
    box_id=ref(),
    checked_at=stamp(),
    drift_seconds=count(minimum=-3_600, maximum=3_600, default=0),
    checker_name=text(max_length=80),
    passed=flag(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

SPECS = {s.table: s for s in (BOX_SPEC, SERVING_SPEC, CLOCK_CHECK_SPEC)}


# -- service layer ---------------------------------------------------
def serve_penalty(
    store: Store,
    box_id: int,
    player_name: str,
    team_name: str,
    offence: str,
    minutes: int,
    starts_at: str,
) -> Record:
    """Seat a player; refuse when the box is already full then."""
    due = release_due(starts_at, minutes)
    with store.transaction():
        box = store.get("penalty_boxes", box_id)
        seated = [
            row
            for row in store.list("penalty_servings", where={"box_id": box_id, "status": "serving"})
            if parse_ts(str(row["starts_at"]))
            <= parse_ts(starts_at)
            < parse_ts(str(row["release_due_at"]))
        ]
        if len(seated) >= int(box["seats"]):
            raise ConflictError(f"box {box['code']} seats {box['seats']} and is full")
        entry = store.create(
            "penalty_servings",
            {
                "box_id": box_id,
                "player_name": player_name,
                "team_name": team_name,
                "offence": offence,
                "minutes": minutes,
                "starts_at": starts_at,
                "release_due_at": due,
            },
        )
    entry["minor"] = is_minor(minutes)
    return entry


def release_player(store: Store, serving_id: int, released_at: str, reason: str) -> Record:
    """Release at an explicit time for a stated, lawful reason."""
    if reason not in RELEASE_REASONS:
        raise ValidationError(f"release reason must be one of {RELEASE_REASONS}: {reason!r}")
    serving = store.get("penalty_servings", serving_id)
    if serving["status"] != "serving":
        raise ConflictError(f"serving #{serving_id} is {serving['status']}")
    released = parse_ts(released_at, "released_at")
    due = parse_ts(str(serving["release_due_at"]))
    if released < parse_ts(str(serving["starts_at"])):
        raise ValidationError("released_at is before the penalty started")
    if released < due and not (reason == "powerplay_goal" and is_minor(int(serving["minutes"]))):
        raise ConflictError(
            f"penalty runs to {serving['release_due_at']}; "
            "only a minor ended by a power-play goal leaves early"
        )
    late = max(0, int((released - due).total_seconds()))
    entry = store.transition(
        "penalty_servings",
        serving_id,
        "released",
        {"released_at": released_at, "release_reason": reason, "late_seconds": late},
    )
    entry["early_seconds"] = max(0, int((due - released).total_seconds()))
    return entry


def record_clock_check(
    store: Store, box_id: int, checked_at: str, drift_seconds: int, checker_name: str
) -> Record:
    """Check the box clock; the verdict derives from the drift."""
    parse_ts(checked_at, "checked_at")
    entry = store.create(
        "penalty_clock_checks",
        {
            "box_id": box_id,
            "checked_at": checked_at,
            "drift_seconds": drift_seconds,
            "passed": 1 if clock_drift_ok(drift_seconds) else 0,
            "checker_name": checker_name,
        },
    )
    entry["drift_limit_seconds"] = CLOCK_DRIFT_LIMIT_SECONDS
    return entry


def seated_now(store: Store, at: datetime) -> list[Record]:
    """Players seated at an explicit instant, earliest due first."""
    rows = [
        row
        for row in store.list(
            "penalty_servings", where={"status": "serving"}, order="release_due_at"
        )
        if parse_ts(str(row["starts_at"])) <= at < parse_ts(str(row["release_due_at"]))
    ]
    for row in rows:
        row["seconds_left"] = int((parse_ts(str(row["release_due_at"])) - at).total_seconds())
    return rows


def penalty_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Servings, releases, lateness, and clock drift over a window."""
    window = ("starts_at", start, end)
    return {
        "servings": store.count_between("penalty_servings", "starts_at", start, end),
        "penalty_minutes": store.sum_between(
            "penalty_servings", "minutes", "starts_at", start, end
        ),
        "by_offence": store.group_counts(
            "penalty_servings", "offence", window=window, choices=OFFENCES
        ),
        "released": store.count_between(
            "penalty_servings", "starts_at", start, end, {"status": "released"}
        ),
        "early_powerplay_releases": store.count_between(
            "penalty_servings",
            "starts_at",
            start,
            end,
            {"status": "released", "release_reason": "powerplay_goal"},
        ),
        "late_seconds_total": store.sum_between(
            "penalty_servings", "late_seconds", "starts_at", start, end
        ),
        "clock_checks": store.count_between("penalty_clock_checks", "checked_at", start, end),
        "clock_checks_failed": store.count_between(
            "penalty_clock_checks", "checked_at", start, end, {"passed": 0}
        ),
        "boxes_in_use": store.count("penalty_boxes", {"status": "in_use"}),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    offences=OFFENCES,
    penalty_minutes=list(PENALTY_MINUTES),
    release_reasons=RELEASE_REASONS,
    clock_drift_limit_seconds=CLOCK_DRIFT_LIMIT_SECONDS,
)
add_box = commands.creator("penalty_boxes", ("code", "sheet_label", "seats"))
list_boxes = commands.lister("penalty_boxes", order="code", filters=("status",))
list_servings = commands.lister(
    "penalty_servings", order="starts_at", filters=("status", "offence", "team_name")
)
close_box = commands.dated_transitioner("penalty_boxes", "closed")
reopen_box = commands.dated_transitioner("penalty_boxes", "in_use")
serve = commands.delegate(
    serve_penalty, "box_id:int", "player_name", "team_name", "offence", "minutes:int", "starts_at"
)
release = commands.delegate(release_player, "id:int", "released_at", "reason")
clock_check = commands.delegate(
    record_clock_check, "box_id:int", "checked_at", "drift_seconds:int=0", "checker_name"
)
seated = commands.delegate(seated_now, "at:date")
summary = commands.delegate(penalty_summary, "window")

COMMANDS = commands.registry(
    "penalty-box",
    ("catalogue", "Offences, lengths, release reasons.", catalogue),
    ("box-add", "Add a penalty box (manager).", add_box),
    ("boxes", "Penalty boxes.", list_boxes),
    ("box-close", "Close a box (manager).", close_box),
    ("box-reopen", "Reopen a box (manager).", reopen_box),
    ("serve", "Seat a player for a penalty.", serve),
    ("release", "Release a player with a reason.", release),
    ("clock-check", "Check the box clock drift.", clock_check),
    ("seated", "Players seated now (manager).", seated),
    ("servings", "Serving register (manager).", list_servings),
    ("summary", "Penalty summary (manager).", summary),
)
