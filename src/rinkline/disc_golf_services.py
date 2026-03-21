"""Service layer for disc_golf: transactional domain logic.

Par bands, flight numbers, fees, ratings, and specs live in
``disc_golf_domain``; this module keeps courses, holes,
rounds, scores, and discs, with a round completing only
when every hole is scored, counted and summed in SQL inside
the completion transaction.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.dates import parse_ts
from rinkline.disc_golf_domain import (
    DISC_KINDS,
    MEMBER_KINDS,
    TEE_KINDS,
    cancellation_refund_cents,
    league_points,
    par_for_distance,
    round_fee_cents,
    round_rating,
    score_name,
    stability,
)
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store


def add_course(store: Store, code: str, name: str, holes_count: int, tee_kind: str) -> Record:
    """Register a course of nine, eighteen, or twenty-seven."""
    if holes_count not in (9, 18, 27):
        raise ValidationError("holes_count must be 9, 18, or 27")
    return store.add(
        "discgolf_courses",
        code=code,
        name=name,
        holes_count=holes_count,
        tee_kind=tee_kind,
    )


def add_hole(store: Store, course_id: int, hole_number: int, distance_m: int) -> Record:
    """Stand a hole; its par follows the distance band."""
    with store.transaction():
        return store.add(
            "discgolf_holes",
            course_id=course_id,
            hole_number=hole_number,
            distance_m=distance_m,
            par=par_for_distance(distance_m),
        )


def start_round(
    store: Store, course_id: int, player_name: str, member_kind: str, started_at: str
) -> Record:
    """Start a round; the fee follows course size and share."""
    parse_ts(started_at, "started_at")
    with store.transaction():
        course = store.get("discgolf_courses", course_id)
        holes = store.count("discgolf_holes", {"course_id": course_id, "status": "in_service"})
        if holes != int(course["holes_count"]):
            raise ConflictError(
                f"course {course['code']} stands {holes} of {course['holes_count']} holes"
            )
        return store.add(
            "discgolf_rounds",
            course_id=course_id,
            player_name=player_name,
            member_kind=member_kind,
            started_at=started_at,
            fee_cents=round_fee_cents(int(course["holes_count"]), member_kind),
        )


def record_score(
    store: Store, round_id: int, hole_id: int, throws: int, recorded_at: str
) -> Record:
    """Score one hole; relative and its name derive from par."""
    parse_ts(recorded_at, "recorded_at")
    with store.transaction():
        hole = store.get("discgolf_holes", hole_id)
        row = store.add(
            "discgolf_scores",
            round_id=round_id,
            hole_id=hole_id,
            throws=throws,
            relative=throws - int(hole["par"]),
            recorded_at=recorded_at,
        )
        scored = store.count("discgolf_scores", {"round_id": round_id, "status": "recorded"})
    row["score_name"] = score_name(throws, int(hole["par"]))
    row["holes_scored"] = scored
    return row


def complete_round(store: Store, round_id: int) -> Record:
    """Complete a round once every hole carries a score."""
    with store.transaction():
        round_row = store.get("discgolf_rounds", round_id)
        if round_row["status"] != "playing":
            raise ConflictError(f"round #{round_id} is {round_row['status']}")
        course = store.get("discgolf_courses", int(round_row["course_id"]))
        scored = store.count("discgolf_scores", {"round_id": round_id, "status": "recorded"})
        if scored != int(course["holes_count"]):
            raise ConflictError(
                f"round #{round_id} has {scored} of {course['holes_count']} holes scored"
            )
        throws = store.sum_field(
            "discgolf_scores", "throws", {"round_id": round_id, "status": "recorded"}
        )
        relative = store.sum_field(
            "discgolf_scores", "relative", {"round_id": round_id, "status": "recorded"}
        )
        course_par = store.sum_field(
            "discgolf_holes",
            "par",
            {"course_id": int(course["id"]), "status": "in_service"},
        )
        row = store.transition(
            "discgolf_rounds",
            round_id,
            "completed",
            {"total_throws": throws, "relative": relative},
        )
    row["course_par"] = course_par
    row["rating"] = round_rating(throws, course_par)
    row["league_points"] = league_points(relative)
    return row


def abandon_round(store: Store, round_id: int, abandoned_at: str) -> Record:
    """Abandon a round for its notice-ladder refund."""
    parse_ts(abandoned_at, "abandoned_at")
    with store.transaction():
        round_row = store.get("discgolf_rounds", round_id)
        if round_row["status"] != "playing":
            raise ConflictError(f"round #{round_id} already {round_row['status']}")
        refund = cancellation_refund_cents(
            int(round_row["fee_cents"]), str(round_row["started_at"]), abandoned_at
        )
        return store.transition("discgolf_rounds", round_id, "abandoned", {"refund_cents": refund})


def add_disc(
    store: Store,
    code: str,
    owner_name: str,
    disc_kind: str,
    speed: int,
    glide: int,
    turn: int,
    fade: int,
    weight_grams: int,
) -> Record:
    """Register a disc; stability derives from its flight numbers."""
    return store.add(
        "discgolf_discs",
        code=code,
        owner_name=owner_name,
        disc_kind=disc_kind,
        speed=speed,
        glide=glide,
        turn=turn,
        fade=fade,
        stability=stability(turn, fade),
        weight_grams=weight_grams,
    )


def course_position(store: Store, course_id: int) -> Record:
    """One course's holes, par, rounds, and fees in SQL."""
    course = store.get("discgolf_courses", course_id)
    return {
        "course": course,
        "holes_standing": store.count(
            "discgolf_holes", {"course_id": course_id, "status": "in_service"}
        ),
        "course_par": store.sum_field(
            "discgolf_holes", "par", {"course_id": course_id, "status": "in_service"}
        ),
        "rounds_completed": store.count(
            "discgolf_rounds", {"course_id": course_id, "status": "completed"}
        ),
        "fees_cents": store.sum_field(
            "discgolf_rounds",
            "fee_cents",
            {"course_id": course_id, "status": ("playing", "completed")},
        ),
    }


def round_position(store: Store, round_id: int) -> Record:
    """One round's card: scores, aces, and birdies counted in SQL."""
    round_row = store.get("discgolf_rounds", round_id)
    return {
        "round": round_row,
        "scores": store.list(
            "discgolf_scores",
            where={"round_id": round_id, "status": "recorded"},
            order="hole_id",
        ),
        "aces": store.count(
            "discgolf_scores", {"round_id": round_id, "throws": 1, "status": "recorded"}
        ),
        "birdies": store.count(
            "discgolf_scores", {"round_id": round_id, "relative": -1, "status": "recorded"}
        ),
        "throws_so_far": store.sum_field(
            "discgolf_scores", "throws", {"round_id": round_id, "status": "recorded"}
        ),
    }


def disc_golf_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Courses, rounds, fees, and discs in an explicit window."""
    window = store.window(start, end)
    return {
        "courses_by_tee": store.group_counts("discgolf_courses", "tee_kind", choices=TEE_KINDS),
        "rounds": window.count("discgolf_rounds", "started_at"),
        "rounds_by_member": store.group_counts(
            "discgolf_rounds", "member_kind", choices=MEMBER_KINDS
        ),
        "fees_cents": store.sum_field(
            "discgolf_rounds", "fee_cents", {"status": ("playing", "completed")}
        ),
        "discs_by_kind": store.group_counts("discgolf_discs", "disc_kind", choices=DISC_KINDS),
        "discs_lost": store.count("discgolf_discs", {"status": "lost"}),
        "aces": window.count("discgolf_scores", "recorded_at", throws=1),
    }


def player_rounds(store: Store, player_name: str) -> Record:
    """One player's rounds and completed totals, counted in SQL."""
    rows = store.list_lower("discgolf_rounds", "player_name", player_name, order="started_at")
    return {
        "player_name": player_name,
        "rounds": rows,
        "completed": len([row for row in rows if row["status"] == "completed"]),
        "fees_cents": sum(
            int(row["fee_cents"]) for row in rows if row["status"] in ("playing", "completed")
        ),
        "best_relative": min(
            (int(row["relative"]) for row in rows if row["status"] == "completed"),
            default=None,
        ),
    }
