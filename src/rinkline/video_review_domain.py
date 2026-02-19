"""Domain layer for video_review.

Constants and rules: challenge timing rules, decision validators, and specs.

Split from ``video_review`` so the declarative half reads separately
from the service and CLI half; ``video_review`` re-exports these
names so existing callers keep importing from one place.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Record, Store, count, flag, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, recorded_spec, specs_of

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
    transitions=SERVICE_TRANSITIONS,
)

CHALLENGE_SPEC = spec(
    "replay_challenges",
    game_label=text(max_length=80),
    team_name=text(max_length=80),
    kind=text(choices=CHALLENGE_KINDS),
    play_at=stamp(),
    lodged_at=stamp(),
    decision=text(choices=("", *DECISIONS), required=False, default=""),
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

CHECK_SPEC = recorded_spec(
    "replay_camera_checks",
    camera_id=ref(),
    checked_at=stamp(),
    measured_fps=count(minimum=1, maximum=1_000),
    fit=flag(),
    checker_name=text(max_length=80),
)

SPECS = specs_of(CAMERA_SPEC, CHALLENGE_SPEC, EXPORT_SPEC, CHECK_SPEC)
