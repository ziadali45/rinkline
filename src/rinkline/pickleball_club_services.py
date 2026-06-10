"""Service layer for pickleball_club: transactional logic.

Side-out rotation, game targets, and specs live in
``pickleball_club_domain``; this module keeps courts, players,
paddles, matches, games, and rallies, closing a match in the
transaction that records its deciding game.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.pickleball_club_domain import (
    FORMATS,
    GAMES_TO_WIN_MATCH,
    MEMBER_KINDS,
    SURFACES,
    cancellation_refund_cents,
    game_winner,
    match_fee_cents,
    next_serve,
    rating_band,
    score_call,
    validate_final_score,
)
from rinkline.store import Record, Store


def add_court(store: Store, code: str, name: str, surface: str) -> Record:
    """Register a court by its surface."""
    if surface not in SURFACES:
        raise ValidationError(f"surface must be one of {', '.join(SURFACES)}")
    return store.add("pkl_courts", code=code, name=name, surface=surface)


def add_player(store: Store, code: str, name: str, email: str, rating_hundredths: int) -> Record:
    """Register a player at a rating in hundredths."""
    rating_band(rating_hundredths)
    return store.add(
        "pkl_players",
        code=code,
        name=name,
        email=email,
        rating_hundredths=rating_hundredths,
    )


def add_paddle(store: Store, code: str, weight_grams: int, grip_tenths_mm: int) -> Record:
    """Register a house paddle by weight and grip."""
    return store.add(
        "pkl_paddles", code=code, weight_grams=weight_grams, grip_tenths_mm=grip_tenths_mm
    )


def schedule_match(
    store: Store,
    court_id: int,
    player_id: int,
    opponent_id: int,
    starts_at: str,
    match_format: str,
    target_points: int,
    member_kind: str,
) -> Record:
    """Book a match to a stated game target."""
    parse_ts(starts_at, "starts_at")
    if match_format not in FORMATS:
        raise ValidationError(f"format must be one of {', '.join(FORMATS)}")
    with store.transaction():
        return store.add(
            "pkl_matches",
            court_id=court_id,
            player_id=player_id,
            opponent_id=opponent_id,
            starts_at=starts_at,
            format=match_format,
            target_points=target_points,
            member_kind=member_kind,
            fee_cents=match_fee_cents(member_kind),
        )


def start_match(store: Store, match_id: int) -> Record:
    """First serve: the match goes live."""
    with store.transaction():
        match = store.get("pkl_matches", match_id)
        if match["status"] != "scheduled":
            raise ConflictError(f"match #{match_id} is {match['status']}")
        return store.transition("pkl_matches", match_id, "playing")


def record_game(
    store: Store, match_id: int, points: int, opponent_points: int, played_at: str
) -> Record:
    """Record one finished game and close the match if it decides it.

    Games won are counted in SQL from the recorded games, and
    the second game a side takes finishes the match in the
    same transaction that records it.
    """
    parse_ts(played_at, "played_at")
    with store.transaction():
        match = store.get("pkl_matches", match_id)
        if match["status"] != "playing":
            raise ConflictError(f"match #{match_id} is not playing: {match['status']}")
        winner = validate_final_score(points, opponent_points, int(match["target_points"]))
        taken = store.count("pkl_games", {"match_id": match_id, "status": "recorded"})
        row = store.add(
            "pkl_games",
            match_id=match_id,
            game_number=taken + 1,
            points=points,
            opponent_points=opponent_points,
            target_points=int(match["target_points"]),
            played_at=played_at,
        )
        games = store.list(
            "pkl_games", where={"match_id": match_id, "status": "recorded"}, order="game_number"
        )
        won = sum(1 for game in games if int(game["points"]) > int(game["opponent_points"]))
        lost = len(games) - won
        closed = won >= GAMES_TO_WIN_MATCH or lost >= GAMES_TO_WIN_MATCH
        totals = {"games_won": won, "opponent_games": lost}
        if closed:
            store.transition("pkl_matches", match_id, "finished", totals)
        else:
            store.patch("pkl_matches", match_id, **totals)
    row["game_winner"] = winner
    row["games_won"] = won
    row["opponent_games"] = lost
    row["match_closed"] = 1 if closed else 0
    return row


def record_rally(store: Store, match_id: int, rally_winner: str, played_at: str) -> Record:
    """Score one rally of the current game under side-out rules.

    The serving side and server number are derived by replaying
    the rally book, never taken from the caller, and the rally
    validator replays the same book before the row lands, so
    the rotation cannot be talked around at the net.
    """
    parse_ts(played_at, "played_at")
    with store.transaction():
        match = store.get("pkl_matches", match_id)
        if match["status"] != "playing":
            raise ConflictError(f"match #{match_id} is {match['status']}")
        prior = store.list(
            "pkl_rallies",
            where={"match_id": match_id, "status": "recorded"},
            order="rally_number",
        )
        serving, server = "us", 1
        points = {"us": 0, "them": 0}
        for earlier in prior:
            if earlier["rally_winner"] == serving:
                points[serving] += 1
            serving, server = next_serve(
                serving, server, str(earlier["rally_winner"]), str(match["format"])
            )
        if rally_winner == serving:
            points[serving] += 1
        row = store.add(
            "pkl_rallies",
            match_id=match_id,
            rally_number=len(prior) + 1,
            serving_side=serving,
            server_number=server,
            rally_winner=rally_winner,
            points=points["us"],
            opponent_points=points["them"],
            played_at=played_at,
        )
        following_side, following_server = next_serve(
            serving, server, rally_winner, str(match["format"])
        )
    row["next_serving_side"] = following_side
    row["next_server_number"] = following_server
    row["score_call"] = score_call(points["us"], points["them"], following_server)
    winner = game_winner(points["us"], points["them"], int(match["target_points"]))
    row["game_winner"] = winner or ""
    return row


def cancel_match(store: Store, match_id: int, cancelled_at: str) -> Record:
    """Cancel before the first serve, refunding by notice."""
    parse_ts(cancelled_at, "cancelled_at")
    with store.transaction():
        match = store.get("pkl_matches", match_id)
        if match["status"] != "scheduled":
            raise ConflictError(f"match #{match_id} cannot cancel: {match['status']}")
        refund = cancellation_refund_cents(
            int(match["fee_cents"]), str(match["starts_at"]), cancelled_at
        )
        return store.transition("pkl_matches", match_id, "cancelled", {"refund_cents": refund})


def match_position(store: Store, match_id: int) -> Record:
    """One match's games, rallies, and current score call."""
    match = store.get("pkl_matches", match_id)
    latest = store.latest(
        "pkl_rallies", where={"match_id": match_id, "status": "recorded"}, order="rally_number"
    )
    return {
        "match": match,
        "games_recorded": store.count("pkl_games", {"match_id": match_id, "status": "recorded"}),
        "rallies_recorded": store.count(
            "pkl_rallies", {"match_id": match_id, "status": "recorded"}
        ),
        "points": int(latest["points"]) if latest else 0,
        "opponent_points": int(latest["opponent_points"]) if latest else 0,
    }


def player_position(store: Store, player_id: int) -> Record:
    """One player's matches and rating band, counted in SQL."""
    player = store.get("pkl_players", player_id)
    return {
        "player": player,
        "rating_band": rating_band(int(player["rating_hundredths"])),
        "matches": store.count("pkl_matches", {"player_id": player_id})
        + store.count("pkl_matches", {"opponent_id": player_id}),
        "matches_finished": store.count(
            "pkl_matches", {"player_id": player_id, "status": "finished"}
        )
        + store.count("pkl_matches", {"opponent_id": player_id, "status": "finished"}),
    }


def pickleball_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Courts, players, matches, games, and rallies in a window."""
    window = store.window(start, end)
    return {
        "courts_by_surface": store.group_counts("pkl_courts", "surface", choices=SURFACES),
        "players_active": store.count("pkl_players", {"status": "active"}),
        "paddles_in_service": store.count("pkl_paddles", {"status": "in_service"}),
        "matches": window.count("pkl_matches", "starts_at"),
        "matches_by_format": store.group_counts("pkl_matches", "format", choices=FORMATS),
        "games": window.count("pkl_games", "played_at"),
        "rallies": window.count("pkl_rallies", "played_at"),
        "fees_cents": store.sum_field(
            "pkl_matches", "fee_cents", {"status": ("scheduled", "playing", "finished")}
        ),
        "member_kinds": list(MEMBER_KINDS),
    }
