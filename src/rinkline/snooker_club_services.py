"""Service layer for snooker_club: transactional logic.

Ball values, break legality, and specs live in
``snooker_club_domain``; this module keeps tables, players, cues,
matches, frames, and breaks, closing a match in the transaction
that records its deciding frame.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.snooker_club_domain import (
    CLOTH_COLOURS,
    MEMBER_KINDS,
    break_points,
    cancellation_refund_cents,
    frame_winner,
    handicap_start_points,
    match_fee_cents,
    parse_break,
    reds_remaining,
)
from rinkline.store import Record, Store


def add_table(store: Store, code: str, name: str, cloth_colour: str) -> Record:
    """Register a table by its cloth colour."""
    if cloth_colour not in CLOTH_COLOURS:
        raise ValidationError(f"cloth_colour must be one of {', '.join(CLOTH_COLOURS)}")
    return store.add("snk_tables", code=code, name=name, cloth_colour=cloth_colour)


def add_player(store: Store, code: str, name: str, email: str, handicap_points: int) -> Record:
    """Register a player at a stated handicap start."""
    handicap_start_points(handicap_points, handicap_points)
    return store.add(
        "snk_players", code=code, name=name, email=email, handicap_points=handicap_points
    )


def add_cue(store: Store, code: str, weight_grams: int, tip_tenths_mm: int) -> Record:
    """Register a house cue by weight and tip size."""
    return store.add("snk_cues", code=code, weight_grams=weight_grams, tip_tenths_mm=tip_tenths_mm)


def schedule_match(
    store: Store,
    table_id: int,
    player_id: int,
    opponent_id: int,
    starts_at: str,
    member_kind: str,
    target_frames: int,
) -> Record:
    """Book a match; the handicap start follows the register.

    The start is derived here and re-derived by the match
    validator from both players' handicaps, so it cannot be
    negotiated up at the table on the night.
    """
    parse_ts(starts_at, "starts_at")
    with store.transaction():
        player = store.get("snk_players", player_id)
        opponent = store.get("snk_players", opponent_id)
        return store.add(
            "snk_matches",
            table_id=table_id,
            player_id=player_id,
            opponent_id=opponent_id,
            starts_at=starts_at,
            member_kind=member_kind,
            fee_cents=match_fee_cents(member_kind),
            handicap_start=handicap_start_points(
                int(player["handicap_points"]), int(opponent["handicap_points"])
            ),
            target_frames=target_frames,
        )


def start_match(store: Store, match_id: int) -> Record:
    """Break off: the match goes live."""
    with store.transaction():
        match = store.get("snk_matches", match_id)
        if match["status"] != "scheduled":
            raise ConflictError(f"match #{match_id} is {match['status']}")
        return store.transition("snk_matches", match_id, "playing")


def record_frame(
    store: Store,
    match_id: int,
    points: int,
    opponent_points: int,
    highest_break: int,
    played_at: str,
) -> Record:
    """Record one frame and close the match if it decides it.

    Frames won are counted in SQL from the recorded frames, not
    incremented from memory, and the deciding frame finishes the
    match in the same transaction that records it.
    """
    parse_ts(played_at, "played_at")
    winner = frame_winner(points, opponent_points)
    with store.transaction():
        match = store.get("snk_matches", match_id)
        if match["status"] != "playing":
            raise ConflictError(f"match #{match_id} is {match['status']}")
        taken = store.count("snk_frames", {"match_id": match_id, "status": "recorded"})
        row = store.add(
            "snk_frames",
            match_id=match_id,
            frame_number=taken + 1,
            points=points,
            opponent_points=opponent_points,
            highest_break=highest_break,
            played_at=played_at,
        )
        frames = store.list(
            "snk_frames", where={"match_id": match_id, "status": "recorded"}, order="frame_number"
        )
        won = sum(1 for frame in frames if int(frame["points"]) > int(frame["opponent_points"]))
        lost = len(frames) - won
        target = int(match["target_frames"])
        closed = won >= target or lost >= target
        if closed:
            store.transition(
                "snk_matches",
                match_id,
                "finished",
                {"frames_won": won, "opponent_frames": lost},
            )
        else:
            store.patch("snk_matches", match_id, frames_won=won, opponent_frames=lost)
    row["frame_winner"] = winner
    row["frames_won"] = won
    row["opponent_frames"] = lost
    row["match_closed"] = 1 if closed else 0
    return row


def record_break(store: Store, match_id: int, player_id: int, colours: str, made_at: str) -> Record:
    """Record a break; its points are recomputed from the balls.

    A break beating the player's registered best updates that
    best in the same transaction, so the register never lags a
    century made under it.
    """
    parse_ts(made_at, "made_at")
    balls = parse_break(colours)
    points = break_points(balls)
    with store.transaction():
        row = store.add(
            "snk_breaks",
            match_id=match_id,
            player_id=player_id,
            colours=",".join(balls),
            points=points,
            reds_remaining=reds_remaining(balls),
            made_at=made_at,
        )
        player = store.get("snk_players", player_id)
        if points > int(player["best_break"]):
            store.patch("snk_players", player_id, best_break=points)
            row["new_best"] = 1
        else:
            row["new_best"] = 0
    row["century"] = 1 if points >= 100 else 0
    return row


def cancel_match(store: Store, match_id: int, cancelled_at: str) -> Record:
    """Cancel before the break-off, refunding by notice."""
    parse_ts(cancelled_at, "cancelled_at")
    with store.transaction():
        match = store.get("snk_matches", match_id)
        if match["status"] != "scheduled":
            raise ConflictError(f"match #{match_id} cannot cancel: {match['status']}")
        refund = cancellation_refund_cents(
            int(match["fee_cents"]), str(match["starts_at"]), cancelled_at
        )
        return store.transition("snk_matches", match_id, "cancelled", {"refund_cents": refund})


def player_position(store: Store, player_id: int) -> Record:
    """One player's matches, frames, and breaks, in SQL."""
    player = store.get("snk_players", player_id)
    as_player = store.count("snk_matches", {"player_id": player_id})
    as_opponent = store.count("snk_matches", {"opponent_id": player_id})
    breaks = store.count("snk_breaks", {"player_id": player_id, "status": "recorded"})
    centuries = store.count_compared(
        "snk_breaks", "points", ">=", 100, where={"player_id": player_id, "status": "recorded"}
    )
    return {
        "player": player,
        "matches": as_player + as_opponent,
        "breaks_recorded": breaks,
        "centuries": centuries,
        "break_points": store.sum_field(
            "snk_breaks", "points", {"player_id": player_id, "status": "recorded"}
        ),
    }


def match_position(store: Store, match_id: int) -> Record:
    """One match's frame score and highest break so far."""
    match = store.get("snk_matches", match_id)
    ranked = store.list(
        "snk_frames",
        where={"match_id": match_id, "status": "recorded"},
        order="highest_break",
        descending=True,
        limit=1,
    )
    return {
        "match": match,
        "frames_recorded": store.count("snk_frames", {"match_id": match_id, "status": "recorded"}),
        "highest_break": int(ranked[0]["highest_break"]) if ranked else 0,
        "breaks_recorded": store.count("snk_breaks", {"match_id": match_id, "status": "recorded"}),
    }


def snooker_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Tables, players, matches, frames, and breaks in a window."""
    window = store.window(start, end)
    return {
        "tables_by_cloth": store.group_counts("snk_tables", "cloth_colour", choices=CLOTH_COLOURS),
        "players_active": store.count("snk_players", {"status": "active"}),
        "cues_in_service": store.count("snk_cues", {"status": "in_service"}),
        "matches": window.count("snk_matches", "starts_at"),
        "matches_finished": store.count("snk_matches", {"status": "finished"}),
        "frames": window.count("snk_frames", "played_at"),
        "breaks": window.count("snk_breaks", "made_at"),
        "centuries": store.count_compared(
            "snk_breaks", "points", ">=", 100, where={"status": "recorded"}
        ),
        "fees_cents": store.sum_field(
            "snk_matches",
            "fee_cents",
            {"status": ("scheduled", "playing", "finished")},
        ),
        "member_kinds": list(MEMBER_KINDS),
    }
