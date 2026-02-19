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

from rinkline import commands
from rinkline.video_review_domain import (
    CAMERA_ANGLES,
    CAMERA_SPEC,
    CHALLENGE_KINDS,
    CHALLENGE_SPEC,
    CHALLENGE_WINDOW_SECONDS,
    CHECK_SPEC,
    DECISIONS,
    EXPORT_PURPOSES,
    EXPORT_RETENTION_DAYS,
    EXPORT_SPEC,
    GOAL_LINE_MIN_FPS,
    OVERTURN_MIN_ANGLES,
    SPECS,
    camera_fit,
    challenge_lateness_seconds,
    export_deadline,
)
from rinkline.video_review_services import (
    decide_challenge,
    export_clip,
    exports_due_deletion,
    lodge_challenge,
    record_camera_check,
    replay_summary,
)

__all__ = [
    "CAMERA_ANGLES",
    "CAMERA_SPEC",
    "CHALLENGE_KINDS",
    "CHALLENGE_SPEC",
    "CHALLENGE_WINDOW_SECONDS",
    "CHECK_SPEC",
    "COMMANDS",
    "DECISIONS",
    "EXPORT_PURPOSES",
    "EXPORT_RETENTION_DAYS",
    "EXPORT_SPEC",
    "GOAL_LINE_MIN_FPS",
    "OVERTURN_MIN_ANGLES",
    "SPECS",
    "camera_fit",
    "challenge_lateness_seconds",
    "decide_challenge",
    "export_clip",
    "export_deadline",
    "exports_due_deletion",
    "lodge_challenge",
    "record_camera_check",
    "replay_summary",
]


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
