"""Service layer for judo_club: transactional domain logic.

Scores, holds, penalties, and specs live in ``judo_club_domain``;
this module keeps mats, judoka, contests, and scores, closing a
contest in the transaction that records its deciding score.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.judo_club_domain import (
    CLASS_LABELS,
    CONTEST_SECONDS,
    CONTEST_STATUSES,
    GRADES,
    MEMBER_KINDS,
    SCORE_KINDS,
    cancellation_refund_cents,
    contest_decided,
    contest_fee_cents,
    golden_score_winner,
    weight_class,
)
from rinkline.store import Record, Store


def add_mat(store: Store, code: str, name: str, tatami_count: int) -> Record:
    """Register a contest mat by its tatami count."""
    return store.add("judo_mats", code=code, name=name, tatami_count=tatami_count)


def add_judoka(
    store: Store, code: str, name: str, email: str, bodyweight_grams: int, grade: str
) -> Record:
    """Register a judoka; the class follows the stated bodyweight."""
    if grade not in GRADES:
        raise ValidationError(f"grade must be one of {', '.join(GRADES)}")
    return store.add(
        "judo_judoka",
        grade=grade,
        code=code,
        name=name,
        email=email,
        bodyweight_grams=bodyweight_grams,
        weight_class=weight_class(bodyweight_grams),
    )


def schedule_contest(
    store: Store,
    mat_id: int,
    judoka_one_id: int,
    judoka_two_id: int,
    member_kind: str,
    starts_at: str,
) -> Record:
    """Schedule a contest between judoka of one weight class."""
    parse_ts(starts_at, "starts_at")
    with store.transaction():
        return store.add(
            "judo_contests",
            mat_id=mat_id,
            judoka_one_id=judoka_one_id,
            judoka_two_id=judoka_two_id,
            member_kind=member_kind,
            starts_at=starts_at,
            fee_cents=contest_fee_cents(member_kind),
        )


def start_contest(store: Store, contest_id: int) -> Record:
    """Bow the judoka onto the mat."""
    with store.transaction():
        contest = store.get("judo_contests", contest_id)
        if contest["status"] != "scheduled":
            raise ConflictError(f"contest #{contest_id} is {contest['status']}")
        return store.transition("judo_contests", contest_id, "fighting")


def _board(store: Store, contest: Record) -> tuple[int, int, int, int, int, int]:
    """Ippon, waza-ari, and shido counts for both judoka, in SQL."""
    counts = []
    for judoka_id in (int(contest["judoka_one_id"]), int(contest["judoka_two_id"])):
        for kind in SCORE_KINDS:
            counts.append(
                store.count(
                    "judo_scores",
                    {
                        "contest_id": int(contest["id"]),
                        "judoka_id": judoka_id,
                        "kind": kind,
                        "status": "recorded",
                    },
                )
            )
    return counts[0], counts[1], counts[2], counts[3], counts[4], counts[5]


def record_score(
    store: Store,
    contest_id: int,
    judoka_id: int,
    kind: str,
    technique: str,
    hold_seconds: int,
    at_seconds: int,
    scored_at: str,
) -> Record:
    """Record a score; a deciding score closes the contest.

    Ippon and the second waza-ari end it for the scorer, the
    third shido ends it against them, and the close — winner,
    golden-score flag, seconds fought — lands in the same
    transaction as the score that caused it.
    """
    parse_ts(scored_at, "scored_at")
    if kind not in SCORE_KINDS:
        raise ValidationError(f"score kind must be one of {', '.join(SCORE_KINDS)}")
    with store.transaction():
        row = store.add(
            "judo_scores",
            contest_id=contest_id,
            judoka_id=judoka_id,
            kind=kind,
            technique=technique,
            hold_seconds=hold_seconds,
            at_seconds=at_seconds,
            scored_at=scored_at,
        )
        contest = store.get("judo_contests", contest_id)
        board = _board(store, contest)
        decided = contest_decided(*board)
        winner_id = 0
        if decided:
            winner_id = int(contest["judoka_one_id"] if decided == 1 else contest["judoka_two_id"])
            store.transition(
                "judo_contests",
                contest_id,
                "finished",
                {
                    "winner_id": winner_id,
                    "golden_score": 1 if at_seconds > CONTEST_SECONDS else 0,
                    "seconds_fought": at_seconds,
                },
            )
    row["board"] = {
        "ippon_one": board[0],
        "waza_ari_one": board[1],
        "shido_one": board[2],
        "ippon_two": board[3],
        "waza_ari_two": board[4],
        "shido_two": board[5],
    }
    row["winner_id"] = winner_id
    return row


def finish_contest(store: Store, contest_id: int, seconds_fought: int) -> Record:
    """Close a contest at full time or in golden score.

    A waza-ari lead wins at full time; level scores fight on,
    and the first golden-score score or penalty has already
    been recorded, so the board decides. A contest still level
    on everything cannot be closed — the referee keeps them on.
    """
    with store.transaction():
        contest = store.get("judo_contests", contest_id)
        if contest["status"] != "fighting":
            raise ConflictError(f"contest #{contest_id} is {contest['status']}")
        _ippon_one, waza_one, shido_one, _ippon_two, waza_two, shido_two = _board(store, contest)
        decided = golden_score_winner(waza_one, waza_two, shido_one, shido_two)
        if not decided:
            raise ConflictError("contest is level: golden score continues")
        winner_id = int(contest["judoka_one_id"] if decided == 1 else contest["judoka_two_id"])
        return store.transition(
            "judo_contests",
            contest_id,
            "finished",
            {
                "seconds_fought": seconds_fought,
                "golden_score": 1 if seconds_fought > CONTEST_SECONDS else 0,
                "winner_id": winner_id,
            },
        )


def cancel_judo_contest(store: Store, contest_id: int, cancelled_at: str) -> Record:
    """Cancel a contest for its notice-ladder refund."""
    parse_ts(cancelled_at, "cancelled_at")
    with store.transaction():
        contest = store.get("judo_contests", contest_id)
        if contest["status"] in ("finished", "cancelled"):
            raise ConflictError(f"contest #{contest_id} already {contest['status']}")
        refund = cancellation_refund_cents(
            int(contest["fee_cents"]), str(contest["starts_at"]), cancelled_at
        )
        return store.transition("judo_contests", contest_id, "cancelled", {"refund_cents": refund})


def judoka_position(store: Store, judoka_id: int) -> Record:
    """One judoka's contests, wins, scores, and penalties, in SQL."""
    judoka = store.get("judo_judoka", judoka_id)
    return {
        "judoka": judoka,
        "contests_finished": store.count(
            "judo_contests", {"judoka_one_id": judoka_id, "status": "finished"}
        )
        + store.count("judo_contests", {"judoka_two_id": judoka_id, "status": "finished"}),
        "wins": store.count("judo_contests", {"winner_id": judoka_id, "status": "finished"}),
        "ippons": store.count(
            "judo_scores", {"judoka_id": judoka_id, "kind": "ippon", "status": "recorded"}
        ),
        "waza_ari": store.count(
            "judo_scores", {"judoka_id": judoka_id, "kind": "waza_ari", "status": "recorded"}
        ),
        "shidos": store.count(
            "judo_scores", {"judoka_id": judoka_id, "kind": "shido", "status": "recorded"}
        ),
        "golden_score_wins": store.count(
            "judo_contests",
            {"winner_id": judoka_id, "golden_score": 1, "status": "finished"},
        ),
    }


def mat_position(store: Store, mat_id: int) -> Record:
    """One mat's contests, scores, and fees, counted in SQL."""
    mat = store.get("judo_mats", mat_id)
    contest_ids = tuple(
        int(row["id"]) for row in store.list("judo_contests", where={"mat_id": mat_id})
    )
    return {
        "mat": mat,
        "contests_finished": store.count("judo_contests", {"mat_id": mat_id, "status": "finished"}),
        "contests_scheduled": store.count(
            "judo_contests", {"mat_id": mat_id, "status": "scheduled"}
        ),
        "scores": store.count("judo_scores", {"contest_id": contest_ids, "status": "recorded"})
        if contest_ids
        else 0,
        "fees_cents": store.sum_field(
            "judo_contests",
            "fee_cents",
            {"mat_id": mat_id, "status": ("scheduled", "fighting", "finished")},
        ),
    }


def judo_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Mats, judoka, contests, fees, and scores in a window."""
    window = store.window(start, end)
    return {
        "mats_in_service": store.count("judo_mats", {"status": "in_service"}),
        "judoka_by_class": store.group_counts("judo_judoka", "weight_class", choices=CLASS_LABELS),
        "judoka_by_grade": store.group_counts("judo_judoka", "grade", choices=GRADES),
        "contests": window.count("judo_contests", "starts_at"),
        "contests_by_status": store.group_counts(
            "judo_contests", "status", choices=CONTEST_STATUSES
        ),
        "fees_cents": store.sum_field(
            "judo_contests", "fee_cents", {"status": ("scheduled", "fighting", "finished")}
        ),
        "scores_by_kind": store.group_counts("judo_scores", "kind", choices=SCORE_KINDS),
        "golden_score_contests": store.count(
            "judo_contests", {"golden_score": 1, "status": "finished"}
        ),
        "member_kinds": list(MEMBER_KINDS),
    }
