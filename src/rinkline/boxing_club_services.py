"""Service layer for boxing_club: transactional logic.

Classes, cards, and specs live in ``boxing_club_domain``; this
module keeps rings, boxers, gloves, medicals, bouts, and rounds,
closing a bout on points in the transaction that scores its
final scheduled round.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline.boxing_club_domain import (
    BOUT_ROUNDS,
    CLASS_LABELS,
    GLOVE_SIZES,
    MEMBER_KINDS,
    STOPPAGE_METHODS,
    cancellation_refund_cents,
    decision_winner,
    entry_fee_cents,
    latest_medical,
    rounds_won,
    title_eligible,
    weight_class,
)
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store


def add_ring(store: Store, code: str, name: str, canvas_cm: int) -> Record:
    """Register a ring by its canvas size."""
    return store.add("box_rings", code=code, name=name, canvas_cm=canvas_cm)


def add_boxer(store: Store, code: str, name: str, email: str, bodyweight_grams: int) -> Record:
    """Register a boxer; the class follows the stated bodyweight."""
    return store.add(
        "box_boxers",
        weight_class=weight_class(bodyweight_grams),
        bodyweight_grams=bodyweight_grams,
        email=email,
        name=name,
        code=code,
    )


def add_gloves(store: Store, code: str, weight_ounces: int) -> Record:
    """Register a pair of gloves at a recognised weight."""
    if weight_ounces not in GLOVE_SIZES:
        raise ValidationError(f"weight_ounces must be one of {GLOVE_SIZES}")
    return store.add("box_gloves", code=code, weight_ounces=weight_ounces)


def record_medical(
    store: Store, boxer_id: int, checked_at: str, cleared: int, suspension_days: int
) -> Record:
    """Record a medical; an uncleared boxer carries no suspension.

    The suspension only means something alongside a clearance
    date it runs from, so stating days for a boxer who was not
    cleared at all is refused as a muddled card.
    """
    parse_ts(checked_at, "checked_at")
    if cleared not in (0, 1):
        raise ValidationError("cleared must be 0 or 1")
    if not cleared and suspension_days:
        raise ValidationError("an uncleared medical carries no suspension days")
    with store.transaction():
        store.get("box_boxers", boxer_id)
        return store.add(
            "box_medicals",
            boxer_id=boxer_id,
            checked_at=checked_at,
            cleared=cleared,
            suspension_days=suspension_days,
        )


def schedule_bout(
    store: Store,
    ring_id: int,
    red_id: int,
    blue_id: int,
    rounds_scheduled: int,
    starts_at: str,
    member_kind: str,
) -> Record:
    """Match two cleared boxers of one class in a ring.

    Class, medical, and suspension checks run in the bout
    validator inside this transaction, so a bout can never be
    written for a boxer the medical register bars.
    """
    parse_ts(starts_at, "starts_at")
    if rounds_scheduled not in BOUT_ROUNDS:
        raise ValidationError(f"rounds_scheduled must be one of {BOUT_ROUNDS}")
    with store.transaction():
        return store.add(
            "box_bouts",
            ring_id=ring_id,
            red_id=red_id,
            blue_id=blue_id,
            rounds_scheduled=rounds_scheduled,
            starts_at=starts_at,
            member_kind=member_kind,
            fee_cents=entry_fee_cents(member_kind),
        )


def start_bout(store: Store, bout_id: int) -> Record:
    """Touch gloves and box."""
    with store.transaction():
        bout = store.get("box_bouts", bout_id)
        if bout["status"] != "scheduled":
            raise ConflictError(f"bout #{bout_id} is {bout['status']}")
        return store.transition("box_bouts", bout_id, "boxing")


def _card_totals(store: Store, bout_id: int) -> tuple[int, int, int]:
    """Summed red and blue cards and knockdowns, aggregated in SQL."""
    where = {"bout_id": bout_id, "status": "recorded"}
    red_total = store.sum_field("box_rounds", "red_points", where)
    blue_total = store.sum_field("box_rounds", "blue_points", where)
    knockdowns = store.sum_field("box_rounds", "red_knockdowns", where) + store.sum_field(
        "box_rounds", "blue_knockdowns", where
    )
    return red_total, blue_total, knockdowns


def _finish_bout(
    store: Store, bout_id: int, winner_id: int, method: str, red_total: int, blue_total: int
) -> Record:
    """Write a finished bout with its card, one home for both endings."""
    return store.transition(
        "box_bouts",
        bout_id,
        "finished",
        {
            "winner_id": winner_id,
            "method": method,
            "red_total": red_total,
            "blue_total": blue_total,
        },
    )


def score_round(
    store: Store,
    bout_id: int,
    red_points: int,
    blue_points: int,
    red_knockdowns: int,
    blue_knockdowns: int,
    scored_at: str,
) -> Record:
    """Score one round; the last scheduled round decides on points.

    Totals are re-summed in SQL after the round lands, and the
    decision (or the draw, winner zero) is written in the same
    transaction so the bout never sits finished without a card.
    """
    parse_ts(scored_at, "scored_at")
    with store.transaction():
        taken = store.count("box_rounds", {"bout_id": bout_id, "status": "recorded"})
        row = store.add(
            "box_rounds",
            bout_id=bout_id,
            round_number=taken + 1,
            scored_at=scored_at,
            red_points=red_points,
            blue_points=blue_points,
            red_knockdowns=red_knockdowns,
            blue_knockdowns=blue_knockdowns,
        )
        bout = store.get("box_bouts", bout_id)
        red_total, blue_total, knockdowns = _card_totals(store, bout_id)
        closed = taken + 1 == int(bout["rounds_scheduled"])
        winner_id = 0
        method = ""
        if closed:
            verdict = decision_winner(red_total, blue_total)
            method = "draw" if verdict == "draw" else "points"
            if verdict == "red":
                winner_id = int(bout["red_id"])
            elif verdict == "blue":
                winner_id = int(bout["blue_id"])
            _finish_bout(store, bout_id, winner_id, method, red_total, blue_total)
        else:
            store.patch("box_bouts", bout_id, red_total=red_total, blue_total=blue_total)
    row["red_total"] = red_total
    row["blue_total"] = blue_total
    row["knockdowns"] = knockdowns
    row["bout_closed"] = 1 if closed else 0
    row["winner_id"] = winner_id
    row["method"] = method
    return row


def stop_bout(store: Store, bout_id: int, winner_id: int, method: str) -> Record:
    """End a bout early: knockout, retirement, or disqualification."""
    if method not in STOPPAGE_METHODS:
        raise ValidationError(f"method must be one of {', '.join(STOPPAGE_METHODS)}")
    with store.transaction():
        bout = store.get("box_bouts", bout_id)
        if bout["status"] != "boxing":
            raise ConflictError(f"bout #{bout_id} is {bout['status']}")
        if winner_id not in (int(bout["red_id"]), int(bout["blue_id"])):
            raise ValidationError("the winner must be one of the two corners")
        red_total, blue_total, _knockdowns = _card_totals(store, bout_id)
        return _finish_bout(store, bout_id, winner_id, method, red_total, blue_total)


def cancel_bout(store: Store, bout_id: int, cancelled_at: str) -> Record:
    """Cancel a bout before the first bell, refunding by notice."""
    parse_ts(cancelled_at, "cancelled_at")
    with store.transaction():
        bout = store.get("box_bouts", bout_id)
        if bout["status"] != "scheduled":
            raise ConflictError(f"bout #{bout_id} is {bout['status']}")
        refund = cancellation_refund_cents(
            int(bout["fee_cents"]), str(bout["starts_at"]), cancelled_at
        )
        return store.transition("box_bouts", bout_id, "cancelled", {"refund_cents": refund})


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
            {"winner_id": boxer_id, "status": "finished", "method": STOPPAGE_METHODS},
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
        "leader": decision_winner(red_total, blue_total),
    }


def boxing_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Rings, boxers, bouts, rounds, and fees in a window."""
    window = store.window(start, end)
    return {
        "rings_in_service": store.count("box_rings", {"status": "in_service"}),
        "boxers_by_class": store.group_counts("box_boxers", "weight_class", choices=CLASS_LABELS),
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
        "member_kinds": list(MEMBER_KINDS),
    }


def class_position(store: Store, weight_class_label: str) -> Record:
    """One weight class: boxers, finished bouts, and title records.

    Boxers in the class are the bounded parent set; wins and
    finished bouts are counted in SQL per boxer, never by
    loading the whole bout register to filter in Python.
    """
    if weight_class_label not in CLASS_LABELS:
        raise ValidationError(f"class must be one of {', '.join(CLASS_LABELS)}")
    boxers = store.list("box_boxers", where={"weight_class": weight_class_label})
    eligible = 0
    wins = 0
    for boxer in boxers:
        position = boxer_position(store, int(boxer["id"]))
        wins += int(position["wins"])
        if title_eligible(int(position["wins"]), int(position["bouts_finished"])):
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
    red_rounds, blue_rounds = rounds_won(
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
    medical = latest_medical(store, boxer_id)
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
