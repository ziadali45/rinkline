"""Service layer for bowling_club: transactional logic.

Frame legality, scoring, and specs live in
``bowling_club_domain``; this module keeps lanes, bowlers,
shoes, leagues, games, and frames, settling pending strike and
spare frames in the transaction that rolls the deciding ball.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.bowling_club_domain import (
    FRAMES_PER_GAME,
    MEMBER_KINDS,
    OIL_PATTERNS,
    Frame,
    cancellation_refund_cents,
    cumulative_scores,
    entry_fee_cents,
    game_total_pins,
    handicap_pins,
    series_average,
    series_total,
    spare_conversion_bp,
    validate_frame_rolls,
)
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store


def add_lane(store: Store, code: str, name: str, oil_pattern: str) -> Record:
    """Register a lane by its oil pattern."""
    if oil_pattern not in OIL_PATTERNS:
        raise ValidationError(f"oil_pattern must be one of {', '.join(OIL_PATTERNS)}")
    return store.add("bowl_lanes", code=code, name=name, oil_pattern=oil_pattern)


def add_bowler(store: Store, code: str, name: str, email: str, average_pins: int) -> Record:
    """Register a bowler at a stated average."""
    handicap_pins(average_pins)
    return store.add("bowl_bowlers", code=code, name=name, email=email, average_pins=average_pins)


def add_shoes(store: Store, code: str, size_tenths: int) -> Record:
    """Register hire shoes by size in tenths."""
    return store.add("bowl_shoes", code=code, size_tenths=size_tenths)


def add_league(store: Store, code: str, name: str, starts_at: str) -> Record:
    """Register a league from its first night."""
    parse_ts(starts_at, "starts_at")
    return store.add("bowl_leagues", code=code, name=name, starts_at=starts_at)


def schedule_game(
    store: Store,
    lane_id: int,
    bowler_id: int,
    league_id: int,
    started_at: str,
    member_kind: str,
) -> Record:
    """Book a game; handicap follows the bowler's average.

    The handicap is derived here and re-derived by the game
    validator from the bowler register, so it cannot be typed
    up on the night to suit the standings.
    """
    parse_ts(started_at, "started_at")
    with store.transaction():
        bowler = store.get("bowl_bowlers", bowler_id)
        return store.add(
            "bowl_games",
            lane_id=lane_id,
            bowler_id=bowler_id,
            league_id=league_id,
            started_at=started_at,
            member_kind=member_kind,
            fee_cents=entry_fee_cents(member_kind),
            handicap_pins=handicap_pins(int(bowler["average_pins"])),
        )


def start_game(store: Store, game_id: int) -> Record:
    """First ball down the lane."""
    with store.transaction():
        game = store.get("bowl_games", game_id)
        if game["status"] != "scheduled":
            raise ConflictError(f"game #{game_id} is {game['status']}")
        return store.transition("bowl_games", game_id, "playing")


def _recorded_frames(store: Store, game_id: int) -> tuple[Frame, ...]:
    rows = store.list(
        "bowl_frames",
        where={"game_id": game_id, "status": "recorded"},
        order="frame_number",
    )
    return tuple(
        (int(row["first_pins"]), int(row["second_pins"]), int(row["third_pins"])) for row in rows
    )


def record_frame(
    store: Store,
    game_id: int,
    first_pins: int,
    second_pins: int,
    third_pins: int,
    rolled_at: str,
) -> Record:
    """Record one frame and settle every frame it decides.

    Earlier strike and spare frames keep a cumulative score of
    zero while pending; this transaction rewrites each settled
    frame's running total, and the tenth frame closes the game
    with its scratch and handicapped totals together.
    """
    parse_ts(rolled_at, "rolled_at")
    with store.transaction():
        game = store.get("bowl_games", game_id)
        if game["status"] in ("finished", "cancelled"):
            raise ConflictError(f"game #{game_id} is {game['status']}")
        taken = store.count("bowl_frames", {"game_id": game_id, "status": "recorded"})
        validate_frame_rolls(taken + 1, first_pins, second_pins, third_pins)
        row = store.add(
            "bowl_frames",
            game_id=game_id,
            frame_number=taken + 1,
            rolled_at=rolled_at,
            first_pins=first_pins,
            second_pins=second_pins,
            third_pins=third_pins,
        )
        frames = _recorded_frames(store, game_id)
        scores = cumulative_scores(frames)
        stored = store.list(
            "bowl_frames", where={"game_id": game_id, "status": "recorded"}, order="frame_number"
        )
        for stored_row, score in zip(stored, scores, strict=True):
            settled_score = score or 0
            if int(stored_row["cumulative_score"]) != settled_score:
                store.patch("bowl_frames", int(stored_row["id"]), cumulative_score=settled_score)
        closed = len(frames) == FRAMES_PER_GAME
        total = game_total_pins(frames) if closed else 0
        handicapped = total + int(game["handicap_pins"]) if closed else 0
        if closed:
            store.transition(
                "bowl_games",
                game_id,
                "finished",
                {"total_pins": total, "total_with_handicap": handicapped},
            )
    row["cumulative_score"] = scores[-1] or 0
    row["settled_frames"] = sum(1 for score in scores if score is not None)
    row["game_closed"] = 1 if closed else 0
    row["total_pins"] = total
    row["total_with_handicap"] = handicapped
    return row


def cancel_game(store: Store, game_id: int, cancelled_at: str) -> Record:
    """Cancel a game before it starts, refunding by notice."""
    parse_ts(cancelled_at, "cancelled_at")
    with store.transaction():
        game = store.get("bowl_games", game_id)
        if game["status"] != "scheduled":
            raise ConflictError(f"game #{game_id} is {game['status']}")
        refund = cancellation_refund_cents(
            int(game["fee_cents"]), str(game["started_at"]), cancelled_at
        )
        return store.transition("bowl_games", game_id, "cancelled", {"refund_cents": refund})


def _strikes_in_games(store: Store, game_ids: tuple[int, ...]) -> int:
    """Strike frames across a bounded set of games, counted in SQL."""
    if not game_ids:
        return 0
    return store.count("bowl_frames", {"game_id": game_ids, "first_pins": 10, "status": "recorded"})


def _live_game_fees(store: Store, where: dict[str, object]) -> int:
    """Fees of games not cancelled, summed in SQL for one parent."""
    return store.sum_field(
        "bowl_games",
        "fee_cents",
        {**where, "status": ("scheduled", "playing", "finished")},
    )


def bowler_position(store: Store, bowler_id: int) -> Record:
    """One bowler's games, best total, and strikes, in SQL."""
    bowler = store.get("bowl_bowlers", bowler_id)
    game_ids = tuple(
        int(row["id"]) for row in store.list("bowl_games", where={"bowler_id": bowler_id})
    )
    ranked = store.list(
        "bowl_games",
        where={"bowler_id": bowler_id, "status": "finished"},
        order="total_pins",
        descending=True,
        limit=1,
    )
    finished = store.count("bowl_games", {"bowler_id": bowler_id, "status": "finished"})
    pins = store.sum_field(
        "bowl_games", "total_pins", {"bowler_id": bowler_id, "status": "finished"}
    )
    return {
        "bowler": bowler,
        "games_finished": finished,
        "best_total_pins": int(ranked[0]["total_pins"]) if ranked else 0,
        "average_total_pins": pins // finished if finished else 0,
        "strikes": _strikes_in_games(store, game_ids),
        "fees_cents": _live_game_fees(store, {"bowler_id": bowler_id}),
    }


def game_position(store: Store, game_id: int) -> Record:
    """One game's frames and settled running scores."""
    game = store.get("bowl_games", game_id)
    frames = _recorded_frames(store, game_id)
    scores = cumulative_scores(frames)
    return {
        "game": game,
        "frames_recorded": len(frames),
        "cumulative_scores": [score or 0 for score in scores],
        "settled_frames": sum(1 for score in scores if score is not None),
        "strikes": store.count(
            "bowl_frames", {"game_id": game_id, "first_pins": 10, "status": "recorded"}
        ),
    }


def bowling_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Lanes, bowlers, leagues, games, and frames in a window."""
    window = store.window(start, end)
    return {
        "lanes_by_pattern": store.group_counts("bowl_lanes", "oil_pattern", choices=OIL_PATTERNS),
        "bowlers_active": store.count("bowl_bowlers", {"status": "active"}),
        "shoes_in_service": store.count("bowl_shoes", {"status": "in_service"}),
        "leagues_active": store.count("bowl_leagues", {"status": "active"}),
        "games": window.count("bowl_games", "started_at"),
        "games_finished": store.count("bowl_games", {"status": "finished"}),
        "frames": window.count("bowl_frames", "rolled_at"),
        "strikes": store.count("bowl_frames", {"first_pins": 10, "status": "recorded"}),
        "pins": store.sum_field("bowl_games", "total_pins", {"status": "finished"}),
        "fees_cents": store.sum_field(
            "bowl_games", "fee_cents", {"status": ("scheduled", "playing", "finished")}
        ),
        "member_kinds": list(MEMBER_KINDS),
    }


def series_position(store: Store, bowler_id: int) -> Record:
    """A bowler's latest series: last three finished games in SQL.

    Only the three counting games are loaded, newest first in
    the database; an incomplete series reports what stands and
    no series total until the third game finishes.
    """
    bowler = store.get("bowl_bowlers", bowler_id)
    latest = store.list(
        "bowl_games",
        where={"bowler_id": bowler_id, "status": "finished"},
        order="started_at",
        descending=True,
        limit=3,
    )
    totals = tuple(int(row["total_pins"]) for row in latest)
    complete = len(totals) == 3
    return {
        "bowler": bowler,
        "games_in_series": len(totals),
        "game_totals": list(totals),
        "series_total": series_total(totals) if complete else 0,
        "series_average": series_average(totals) if complete else 0,
        "series_complete": 1 if complete else 0,
    }


def league_position(store: Store, league_id: int) -> Record:
    """One league's games, pins, strikes, and fees, in SQL."""
    league = store.get("bowl_leagues", league_id)
    game_ids = tuple(
        int(row["id"]) for row in store.list("bowl_games", where={"league_id": league_id})
    )
    frames = (
        store.count("bowl_frames", {"game_id": game_ids, "status": "recorded"}) if game_ids else 0
    )
    strikes = _strikes_in_games(store, game_ids)
    return {
        "league": league,
        "games": store.count("bowl_games", {"league_id": league_id}),
        "games_finished": store.count("bowl_games", {"league_id": league_id, "status": "finished"}),
        "pins": store.sum_field(
            "bowl_games", "total_pins", {"league_id": league_id, "status": "finished"}
        ),
        "frames": frames,
        "strikes": strikes,
        "strike_share_bp": spare_conversion_bp(strikes, frames) if frames else 0,
        "fees_cents": _live_game_fees(store, {"league_id": league_id}),
    }


def lane_position(store: Store, lane_id: int) -> Record:
    """One lane's games, pins, strikes, and fees, in SQL."""
    lane = store.get("bowl_lanes", lane_id)
    game_ids = tuple(int(row["id"]) for row in store.list("bowl_games", where={"lane_id": lane_id}))
    return {
        "lane": lane,
        "games": store.count("bowl_games", {"lane_id": lane_id}),
        "games_finished": store.count("bowl_games", {"lane_id": lane_id, "status": "finished"}),
        "pins": store.sum_field(
            "bowl_games", "total_pins", {"lane_id": lane_id, "status": "finished"}
        ),
        "strikes": _strikes_in_games(store, game_ids),
        "fees_cents": _live_game_fees(store, {"lane_id": lane_id}),
    }
