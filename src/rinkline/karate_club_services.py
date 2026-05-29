"""Service layer for karate_club: transactional logic.

Techniques, kata trimming, and specs live in
``karate_club_domain``; this module keeps dojos, karateka,
bouts, scores, kata performances, and gradings, ending a bout
in the transaction that opens the eight-point lead.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.karate_club_domain import (
    GRADES,
    MEMBER_KINDS,
    TECHNIQUES,
    bout_winner,
    cancellation_refund_cents,
    entry_fee_cents,
    grading_fee_cents,
    kata_band,
    kata_total_hundredths,
    lead_decides,
    next_grade,
    technique_points,
)
from rinkline.store import Record, Store


def add_dojo(store: Store, code: str, name: str, tatami_count: int) -> Record:
    """Register a dojo by its tatami count."""
    return store.add("kar_dojos", code=code, name=name, tatami_count=tatami_count)


def add_karateka(store: Store, code: str, name: str, email: str, grade: str) -> Record:
    """Register a karateka at a stated grade."""
    if grade not in GRADES:
        raise ValidationError(f"grade must be one of {', '.join(GRADES)}")
    return store.add("kar_karateka", code=code, name=name, email=email, grade=grade)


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
            dojo_id=dojo_id,
            aka_id=aka_id,
            ao_id=ao_id,
            starts_at=starts_at,
            member_kind=member_kind,
            fee_cents=entry_fee_cents(member_kind),
        )


def start_bout(store: Store, bout_id: int) -> Record:
    """Bow in and fight."""
    with store.transaction():
        bout = store.get("kar_bouts", bout_id)
        if bout["status"] != "scheduled":
            raise ConflictError(f"bout #{bout_id} is {bout['status']}")
        return store.transition("kar_bouts", bout_id, "fighting")


def _bout_points(store: Store, bout: Record) -> tuple[int, int]:
    """Each corner's points, summed in SQL from the score rows."""
    aka = store.sum_field(
        "kar_scores",
        "points",
        {"bout_id": int(bout["id"]), "karateka_id": int(bout["aka_id"]), "status": "recorded"},
    )
    ao = store.sum_field(
        "kar_scores",
        "points",
        {"bout_id": int(bout["id"]), "karateka_id": int(bout["ao_id"]), "status": "recorded"},
    )
    return aka, ao


def record_score(store: Store, bout_id: int, karateka_id: int, kind: str, scored_at: str) -> Record:
    """Record a technique; an eight-point lead ends the bout.

    The first scorer takes senshu while the bout is still
    scoreless, and the lead check runs on SQL-summed points in
    the same transaction that writes the score.
    """
    parse_ts(scored_at, "scored_at")
    if kind not in TECHNIQUES:
        raise ValidationError(f"kind must be one of {', '.join(TECHNIQUES)}")
    with store.transaction():
        bout = store.get("kar_bouts", bout_id)
        row = store.add(
            "kar_scores",
            bout_id=bout_id,
            karateka_id=karateka_id,
            scored_at=scored_at,
            kind=kind,
            points=technique_points(kind),
        )
        aka_points, ao_points = _bout_points(store, bout)
        senshu_id = int(bout["senshu_id"]) or karateka_id
        closed = lead_decides(aka_points, ao_points)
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
        verdict = bout_winner(aka_points, ao_points, senshu)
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
        refund = cancellation_refund_cents(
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
    total = kata_total_hundredths(technical_scores, athletic_scores)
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
        to_grade = next_grade(from_grade)
        row = store.add(
            "kar_gradings",
            karateka_id=karateka_id,
            graded_at=graded_at,
            from_grade=from_grade,
            to_grade=to_grade,
            passed=passed,
            fee_cents=grading_fee_cents(to_grade),
        )
        if passed:
            store.patch("kar_karateka", karateka_id, grade=to_grade)
    row["grade_now"] = to_grade if passed else from_grade
    return row


def karateka_position(store: Store, karateka_id: int) -> Record:
    """One karateka's bouts, kata best, and gradings, in SQL."""
    fighter = store.get("kar_karateka", karateka_id)
    kata_ranked = store.list(
        "kar_kata",
        where={"karateka_id": karateka_id, "status": "recorded"},
        order="total_hundredths",
        descending=True,
        limit=1,
    )
    return {
        "karateka": fighter,
        "bouts_finished": store.count("kar_bouts", {"aka_id": karateka_id, "status": "finished"})
        + store.count("kar_bouts", {"ao_id": karateka_id, "status": "finished"}),
        "wins": store.count("kar_bouts", {"winner_id": karateka_id, "status": "finished"}),
        "points_scored": store.sum_field(
            "kar_scores", "points", {"karateka_id": karateka_id, "status": "recorded"}
        ),
        "kata_performances": store.count(
            "kar_kata", {"karateka_id": karateka_id, "status": "recorded"}
        ),
        "best_kata_hundredths": int(kata_ranked[0]["total_hundredths"]) if kata_ranked else 0,
        "gradings_passed": store.count(
            "kar_gradings", {"karateka_id": karateka_id, "passed": 1, "status": "recorded"}
        ),
    }


def bout_position(store: Store, bout_id: int) -> Record:
    """One bout's points and senshu holder, summed in SQL."""
    bout = store.get("kar_bouts", bout_id)
    aka_points, ao_points = _bout_points(store, bout)
    return {
        "bout": bout,
        "aka_points": aka_points,
        "ao_points": ao_points,
        "senshu_id": int(bout["senshu_id"]),
        "scores": store.count("kar_scores", {"bout_id": bout_id, "status": "recorded"}),
        "scores_by_kind": store.group_counts(
            "kar_scores", "kind", {"bout_id": bout_id, "status": "recorded"}, choices=TECHNIQUES
        ),
    }


def karate_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Dojos, karateka, bouts, scores, kata, and gradings in a window."""
    window = store.window(start, end)
    return {
        "dojos_in_service": store.count("kar_dojos", {"status": "in_service"}),
        "karateka_by_grade": store.group_counts("kar_karateka", "grade", choices=GRADES),
        "bouts": window.count("kar_bouts", "starts_at"),
        "bouts_finished": store.count("kar_bouts", {"status": "finished"}),
        "scores_by_kind": store.group_counts("kar_scores", "kind", choices=TECHNIQUES),
        "kata": window.count("kar_kata", "performed_at"),
        "kata_points_hundredths": store.sum_field(
            "kar_kata", "total_hundredths", {"status": "recorded"}
        ),
        "gradings_passed": store.count("kar_gradings", {"passed": 1, "status": "recorded"}),
        "fees_cents": store.sum_field(
            "kar_bouts", "fee_cents", {"status": ("scheduled", "fighting", "finished")}
        ),
        "member_kinds": list(MEMBER_KINDS),
    }


def dojo_position(store: Store, dojo_id: int) -> Record:
    """One dojo's bouts, points, and fees, aggregated in SQL."""
    dojo = store.get("kar_dojos", dojo_id)
    bout_ids = tuple(int(row["id"]) for row in store.list("kar_bouts", where={"dojo_id": dojo_id}))
    return {
        "dojo": dojo,
        "bouts": store.count("kar_bouts", {"dojo_id": dojo_id}),
        "bouts_finished": store.count("kar_bouts", {"dojo_id": dojo_id, "status": "finished"}),
        "points_scored": store.sum_field(
            "kar_scores", "points", {"bout_id": bout_ids, "status": "recorded"}
        )
        if bout_ids
        else 0,
        "fees_cents": store.sum_field(
            "kar_bouts",
            "fee_cents",
            {"dojo_id": dojo_id, "status": ("scheduled", "fighting", "finished")},
        ),
    }


def grade_position(store: Store, grade: str) -> Record:
    """One grade: holders, kata best and band, gradings passed."""
    if grade not in GRADES:
        raise ValidationError(f"grade must be one of {', '.join(GRADES)}")
    holder_ids = tuple(int(row["id"]) for row in store.list("kar_karateka", where={"grade": grade}))
    ranked = (
        store.list(
            "kar_kata",
            where={"karateka_id": holder_ids, "status": "recorded"},
            order="total_hundredths",
            descending=True,
            limit=1,
        )
        if holder_ids
        else []
    )
    best = int(ranked[0]["total_hundredths"]) if ranked else 0
    return {
        "grade": grade,
        "holders": len(holder_ids),
        "holders_active": store.count("kar_karateka", {"grade": grade, "status": "active"}),
        "best_kata_hundredths": best,
        "best_kata_band": kata_band(best),
        "gradings_passed_to_grade": store.count(
            "kar_gradings", {"to_grade": grade, "passed": 1, "status": "recorded"}
        ),
    }


def technique_position(store: Store, kind: str) -> Record:
    """One technique: scores, points, and share of all scoring."""
    if kind not in TECHNIQUES:
        raise ValidationError(f"kind must be one of {', '.join(TECHNIQUES)}")
    where = {"kind": kind, "status": "recorded"}
    scores = store.count("kar_scores", where)
    total_scores = store.count("kar_scores", {"status": "recorded"})
    return {
        "kind": kind,
        "points_each": technique_points(kind),
        "scores": scores,
        "points": store.sum_field("kar_scores", "points", where),
        "share_bp": scores * 10_000 // total_scores if total_scores else 0,
    }
