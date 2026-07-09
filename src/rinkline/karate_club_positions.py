"""Positions for karate_club: standings and summaries.

Split from ``karate_club_reports`` at the read seam so the
transactional services read apart from the bound SQL
aggregates; ``karate_club_reports`` re-exports every name here.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import karate_club_domain as domain
from rinkline.errors import ValidationError
from rinkline.store import Record, Store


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
            "kar_scores",
            "kind",
            {"bout_id": bout_id, "status": "recorded"},
            choices=domain.TECHNIQUES,
        ),
    }


def karate_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Dojos, karateka, bouts, scores, kata, and gradings in a window."""
    window = store.window(start, end)
    return {
        "dojos_in_service": store.count("kar_dojos", {"status": "in_service"}),
        "karateka_by_grade": store.group_counts("kar_karateka", "grade", choices=domain.GRADES),
        "bouts": window.count("kar_bouts", "starts_at"),
        "bouts_finished": store.count("kar_bouts", {"status": "finished"}),
        "scores_by_kind": store.group_counts("kar_scores", "kind", choices=domain.TECHNIQUES),
        "kata": window.count("kar_kata", "performed_at"),
        "kata_points_hundredths": store.sum_field(
            "kar_kata", "total_hundredths", {"status": "recorded"}
        ),
        "gradings_passed": store.count("kar_gradings", {"passed": 1, "status": "recorded"}),
        "fees_cents": store.sum_field(
            "kar_bouts", "fee_cents", {"status": ("scheduled", "fighting", "finished")}
        ),
        "member_kinds": list(domain.MEMBER_KINDS),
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
    if grade not in domain.GRADES:
        raise ValidationError(f"grade must be one of {', '.join(domain.GRADES)}")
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
        "best_kata_band": domain.kata_band(best),
        "gradings_passed_to_grade": store.count(
            "kar_gradings", {"to_grade": grade, "passed": 1, "status": "recorded"}
        ),
    }


def technique_position(store: Store, kind: str) -> Record:
    """One technique: scores, points, and share of all scoring."""
    if kind not in domain.TECHNIQUES:
        raise ValidationError(f"kind must be one of {', '.join(domain.TECHNIQUES)}")
    where = {"kind": kind, "status": "recorded"}
    scores = store.count("kar_scores", where)
    total_scores = store.count("kar_scores", {"status": "recorded"})
    return {
        "kind": kind,
        "points_each": domain.technique_points(kind),
        "scores": scores,
        "points": store.sum_field("kar_scores", "points", where),
        "share_bp": scores * 10_000 // total_scores if total_scores else 0,
    }
