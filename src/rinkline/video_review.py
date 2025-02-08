"""Video review: replay cameras, challenges, and clip exports.

Rules unique to this slice:
- A challenge must be lodged inside ninety seconds of the play;
  later is refused with the exact lateness, because a bench that
  waits for the crowd replay is not challenging, it is shopping.
  Each team gets one failed challenge per game: a second
  challenge from a team whose first was upheld against them in
  the same game is refused.
- A decision overturns the call only with at least two camera
  angles recorded as evidence; one angle can confirm, never
  overturn. The decision, angles, and deciding official are
  recorded together, and a decided challenge cannot be decided
  again.
- Cameras are checked for frame rate and angle before a game; a
  camera below 50 fps is flagged unfit for goal-line review,
  where a puck crosses in fewer frames than the check interval.
- Clip exports name a recipient and a purpose and carry a
  fourteen-day retention deadline; exports past it are listed
  for deletion. Recipient names make the export register and the
  summary manager-only; cameras and the catalogue are
  viewer-safe, challenges need an operator, decisions a manager.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, flag, ref, spec, stamp, status, text

CAMERA_ANGLES = ("goal_line", "overhead", "bench", "blue_line", "centre_ice", "penalty_box")
CHALLENGE_KINDS = ("goal", "offside", "icing", "penalty", "goalie_interference")
DECISIONS = ("confirmed", "overturned", "inconclusive")
EXPORT_PURPOSES = ("league_review", "coaching", "discipline", "broadcast", "insurance")
CHALLENGE_WINDOW_SECONDS = 90
OVERTURN_MIN_ANGLES = 2
GOAL_LINE_MIN_FPS = 50
EXPORT_RETENTION_DAYS = 14


def challenge_lateness_seconds(play_at: str, lodged_at: str) -> int:
    """Seconds past the window; zero or negative means in time."""
    elapsed = (parse_ts(lodged_at, "lodged_at") - parse_ts(play_at, "play_at")).total_seconds()
    if elapsed < 0:
        raise ValidationError("lodged_at is before the play")
    return int(elapsed) - CHALLENGE_WINDOW_SECONDS


def camera_fit(angle: str, fps: int) -> bool:
    """True when a camera can do the job its angle promises."""
    if angle not in CAMERA_ANGLES:
        raise ValidationError(f"angle must be one of {CAMERA_ANGLES}: {angle!r}")
    if fps < 1:
        raise ValidationError("fps must be at least 1")
    return fps >= GOAL_LINE_MIN_FPS if angle == "goal_line" else fps >= 25


def export_deadline(exported_at: str) -> str:
    """Retention deadline fourteen days after export, exact."""
    return format_ts(parse_ts(exported_at, "exported_at") + timedelta(days=EXPORT_RETENTION_DAYS))


def _validate_decision(_store: Store, values: Record) -> None:
    if values["status"] == "decided":
        if values.get("decision") not in DECISIONS:
            raise ValidationError("a decided challenge must carry a decision")
        if values["decision"] == "overturned" and int(values["evidence_angles"]) < (
            OVERTURN_MIN_ANGLES
        ):
            raise ValidationError(
                f"overturning needs at least {OVERTURN_MIN_ANGLES} evidence angles"
            )


CAMERA_SPEC = spec(
    "replay_cameras",
    code=text(max_length=20),
    angle=text(choices=CAMERA_ANGLES),
    fps=count(minimum=1, maximum=1_000),
    installed_at=stamp(),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions={
        "in_service": ("out_of_service", "retired"),
        "out_of_service": ("in_service", "retired"),
    },
)

CHALLENGE_SPEC = spec(
    "replay_challenges",
    game_label=text(max_length=80),
    team_name=text(max_length=80),
    kind=text(choices=CHALLENGE_KINDS),
    play_at=stamp(),
    lodged_at=stamp(),
    decision=text(choices=DECISIONS, required=False, default=""),
    evidence_angles=count(maximum=12, default=0),
    decided_by=text(max_length=80, required=False, default=""),
    decided_at=stamp(required=False),
    status=status("lodged", ("lodged", "decided", "withdrawn")),
    transitions={"lodged": ("decided", "withdrawn")},
    before_update=_validate_decision,
)

EXPORT_SPEC = spec(
    "replay_exports",
    challenge_id=ref(),
    recipient_name=text(max_length=80),
    purpose=text(choices=EXPORT_PURPOSES),
    exported_at=stamp(),
    delete_by_at=stamp(),
    deleted_at=stamp(required=False),
    status=status("exported", ("exported", "deleted")),
    transitions={"exported": ("deleted",)},
)

CHECK_SPEC = spec(
    "replay_camera_checks",
    camera_id=ref(),
    checked_at=stamp(),
    measured_fps=count(minimum=1, maximum=1_000),
    fit=flag(),
    checker_name=text(max_length=80),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

SPECS = {s.table: s for s in (CAMERA_SPEC, CHALLENGE_SPEC, EXPORT_SPEC, CHECK_SPEC)}


# -- service layer ---------------------------------------------------
def lodge_challenge(
    store: Store, game_label: str, team_name: str, kind: str, play_at: str, lodged_at: str
) -> Record:
    """Lodge inside the window; one failed challenge per game."""
    late = challenge_lateness_seconds(play_at, lodged_at)
    if late > 0:
        raise ConflictError(f"challenge is {late} seconds past the window")
    with store.transaction():
        prior = store.list(
            "replay_challenges",
            where={"game_label": game_label, "team_name": team_name, "status": "decided"},
        )
        if any(row["decision"] in ("confirmed", "inconclusive") for row in prior):
            raise ConflictError(f"{team_name} already used its challenge in {game_label}")
        entry = store.create(
            "replay_challenges",
            {
                "game_label": game_label,
                "team_name": team_name,
                "kind": kind,
                "play_at": play_at,
                "lodged_at": lodged_at,
            },
        )
    entry["seconds_to_spare"] = -late
    return entry


def decide_challenge(
    store: Store,
    challenge_id: int,
    decision: str,
    evidence_angles: int,
    decided_by: str,
    decided_at: str,
) -> Record:
    """Decide once, with the evidence the decision demands."""
    if decision not in DECISIONS:
        raise ValidationError(f"decision must be one of {DECISIONS}: {decision!r}")
    parse_ts(decided_at, "decided_at")
    challenge = store.get("replay_challenges", challenge_id)
    if challenge["status"] != "lodged":
        raise ConflictError(f"challenge #{challenge_id} is {challenge['status']}")
    if parse_ts(decided_at) < parse_ts(str(challenge["lodged_at"])):
        raise ValidationError("decided_at is before the challenge was lodged")
    return store.transition(
        "replay_challenges",
        challenge_id,
        "decided",
        {
            "decision": decision,
            "evidence_angles": evidence_angles,
            "decided_by": decided_by,
            "decided_at": decided_at,
        },
    )


def record_camera_check(
    store: Store, camera_id: int, checked_at: str, measured_fps: int, checker_name: str
) -> Record:
    """Check a camera; an unfit one leaves service at once."""
    parse_ts(checked_at, "checked_at")
    with store.transaction():
        camera = store.get("replay_cameras", camera_id)
        fit = camera_fit(str(camera["angle"]), measured_fps)
        entry = store.create(
            "replay_camera_checks",
            {
                "camera_id": camera_id,
                "checked_at": checked_at,
                "measured_fps": measured_fps,
                "fit": 1 if fit else 0,
                "checker_name": checker_name,
            },
        )
        if not fit and camera["status"] == "in_service":
            store.transition("replay_cameras", camera_id, "out_of_service")
        elif fit and camera["status"] == "out_of_service":
            store.transition("replay_cameras", camera_id, "in_service")
    entry["camera_status"] = store.get("replay_cameras", camera_id)["status"]
    return entry


def export_clip(
    store: Store, challenge_id: int, recipient_name: str, purpose: str, exported_at: str
) -> Record:
    """Export a decided challenge clip with a retention deadline."""
    challenge = store.get("replay_challenges", challenge_id)
    if challenge["status"] != "decided":
        raise ConflictError(f"challenge #{challenge_id} is {challenge['status']}, not decided")
    return store.create(
        "replay_exports",
        {
            "challenge_id": challenge_id,
            "recipient_name": recipient_name,
            "purpose": purpose,
            "exported_at": exported_at,
            "delete_by_at": export_deadline(exported_at),
        },
    )


def exports_due_deletion(store: Store, at: datetime) -> list[Record]:
    """Exports past retention at an explicit instant, oldest first."""
    rows = [
        row
        for row in store.list("replay_exports", where={"status": "exported"}, order="delete_by_at")
        if parse_ts(str(row["delete_by_at"])) <= at
    ]
    for row in rows:
        row["days_overdue"] = (at - parse_ts(str(row["delete_by_at"]))).days
    return rows


def replay_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Challenges, decisions, camera fitness, and exports."""
    return {
        "challenges": store.count_between("replay_challenges", "lodged_at", start, end),
        "by_kind": store.group_counts(
            "replay_challenges",
            "kind",
            window=("lodged_at", start, end),
            choices=CHALLENGE_KINDS,
        ),
        "overturned": store.count_between(
            "replay_challenges", "lodged_at", start, end, {"decision": "overturned"}
        ),
        "confirmed": store.count_between(
            "replay_challenges", "lodged_at", start, end, {"decision": "confirmed"}
        ),
        "camera_checks": store.count_between("replay_camera_checks", "checked_at", start, end),
        "camera_checks_unfit": store.count_between(
            "replay_camera_checks", "checked_at", start, end, {"fit": 0}
        ),
        "exports": store.count_between("replay_exports", "exported_at", start, end),
        "exports_by_purpose": store.group_counts(
            "replay_exports",
            "purpose",
            window=("exported_at", start, end),
            choices=EXPORT_PURPOSES,
        ),
        "cameras_in_service": store.count("replay_cameras", {"status": "in_service"}),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    camera_angles=CAMERA_ANGLES,
    challenge_kinds=CHALLENGE_KINDS,
    decisions=DECISIONS,
    export_purposes=EXPORT_PURPOSES,
    challenge_window_seconds=CHALLENGE_WINDOW_SECONDS,
    overturn_min_angles=OVERTURN_MIN_ANGLES,
)
add_camera = commands.creator("replay_cameras", ("code", "angle", "fps", "installed_at"))
list_cameras = commands.lister("replay_cameras", order="code", filters=("angle", "status"))
list_exports = commands.lister("replay_exports", order="exported_at", filters=("status", "purpose"))
delete_export = commands.dated_transitioner(
    "replay_exports", "deleted", date_key="deleted_at", stamp_field="deleted_at"
)
lodge = commands.delegate(
    lodge_challenge, "game_label", "team_name", "kind", "play_at", "lodged_at"
)
decide = commands.delegate(
    decide_challenge, "id:int", "decision", "evidence_angles:int", "decided_by", "decided_at"
)
camera_check = commands.delegate(
    record_camera_check, "camera_id:int", "checked_at", "measured_fps:int", "checker_name"
)
export = commands.delegate(
    export_clip, "challenge_id:int", "recipient_name", "purpose", "exported_at"
)
due_deletion = commands.delegate(exports_due_deletion, "at:date")
summary = commands.delegate(replay_summary, "window")

COMMANDS = commands.registry(
    "replay",
    ("catalogue", "Angles, kinds, windows.", catalogue),
    ("camera-add", "Add a replay camera (manager).", add_camera),
    ("cameras", "Replay cameras.", list_cameras),
    ("camera-check", "Check camera frame rate.", camera_check),
    ("challenge", "Lodge a challenge in the window.", lodge),
    ("decide", "Decide a challenge (manager).", decide),
    ("export", "Export a clip (manager).", export),
    ("exports", "Export register (manager).", list_exports),
    ("export-delete", "Delete an export (manager).", delete_export),
    ("due-deletion", "Exports past retention (manager).", due_deletion),
    ("summary", "Replay summary (manager).", summary),
)
