"""Positions for boxing_club: standings and summaries.

Split from ``boxing_club_reports`` at the read seam so the
transactional services read apart from the bound SQL
aggregates; ``boxing_club_reports`` re-exports every name here.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import boxing_club_domain as domain
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Record, Store


def _card_totals(store: Store, bout_id: int) -> tuple[int, int, int]:
    """Summed red and blue cards and knockdowns, aggregated in SQL."""
    where = {"bout_id": bout_id, "status": "recorded"}
    red_total = store.sum_field("box_rounds", "red_points", where)
    blue_total = store.sum_field("box_rounds", "blue_points", where)
    knockdowns = store.sum_field("box_rounds", "red_knockdowns", where) + store.sum_field(
        "box_rounds", "blue_knockdowns", where
    )
    return red_total, blue_total, knockdowns


def boxer_position(store: Store, boxer_id: int) -> Record:
    """One boxer's record across both corners, counted in SQL."""
    boxer = store.get("box_boxers", boxer_id)
    return {
        "boxer": boxer,
        "bouts_finished": store.count("box_bouts", {"red_id": boxer_id, "status": "finished"})
        + store.count("box_bouts", {"blue_id": boxer_id, "status": "finished"}),
        "wins": store.count("box_bouts", {"winner_id": boxer_id, "status": "finished"}),
        "stoppage_wins": store.count(
            "box_bouts",
            {"winner_id": boxer_id, "status": "finished", "method": domain.STOPPAGE_METHODS},
        ),
        "draws": store.count("box_bouts", {"red_id": boxer_id, "method": "draw"})
        + store.count("box_bouts", {"blue_id": boxer_id, "method": "draw"}),
        "medicals": store.count("box_medicals", {"boxer_id": boxer_id, "status": "recorded"}),
    }


def bout_position(store: Store, bout_id: int) -> Record:
    """One bout's card so far, summed in SQL."""
    bout = store.get("box_bouts", bout_id)
    red_total, blue_total, knockdowns = _card_totals(store, bout_id)
    return {
        "bout": bout,
        "rounds_scored": store.count("box_rounds", {"bout_id": bout_id, "status": "recorded"}),
        "red_total": red_total,
        "blue_total": blue_total,
        "knockdowns": knockdowns,
        "leader": domain.decision_winner(red_total, blue_total),
    }


def boxing_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Rings, boxers, bouts, rounds, and fees in a window."""
    window = store.window(start, end)
    return {
        "rings_in_service": store.count("box_rings", {"status": "in_service"}),
        "boxers_by_class": store.group_counts(
            "box_boxers", "weight_class", choices=domain.CLASS_LABELS
        ),
        "gloves_by_ounces": store.group_counts("box_gloves", "weight_ounces"),
        "bouts": window.count("box_bouts", "starts_at"),
        "bouts_finished": store.count("box_bouts", {"status": "finished"}),
        "draws": store.count("box_bouts", {"method": "draw"}),
        "rounds": window.count("box_rounds", "scored_at"),
        "knockdowns": store.sum_field("box_rounds", "red_knockdowns", {"status": "recorded"})
        + store.sum_field("box_rounds", "blue_knockdowns", {"status": "recorded"}),
        "fees_cents": store.sum_field(
            "box_bouts", "fee_cents", {"status": ("scheduled", "boxing", "finished")}
        ),
        "member_kinds": list(domain.MEMBER_KINDS),
    }


def class_position(store: Store, weight_class_label: str) -> Record:
    """One weight class: boxers, finished bouts, and title records.

    Boxers in the class are the bounded parent set; wins and
    finished bouts are counted in SQL per boxer, never by
    loading the whole bout register to filter in Python.
    """
    if weight_class_label not in domain.CLASS_LABELS:
        raise ValidationError(f"class must be one of {', '.join(domain.CLASS_LABELS)}")
    boxers = store.list("box_boxers", where={"weight_class": weight_class_label})
    eligible = 0
    wins = 0
    for boxer in boxers:
        position = boxer_position(store, int(boxer["id"]))
        wins += int(position["wins"])
        if domain.title_eligible(int(position["wins"]), int(position["bouts_finished"])):
            eligible += 1
    return {
        "weight_class": weight_class_label,
        "boxers": len(boxers),
        "boxers_active": store.count(
            "box_boxers", {"weight_class": weight_class_label, "status": "active"}
        ),
        "wins": wins,
        "title_eligible": eligible,
    }


def ring_position(store: Store, ring_id: int) -> Record:
    """One ring's bouts, rounds, knockdowns, and fees, in SQL."""
    ring = store.get("box_rings", ring_id)
    bout_ids = tuple(int(row["id"]) for row in store.list("box_bouts", where={"ring_id": ring_id}))
    rounds = (
        store.list("box_rounds", where={"bout_id": bout_ids, "status": "recorded"}, order="id")
        if bout_ids
        else []
    )
    red_rounds, blue_rounds = domain.rounds_won(
        tuple(int(row["red_points"]) for row in rounds),
        tuple(int(row["blue_points"]) for row in rounds),
    )
    return {
        "ring": ring,
        "bouts": store.count("box_bouts", {"ring_id": ring_id}),
        "bouts_finished": store.count("box_bouts", {"ring_id": ring_id, "status": "finished"}),
        "rounds": len(rounds),
        "red_rounds_won": red_rounds,
        "blue_rounds_won": blue_rounds,
        "fees_cents": store.sum_field(
            "box_bouts",
            "fee_cents",
            {"ring_id": ring_id, "status": ("scheduled", "boxing", "finished")},
        ),
    }


def medical_position(store: Store, boxer_id: int) -> Record:
    """A boxer's latest medical and whether it clears them now.

    Only the newest recorded medical is loaded, ordered in
    SQL; the suspension end is stated as a date the desk can
    compare against a proposed first bell.
    """
    boxer = store.get("box_boxers", boxer_id)
    medical = domain.latest_medical(store, boxer_id)
    if medical is None:
        return {"boxer": boxer, "medicals": 0, "cleared": 0, "suspension_ends_at": ""}
    ends = parse_ts(str(medical["checked_at"]), "checked_at") + timedelta(
        days=int(medical["suspension_days"])
    )
    return {
        "boxer": boxer,
        "medicals": store.count("box_medicals", {"boxer_id": boxer_id, "status": "recorded"}),
        "cleared": int(medical["cleared"]),
        "checked_at": medical["checked_at"],
        "suspension_days": int(medical["suspension_days"]),
        "suspension_ends_at": format_ts(ends),
    }
