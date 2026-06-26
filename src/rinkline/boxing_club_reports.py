"""Bout-night services and reports for the boxing club.

Scheduling, round scoring, card totals, medical records,
positions, and the summary live here; registering rings,
boxers, and gloves stays in services, which re-exports
these names for existing callers.
"""

from __future__ import annotations

from rinkline import boxing_club_domain as domain
from rinkline.boxing_club_positions import _card_totals
from rinkline.boxing_club_positions import bout_position as bout_position
from rinkline.boxing_club_positions import boxer_position as boxer_position
from rinkline.boxing_club_positions import boxing_summary as boxing_summary
from rinkline.boxing_club_positions import class_position as class_position
from rinkline.boxing_club_positions import medical_position as medical_position
from rinkline.boxing_club_positions import ring_position as ring_position
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store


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
    if rounds_scheduled not in domain.BOUT_ROUNDS:
        raise ValidationError(f"rounds_scheduled must be one of {domain.BOUT_ROUNDS}")
    with store.transaction():
        return store.add(
            "box_bouts",
            ring_id=ring_id,
            red_id=red_id,
            blue_id=blue_id,
            rounds_scheduled=rounds_scheduled,
            starts_at=starts_at,
            member_kind=member_kind,
            fee_cents=domain.entry_fee_cents(member_kind),
        )


def start_bout(store: Store, bout_id: int) -> Record:
    """Touch gloves and box."""
    with store.transaction():
        bout = store.get("box_bouts", bout_id)
        if bout["status"] != "scheduled":
            raise ConflictError(f"bout #{bout_id} is {bout['status']}")
        return store.transition("box_bouts", bout_id, "boxing")


def stop_bout(store: Store, bout_id: int, winner_id: int, method: str) -> Record:
    """End a bout early: knockout, retirement, or disqualification."""
    if method not in domain.STOPPAGE_METHODS:
        raise ValidationError(f"method must be one of {', '.join(domain.STOPPAGE_METHODS)}")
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
        refund = domain.cancellation_refund_cents(
            int(bout["fee_cents"]), str(bout["starts_at"]), cancelled_at
        )
        return store.transition("box_bouts", bout_id, "cancelled", {"refund_cents": refund})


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
            verdict = domain.decision_winner(red_total, blue_total)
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
