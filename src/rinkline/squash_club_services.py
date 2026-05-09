"""Service layer for squash_club: transactional domain logic.

Games, tins, appeals, and specs live in ``squash_club_domain``;
this module keeps courts, players, rackets, matches, games, and
appeals, closing a match in the transaction that records its
deciding game and moving ratings with it.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.squash_club_domain import (
    APPEAL_KINDS,
    COURT_KINDS,
    COURT_WIDTH_MM,
    GRADES,
    MATCH_STATUSES,
    MEMBER_KINDS,
    TIN_HEIGHT_MM,
    appeal_point,
    cancellation_refund_cents,
    games_to_win,
    match_fee_cents,
    rating_delta,
    valid_final_score,
)
from rinkline.store import Record, Store


def add_court(store: Store, code: str, name: str, court_kind: str) -> Record:
    """Register a court; tin and width follow the court kind."""
    if court_kind not in COURT_KINDS:
        raise ValidationError(f"court_kind must be one of {', '.join(COURT_KINDS)}")
    return store.add(
        "squash_courts",
        code=code,
        name=name,
        court_kind=court_kind,
        tin_height_mm=TIN_HEIGHT_MM[court_kind],
        width_mm=COURT_WIDTH_MM[court_kind],
    )


def add_player(store: Store, code: str, name: str, email: str, rating: int, grade: str) -> Record:
    """Register a player by rating and pennant grade."""
    if grade not in GRADES:
        raise ValidationError(f"grade must be one of {', '.join(GRADES)}")
    return store.add(
        "squash_players", code=code, name=name, email=email, rating=rating, grade=grade
    )


def add_racket(
    store: Store,
    code: str,
    owner_name: str,
    head_area_sq_cm: int,
    length_mm: int,
    string_tension_lb: int,
) -> Record:
    """Register a racket; head and frame legality is on the row."""
    return store.add(
        "squash_rackets",
        code=code,
        owner_name=owner_name,
        head_area_sq_cm=head_area_sq_cm,
        length_mm=length_mm,
        string_tension_lb=string_tension_lb,
    )


def schedule_match(
    store: Store,
    court_id: int,
    player_one_id: int,
    player_two_id: int,
    member_kind: str,
    best_of: int,
    starts_at: str,
) -> Record:
    """Schedule a match on an in-service court."""
    parse_ts(starts_at, "starts_at")
    with store.transaction():
        court = store.get("squash_courts", court_id)
        return store.add(
            "squash_matches",
            court_id=court_id,
            player_one_id=player_one_id,
            player_two_id=player_two_id,
            best_of=best_of,
            member_kind=member_kind,
            starts_at=starts_at,
            fee_cents=match_fee_cents(str(court["court_kind"]), best_of, member_kind),
        )


def start_match(store: Store, match_id: int) -> Record:
    """Move a scheduled match onto the court."""
    with store.transaction():
        match = store.get("squash_matches", match_id)
        if match["status"] != "scheduled":
            raise ConflictError(f"match #{match_id} is {match['status']}")
        return store.transition("squash_matches", match_id, "playing")


def _move_ratings(store: Store, winner_id: int, loser_id: int) -> int:
    """Shift rating points from loser to winner, clamped to the scale."""
    ratings = {
        player_id: int(store.get("squash_players", player_id)["rating"])
        for player_id in (winner_id, loser_id)
    }
    delta = rating_delta(ratings[winner_id], ratings[loser_id])
    store.patch("squash_players", winner_id, rating=min(3_000, ratings[winner_id] + delta))
    store.patch("squash_players", loser_id, rating=max(0, ratings[loser_id] - delta))
    return delta


def record_game(
    store: Store, match_id: int, points_one: int, points_two: int, minutes: int, at: str
) -> Record:
    """Record a finished game; a deciding game closes the match.

    Games arrive in number order under a score a game can end
    on. When either player reaches the games needed, the match
    finishes and ratings move in the same transaction.
    """
    parse_ts(at, "played_at")
    if not valid_final_score(points_one, points_two):
        raise ValidationError(f"{points_one}-{points_two} is not a finished game score")
    with store.transaction():
        match = store.get_in("squash_matches", match_id, ("playing",), "match")
        sides = (int(match["player_one_id"]), int(match["player_two_id"]))
        winner_id = sides[0] if points_one > points_two else sides[1]
        tally = [int(match["games_one"]), int(match["games_two"])]
        tally[0 if points_one > points_two else 1] += 1
        row = store.add(
            "squash_games",
            match_id=match_id,
            game_number=store.count("squash_games", {"match_id": match_id, "status": "recorded"})
            + 1,
            points_one=points_one,
            points_two=points_two,
            winner_id=winner_id,
            minutes_played=minutes,
            played_at=at,
        )
        delta = 0
        if max(tally) >= games_to_win(int(match["best_of"])):
            loser_id = sides[1] if winner_id == sides[0] else sides[0]
            delta = _move_ratings(store, winner_id, loser_id)
            store.transition(
                "squash_matches",
                match_id,
                "finished",
                {"games_one": tally[0], "games_two": tally[1], "winner_id": winner_id},
            )
        else:
            store.patch("squash_matches", match_id, games_one=tally[0], games_two=tally[1])
    row["games_one"], row["games_two"] = tally
    row["match_winner_id"] = winner_id if delta else 0
    row["rating_delta"] = delta
    return row


def record_appeal(
    store: Store,
    match_id: int,
    appellant_id: int,
    kind: str,
    rally_score_one: int,
    rally_score_two: int,
    decided_at: str,
) -> Record:
    """Record a let/stroke decision against a live match.

    The point delta is computed from the outcome, never typed:
    a stroke is a point to the appellant, a let replays the
    rally for no point, and a no-let stands against them.
    """
    parse_ts(decided_at, "decided_at")
    with store.transaction():
        return store.add(
            "squash_appeals",
            match_id=match_id,
            appellant_id=appellant_id,
            kind=kind,
            point_delta=appeal_point(kind),
            rally_score_one=rally_score_one,
            rally_score_two=rally_score_two,
            decided_at=decided_at,
        )


def cancel_squash_match(store: Store, match_id: int, cancelled_at: str) -> Record:
    """Cancel a squash match for its notice-ladder refund."""
    parse_ts(cancelled_at, "cancelled_at")
    with store.transaction():
        match = store.get("squash_matches", match_id)
        if match["status"] not in ("scheduled", "playing"):
            raise ConflictError(f"match #{match_id} already {match['status']}")
        refund = cancellation_refund_cents(
            int(match["fee_cents"]), str(match["starts_at"]), cancelled_at
        )
        return store.transition("squash_matches", match_id, "cancelled", {"refund_cents": refund})


def player_position(store: Store, player_id: int) -> Record:
    """One player's matches, games, points, and appeals, in SQL."""
    player = store.get("squash_players", player_id)
    as_one = tuple(
        int(row["id"]) for row in store.list("squash_matches", where={"player_one_id": player_id})
    )
    as_two = tuple(
        int(row["id"]) for row in store.list("squash_matches", where={"player_two_id": player_id})
    )
    points_won = (
        store.sum_field("squash_games", "points_one", {"match_id": as_one, "status": "recorded"})
        if as_one
        else 0
    ) + (
        store.sum_field("squash_games", "points_two", {"match_id": as_two, "status": "recorded"})
        if as_two
        else 0
    )
    return {
        "player": player,
        "matches_finished": store.count(
            "squash_matches", {"player_one_id": player_id, "status": "finished"}
        )
        + store.count("squash_matches", {"player_two_id": player_id, "status": "finished"}),
        "wins": store.count("squash_matches", {"winner_id": player_id, "status": "finished"}),
        "games_won": store.count("squash_games", {"winner_id": player_id, "status": "recorded"}),
        "points_won": points_won,
        "appeals_by_kind": {
            kind: store.count(
                "squash_appeals",
                {"appellant_id": player_id, "kind": kind, "status": "recorded"},
            )
            for kind in APPEAL_KINDS
        },
        "appeal_points": store.sum_field(
            "squash_appeals", "point_delta", {"appellant_id": player_id, "status": "recorded"}
        ),
    }


def court_position(store: Store, court_id: int) -> Record:
    """One court's matches, games, appeals, and fees, in SQL."""
    court = store.get("squash_courts", court_id)
    match_ids = tuple(
        int(row["id"]) for row in store.list("squash_matches", where={"court_id": court_id})
    )
    return {
        "court": court,
        "matches_finished": store.count(
            "squash_matches", {"court_id": court_id, "status": "finished"}
        ),
        "matches_scheduled": store.count(
            "squash_matches", {"court_id": court_id, "status": "scheduled"}
        ),
        "games": store.count("squash_games", {"match_id": match_ids, "status": "recorded"})
        if match_ids
        else 0,
        "appeals": store.count("squash_appeals", {"match_id": match_ids, "status": "recorded"})
        if match_ids
        else 0,
        "fees_cents": store.sum_field(
            "squash_matches",
            "fee_cents",
            {"court_id": court_id, "status": ("scheduled", "playing", "finished")},
        ),
    }


def squash_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Courts, matches, fees, games, and appeals in a window."""
    window = store.window(start, end)
    return {
        "courts_in_service": store.count("squash_courts", {"status": "in_service"}),
        "courts_by_kind": store.group_counts("squash_courts", "court_kind", choices=COURT_KINDS),
        "players_by_grade": store.group_counts("squash_players", "grade", choices=GRADES),
        "matches": window.count("squash_matches", "starts_at"),
        "matches_by_status": store.group_counts("squash_matches", "status", choices=MATCH_STATUSES),
        "fees_cents": store.sum_field(
            "squash_matches", "fee_cents", {"status": ("scheduled", "playing", "finished")}
        ),
        "games": window.count("squash_games", "played_at"),
        "appeals_by_kind": store.group_counts("squash_appeals", "kind", choices=APPEAL_KINDS),
        "rackets_in_bag": store.count("squash_rackets", {"status": "in_bag"}),
        "member_kinds": list(MEMBER_KINDS),
    }
