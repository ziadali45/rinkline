"""Service layer for video_review: transactional domain logic.

Constants, pure rules, validators, and specs live in
``video_review_domain``; this module keeps the functions that read
and write through the store, and ``video_review`` re-exports them
beside the CLI registry for existing callers.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store
from rinkline.video_review_domain import (
    CHALLENGE_KINDS,
    DECISIONS,
    EXPORT_PURPOSES,
    camera_fit,
    challenge_lateness_seconds,
    export_deadline,
)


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
        entry = store.add(
            "replay_challenges",
            game_label=game_label,
            team_name=team_name,
            kind=kind,
            play_at=play_at,
            lodged_at=lodged_at,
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
        entry = store.add(
            "replay_camera_checks",
            camera_id=camera_id,
            checked_at=checked_at,
            measured_fps=measured_fps,
            fit=1 if fit else 0,
            checker_name=checker_name,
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
    return store.add(
        "replay_exports",
        challenge_id=challenge_id,
        recipient_name=recipient_name,
        purpose=purpose,
        exported_at=exported_at,
        delete_by_at=export_deadline(exported_at),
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
    w = store.window(start, end)
    return {
        "challenges": w.count("replay_challenges", "lodged_at"),
        "by_kind": w.groups("replay_challenges", "kind", CHALLENGE_KINDS, "lodged_at"),
        "overturned": w.count("replay_challenges", "lodged_at", decision="overturned"),
        "confirmed": w.count("replay_challenges", "lodged_at", decision="confirmed"),
        "camera_checks": w.count("replay_camera_checks", "checked_at"),
        "camera_checks_unfit": w.count("replay_camera_checks", "checked_at", fit=0),
        "exports": w.count("replay_exports", "exported_at"),
        "exports_by_purpose": w.groups("replay_exports", "purpose", EXPORT_PURPOSES, "exported_at"),
        "cameras_in_service": store.count("replay_cameras", {"status": "in_service"}),
    }
