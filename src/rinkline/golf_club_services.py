"""Service layer for golf_club: transactional logic.

Slope, allowance, stroke-index, and Stableford rules live in
``golf_club_domain``; this module keeps courses, players, holes,
rounds, scores, and carts, closing a round in the transaction
that cards its final hole.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.golf_club_domain import (
    HOLE_COUNTS,
    MEMBER_KINDS,
    TEE_COLOURS,
    cancellation_refund_cents,
    green_fee_cents,
    playing_handicap,
    stableford_points,
    strokes_received,
)
from rinkline.store import Record, Store


def add_course(store: Store, code: str, name: str, holes: int, par: int, slope: int) -> Record:
    """Register a course by holes, par, and slope."""
    if holes not in HOLE_COUNTS:
        raise ValidationError("a course has 9 or 18 holes")
    return store.add("golf_courses", code=code, name=name, holes=holes, par=par, slope=slope)


def add_player(store: Store, code: str, name: str, email: str, handicap_tenths: int) -> Record:
    """Register a player at a handicap index in tenths."""
    playing_handicap(handicap_tenths, 113)
    return store.add(
        "golf_players",
        code=code,
        name=name,
        email=email,
        handicap_tenths=handicap_tenths,
    )


def add_hole(
    store: Store,
    course_id: int,
    hole_number: int,
    par: int,
    stroke_index: int,
    length_metres: int,
    tee_colour: str,
) -> Record:
    """Card one hole of a course with its stroke index."""
    if tee_colour not in TEE_COLOURS:
        raise ValidationError(f"tee_colour must be one of {', '.join(TEE_COLOURS)}")
    return store.add(
        "golf_holes",
        course_id=course_id,
        hole_number=hole_number,
        par=par,
        stroke_index=stroke_index,
        length_metres=length_metres,
        tee_colour=tee_colour,
    )


def add_cart(store: Store, code: str, seats: int, battery_percent: int) -> Record:
    """Register a buggy by seats and charge."""
    return store.add("golf_carts", code=code, seats=seats, battery_percent=battery_percent)


def schedule_round(
    store: Store,
    course_id: int,
    player_id: int,
    starts_at: str,
    member_kind: str,
) -> Record:
    """Book a round; shots received follow index and slope.

    The playing handicap is derived here and re-derived by the
    round validator from the player and course registers, so a
    generous slope cannot be invented at the first tee.
    """
    parse_ts(starts_at, "starts_at")
    with store.transaction():
        course = store.get("golf_courses", course_id)
        player = store.get("golf_players", player_id)
        return store.add(
            "golf_rounds",
            course_id=course_id,
            player_id=player_id,
            starts_at=starts_at,
            member_kind=member_kind,
            fee_cents=green_fee_cents(member_kind),
            playing_handicap=playing_handicap(int(player["handicap_tenths"]), int(course["slope"])),
        )


def start_round(store: Store, round_id: int) -> Record:
    """Tee off: the round goes live."""
    with store.transaction():
        round_row = store.get("golf_rounds", round_id)
        if round_row["status"] != "scheduled":
            raise ConflictError(f"round #{round_id} is {round_row['status']}")
        carded = store.count("golf_holes", {"course_id": int(round_row["course_id"])})
        course = store.get("golf_courses", int(round_row["course_id"]))
        if carded != int(course["holes"]):
            raise ConflictError(
                f"course {course['code']} has {carded} of {course['holes']} holes carded"
            )
        return store.transition("golf_rounds", round_id, "playing")


def record_score(store: Store, round_id: int, strokes: int, putts: int, played_at: str) -> Record:
    """Card the next hole and close the round on its last hole.

    The hole is the next uncarded number on the round's course,
    found in SQL; points are recomputed from par, strokes, and
    shots received, and the final hole finishes the round with
    its gross and Stableford totals in the same transaction.
    """
    parse_ts(played_at, "played_at")
    with store.transaction():
        round_row = store.get("golf_rounds", round_id)
        if round_row["status"] != "playing":
            raise ConflictError(f"round #{round_id} is {round_row['status']}")
        course = store.get("golf_courses", int(round_row["course_id"]))
        taken = store.count("golf_scores", {"round_id": round_id, "status": "recorded"})
        holes = store.list(
            "golf_holes",
            where={"course_id": int(round_row["course_id"]), "hole_number": taken + 1},
            limit=1,
        )
        if not holes:
            raise ConflictError(f"hole {taken + 1} is not carded for this course")
        hole = holes[0]
        received = strokes_received(
            int(round_row["playing_handicap"]),
            int(hole["stroke_index"]),
            int(course["holes"]),
        )
        row = store.add(
            "golf_scores",
            round_id=round_id,
            hole_id=int(hole["id"]),
            strokes=strokes,
            putts=putts,
            strokes_received=received,
            points=stableford_points(int(hole["par"]), strokes, received),
            played_at=played_at,
        )
        gross = store.sum_field(
            "golf_scores", "strokes", {"round_id": round_id, "status": "recorded"}
        )
        points = store.sum_field(
            "golf_scores", "points", {"round_id": round_id, "status": "recorded"}
        )
        closed = taken + 1 == int(course["holes"])
        totals = {"gross_strokes": gross, "stableford_points": points}
        if closed:
            store.transition("golf_rounds", round_id, "finished", totals)
        else:
            store.patch("golf_rounds", round_id, **totals)
    row["hole_number"] = int(hole["hole_number"])
    row["gross_strokes"] = gross
    row["stableford_points"] = points
    row["round_closed"] = 1 if closed else 0
    return row


def cancel_round(store: Store, round_id: int, cancelled_at: str) -> Record:
    """Cancel before teeing off, refunding by notice."""
    parse_ts(cancelled_at, "cancelled_at")
    with store.transaction():
        round_row = store.get("golf_rounds", round_id)
        if round_row["status"] != "scheduled":
            raise ConflictError(f"round #{round_id} cannot cancel: {round_row['status']}")
        refund = cancellation_refund_cents(
            int(round_row["fee_cents"]), str(round_row["starts_at"]), cancelled_at
        )
        return store.transition("golf_rounds", round_id, "cancelled", {"refund_cents": refund})


def player_position(store: Store, player_id: int) -> Record:
    """One player's rounds, best Stableford, and points, in SQL."""
    player = store.get("golf_players", player_id)
    ranked = store.list(
        "golf_rounds",
        where={"player_id": player_id, "status": "finished"},
        order="stableford_points",
        descending=True,
        limit=1,
    )
    finished = store.count("golf_rounds", {"player_id": player_id, "status": "finished"})
    points = store.sum_field(
        "golf_rounds", "stableford_points", {"player_id": player_id, "status": "finished"}
    )
    return {
        "player": player,
        "rounds_finished": finished,
        "best_stableford": int(ranked[0]["stableford_points"]) if ranked else 0,
        "average_stableford": points // finished if finished else 0,
        "holes_carded": store.count(
            "golf_scores",
            {
                "round_id": tuple(
                    int(row["id"])
                    for row in store.list("golf_rounds", where={"player_id": player_id})
                )
                or (0,),
                "status": "recorded",
            },
        ),
    }


def round_position(store: Store, round_id: int) -> Record:
    """One round's card so far: gross, points, and putts."""
    round_row = store.get("golf_rounds", round_id)
    return {
        "round": round_row,
        "holes_carded": store.count("golf_scores", {"round_id": round_id, "status": "recorded"}),
        "putts": store.sum_field(
            "golf_scores", "putts", {"round_id": round_id, "status": "recorded"}
        ),
        "blobs": store.count(
            "golf_scores", {"round_id": round_id, "status": "recorded", "points": 0}
        ),
    }


def golf_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Courses, players, rounds, and scores in a window."""
    window = store.window(start, end)
    return {
        "courses_in_service": store.count("golf_courses", {"status": "in_service"}),
        "players_active": store.count("golf_players", {"status": "active"}),
        "holes_carded": store.count("golf_holes"),
        "carts_in_service": store.count("golf_carts", {"status": "in_service"}),
        "rounds": window.count("golf_rounds", "starts_at"),
        "rounds_finished": store.count("golf_rounds", {"status": "finished"}),
        "scores": window.count("golf_scores", "played_at"),
        "stableford_points": store.sum_field("golf_scores", "points", {"status": "recorded"}),
        "fees_cents": store.sum_field(
            "golf_rounds", "fee_cents", {"status": ("scheduled", "playing", "finished")}
        ),
        "member_kinds": list(MEMBER_KINDS),
    }
