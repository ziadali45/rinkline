"""Service layer for badminton_club: transactional domain logic.

Scoring, shuttle speeds, tension bands, and fees live in
``badminton_club_scoring`` (specs in ``badminton_club_domain``); this module keeps courts,
bookings, matches, games, and rackets, with the match winner
counted in SQL inside the game transaction so a third game
can never follow a two-game sweep.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.badminton_club_scoring import (
    COURT_SURFACES,
    GAMES_TO_WIN,
    MATCH_FORMATS,
    cancellation_refund_cents,
    court_fee_cents,
    game_winner,
    ladder_points,
    peak_band,
    shuttles_grams,
)
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store


def add_court(store: Store, code: str, name: str, surface: str, net_height_mm: int) -> Record:
    """Register a court; the net must sit at playing height."""
    if not 1_500 <= net_height_mm <= 1_560:
        raise ValidationError("net height sits outside the playing band")
    return store.add(
        "badminton_courts",
        code=code,
        name=name,
        surface=surface,
        net_height_mm=net_height_mm,
    )


def book_court(store: Store, court_id: int, booked_by: str, starts_at: str, ends_at: str) -> Record:
    """Book a court; the fee follows the peak band it starts in."""
    starts = parse_ts(starts_at, "starts_at")
    ends = parse_ts(ends_at, "ends_at")
    minutes = int((ends - starts).total_seconds()) // 60
    with store.transaction():
        row = store.add(
            "badminton_bookings",
            court_id=court_id,
            booked_by=booked_by,
            starts_at=starts_at,
            ends_at=ends_at,
            fee_cents=court_fee_cents(starts_at, minutes),
        )
    row["peak_band"] = peak_band(starts_at)
    row["minutes"] = minutes
    return row


def cancel_booking(store: Store, booking_id: int, cancelled_at: str) -> Record:
    """Cancel a court booking for its notice-ladder refund."""
    parse_ts(cancelled_at, "cancelled_at")
    with store.transaction():
        booking = store.get("badminton_bookings", booking_id)
        if booking["status"] != "booked":
            raise ConflictError(f"booking #{booking_id} is {booking['status']}")
        refund = cancellation_refund_cents(
            int(booking["fee_cents"]), str(booking["starts_at"]), cancelled_at
        )
        return store.transition(
            "badminton_bookings", booking_id, "cancelled", {"refund_cents": refund}
        )


def start_match(
    store: Store, booking_id: int, match_format: str, home_name: str, away_name: str
) -> Record:
    """Start the one match a booked court hosts."""
    with store.transaction():
        return store.add(
            "badminton_matches",
            booking_id=booking_id,
            match_format=match_format,
            home_name=home_name,
            away_name=away_name,
        )


def record_game(
    store: Store, match_id: int, game_number: int, home_points: int, away_points: int
) -> Record:
    """Record a finished game; two games settle the match."""
    winner = game_winner(home_points, away_points)
    if winner is None:
        raise ValidationError(f"{home_points}-{away_points} has no winner yet")
    with store.transaction():
        row = store.add(
            "badminton_games",
            match_id=match_id,
            game_number=game_number,
            home_points=home_points,
            away_points=away_points,
            winner=winner,
        )
        won = store.count(
            "badminton_games",
            {"match_id": match_id, "winner": winner, "status": "recorded"},
        )
        row["games_won_by_winner"] = won
        if won >= GAMES_TO_WIN:
            match = store.transition("badminton_matches", match_id, "completed", {"winner": winner})
            row["match_status"] = match["status"]
        else:
            row["match_status"] = "playing"
    return row


def use_shuttles(store: Store, match_id: int, shuttles_used: int) -> Record:
    """Settle how many feather shuttles a match consumed."""
    with store.transaction():
        match = store.get("badminton_matches", match_id)
        if match["status"] == "walkover":
            raise ConflictError("a walkover uses no shuttles")
        row = store.update("badminton_matches", match_id, {"shuttles_used": shuttles_used})
    row["shuttles_grams"] = shuttles_grams(shuttles_used)
    return row


def add_racket(
    store: Store, code: str, owner_name: str, grade: str, tension_lbs: int, strung_at: str
) -> Record:
    """Register a racket strung inside its grade band."""
    parse_ts(strung_at, "strung_at")
    return store.add(
        "badminton_rackets",
        code=code,
        owner_name=owner_name,
        grade=grade,
        tension_lbs=tension_lbs,
        strung_at=strung_at,
    )


def restring_racket(store: Store, racket_id: int, tension_lbs: int, strung_at: str) -> Record:
    """Restring a racket; the new tension revalidates in store."""
    parse_ts(strung_at, "strung_at")
    with store.transaction():
        racket = store.get("badminton_rackets", racket_id)
        if racket["status"] == "retired":
            raise ConflictError(f"racket {racket['code']} is retired")
        return store.update(
            "badminton_rackets",
            racket_id,
            {"tension_lbs": tension_lbs, "strung_at": strung_at},
        )


def court_position(store: Store, court_id: int) -> Record:
    """One court's bookings and fees, summed in SQL."""
    court = store.get("badminton_courts", court_id)
    return {
        "court": court,
        "bookings": store.count(
            "badminton_bookings", {"court_id": court_id, "status": ("booked", "checked_in")}
        ),
        "fees_cents": store.sum_field(
            "badminton_bookings",
            "fee_cents",
            {"court_id": court_id, "status": ("booked", "checked_in")},
        ),
        "refunds_cents": store.sum_field(
            "badminton_bookings", "refund_cents", {"court_id": court_id, "status": "cancelled"}
        ),
    }


def match_position(store: Store, match_id: int) -> Record:
    """One match's games, rally totals, and ladder points."""
    match = store.get("badminton_matches", match_id)
    home_games = store.count(
        "badminton_games", {"match_id": match_id, "winner": "home", "status": "recorded"}
    )
    away_games = store.count(
        "badminton_games", {"match_id": match_id, "winner": "away", "status": "recorded"}
    )
    home_points = store.sum_field(
        "badminton_games", "home_points", {"match_id": match_id, "status": "recorded"}
    )
    away_points = store.sum_field(
        "badminton_games", "away_points", {"match_id": match_id, "status": "recorded"}
    )
    return {
        "match": match,
        "games": store.list(
            "badminton_games",
            where={"match_id": match_id, "status": "recorded"},
            order="game_number",
        ),
        "home_games": home_games,
        "away_games": away_games,
        "home_points": home_points,
        "away_points": away_points,
        "home_ladder_points": ladder_points(home_games, away_games, home_points - away_points),
        "away_ladder_points": ladder_points(away_games, home_games, away_points - home_points),
    }


def badminton_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Courts, bookings, matches, and fees in an explicit window."""
    window = store.window(start, end)
    return {
        "courts_by_surface": store.group_counts(
            "badminton_courts", "surface", choices=COURT_SURFACES
        ),
        "bookings": window.count("badminton_bookings", "starts_at"),
        "matches_by_format": store.group_counts(
            "badminton_matches", "match_format", choices=MATCH_FORMATS
        ),
        "matches_completed": store.count("badminton_matches", {"status": "completed"}),
        "fees_cents": store.sum_field(
            "badminton_bookings", "fee_cents", {"status": ("booked", "checked_in")}
        ),
        "shuttles_used": store.sum_field(
            "badminton_matches", "shuttles_used", {"status": "completed"}
        ),
    }


def player_matches(store: Store, player_name: str) -> Record:
    """One player's matches on either side, counted in SQL.

    The counts are one bound aggregate over both sides (a player
    named on both sides of one match counts on each, exactly as
    the two list reads summed), and the match rows themselves are
    one UNION ALL of the two sides in id order instead of two
    loads merged and sorted in Python.
    """
    totals = store.conn.execute(
        "SELECT"
        " COALESCE(SUM(CASE WHEN lower(home_name) = lower(?) THEN 1 ELSE 0 END), 0)"
        " AS home_matches,"
        " COALESCE(SUM(CASE WHEN lower(away_name) = lower(?) THEN 1 ELSE 0 END), 0)"
        " AS away_matches,"
        " COALESCE(SUM(CASE WHEN lower(home_name) = lower(?)"
        " AND status = 'completed' THEN 1 ELSE 0 END), 0)"
        " + COALESCE(SUM(CASE WHEN lower(away_name) = lower(?)"
        " AND status = 'completed' THEN 1 ELSE 0 END), 0) AS completed"
        " FROM badminton_matches"
        " WHERE lower(home_name) = lower(?) OR lower(away_name) = lower(?)",
        (player_name,) * 6,
    ).fetchone()
    rows = store.conn.execute(
        "SELECT * FROM ("
        " SELECT * FROM badminton_matches WHERE lower(home_name) = lower(?)"
        " UNION ALL"
        " SELECT * FROM badminton_matches WHERE lower(away_name) = lower(?)"
        ") ORDER BY id",
        (player_name, player_name),
    )
    return {
        "player_name": player_name,
        "home_matches": int(totals["home_matches"]),
        "away_matches": int(totals["away_matches"]),
        "matches": [dict(row) for row in rows],
        "completed": int(totals["completed"]),
    }
