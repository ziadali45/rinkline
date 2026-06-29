"""Bout and grading services for the karate club.

Kumite lifecycle, point recording, kata and grading
records, positions, and the summary live here; registering
mats, karateka, and kit stays in services, which re-exports
these names for existing callers.
"""

from __future__ import annotations

from rinkline import karate_club_domain as domain
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.karate_club_positions import _bout_points
from rinkline.karate_club_positions import bout_position as bout_position
from rinkline.karate_club_positions import dojo_position as dojo_position
from rinkline.karate_club_positions import grade_position as grade_position
from rinkline.karate_club_positions import karate_summary as karate_summary
from rinkline.karate_club_positions import karateka_position as karateka_position
from rinkline.karate_club_positions import technique_position as technique_position
from rinkline.store import Record, Store


def schedule_bout(
    store: Store,
    dojo_id: int,
    aka_id: int,
    ao_id: int,
    starts_at: str,
    member_kind: str,
) -> Record:
    """Match aka against ao in a dojo at the exact fee."""
    parse_ts(starts_at, "starts_at")
    with store.transaction():
        return store.add(
            "kar_bouts",
            member_kind=member_kind,
            dojo_id=dojo_id,
            aka_id=aka_id,
            ao_id=ao_id,
            fee_cents=domain.entry_fee_cents(member_kind),
            starts_at=starts_at,
        )


def start_bout(store: Store, bout_id: int) -> Record:
    """Bow in and fight."""
    with store.transaction():
        bout = store.get("kar_bouts", bout_id)
        if bout["status"] != "scheduled":
            raise ConflictError(f"bout #{bout_id} is {bout['status']}")
        return store.transition("kar_bouts", bout_id, "fighting")


def finish_bout(store: Store, bout_id: int) -> Record:
    """Call time: higher score wins, senshu breaks a level bout."""
    with store.transaction():
        bout = store.get("kar_bouts", bout_id)
        if bout["status"] != "fighting":
            raise ConflictError(f"bout #{bout_id} is {bout['status']}")
        aka_points, ao_points = _bout_points(store, bout)
        senshu = ""
        if int(bout["senshu_id"]) == int(bout["aka_id"]):
            senshu = "aka"
        elif int(bout["senshu_id"]) == int(bout["ao_id"]):
            senshu = "ao"
        verdict = domain.bout_winner(aka_points, ao_points, senshu)
        winner_id = 0
        if verdict == "aka":
            winner_id = int(bout["aka_id"])
        elif verdict == "ao":
            winner_id = int(bout["ao_id"])
        return store.transition(
            "kar_bouts",
            bout_id,
            "finished",
            {"aka_points": aka_points, "ao_points": ao_points, "winner_id": winner_id},
        )


def cancel_bout(store: Store, bout_id: int, cancelled_at: str) -> Record:
    """Cancel a bout before it starts, refunding by notice."""
    parse_ts(cancelled_at, "cancelled_at")
    with store.transaction():
        bout = store.get("kar_bouts", bout_id)
        if bout["status"] != "scheduled":
            raise ConflictError(f"bout #{bout_id} is {bout['status']}")
        refund = domain.cancellation_refund_cents(
            int(bout["fee_cents"]), str(bout["starts_at"]), cancelled_at
        )
        return store.transition("kar_bouts", bout_id, "cancelled", {"refund_cents": refund})


def record_kata(
    store: Store,
    karateka_id: int,
    technical_scores: str,
    athletic_scores: str,
    performed_at: str,
) -> Record:
    """Record a kata with its trimmed, weighted total."""
    parse_ts(performed_at, "performed_at")
    total = domain.kata_total_hundredths(technical_scores, athletic_scores)
    with store.transaction():
        return store.add(
            "kar_kata",
            karateka_id=karateka_id,
            performed_at=performed_at,
            technical_scores=technical_scores,
            athletic_scores=athletic_scores,
            total_hundredths=total,
        )


def record_grading(store: Store, karateka_id: int, passed: int, graded_at: str) -> Record:
    """Grade a karateka one rung up; passing moves the register.

    The grading row and the karateka's new grade land together,
    so the register can never show a grade nobody awarded or
    hide one that was passed on the day.
    """
    parse_ts(graded_at, "graded_at")
    if passed not in (0, 1):
        raise ValidationError("passed must be 0 or 1")
    with store.transaction():
        fighter = store.get("kar_karateka", karateka_id)
        if fighter["status"] != "active":
            raise ConflictError(f"karateka {fighter['code']} is {fighter['status']}")
        from_grade = str(fighter["grade"])
        to_grade = domain.next_grade(from_grade)
        row = store.add(
            "kar_gradings",
            karateka_id=karateka_id,
            graded_at=graded_at,
            from_grade=from_grade,
            to_grade=to_grade,
            passed=passed,
            fee_cents=domain.grading_fee_cents(to_grade),
        )
        if passed:
            store.patch("kar_karateka", karateka_id, grade=to_grade)
    row["grade_now"] = to_grade if passed else from_grade
    return row


def record_score(store: Store, bout_id: int, karateka_id: int, kind: str, scored_at: str) -> Record:
    """Record a technique; an eight-point lead ends the bout.

    The first scorer takes senshu while the bout is still
    scoreless, and the lead check runs on SQL-summed points in
    the same transaction that writes the score.
    """
    parse_ts(scored_at, "scored_at")
    if kind not in domain.TECHNIQUES:
        raise ValidationError(f"kind must be one of {', '.join(domain.TECHNIQUES)}")
    with store.transaction():
        bout = store.get("kar_bouts", bout_id)
        row = store.add(
            "kar_scores",
            bout_id=bout_id,
            karateka_id=karateka_id,
            scored_at=scored_at,
            kind=kind,
            points=domain.technique_points(kind),
        )
        aka_points, ao_points = _bout_points(store, bout)
        senshu_id = int(bout["senshu_id"]) or karateka_id
        closed = domain.lead_decides(aka_points, ao_points)
        changes = {
            "aka_points": aka_points,
            "ao_points": ao_points,
            "senshu_id": senshu_id,
        }
        winner_id = 0
        if closed:
            winner_id = int(bout["aka_id"]) if aka_points > ao_points else int(bout["ao_id"])
            store.transition("kar_bouts", bout_id, "finished", {**changes, "winner_id": winner_id})
        else:
            store.patch("kar_bouts", bout_id, **changes)
    row["aka_points"] = aka_points
    row["ao_points"] = ao_points
    row["senshu_id"] = senshu_id
    row["bout_closed"] = 1 if closed else 0
    row["winner_id"] = winner_id
    return row
