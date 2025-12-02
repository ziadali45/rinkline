"""Service layer for the darts league: matches played visit by visit.

Constants, dart arithmetic, validators, and specs live in
``darts_league_domain``; practice, fines, positions, and
standings live in ``darts_league_reports``, re-exported here.
"""

from __future__ import annotations

from rinkline.darts_league_domain import (
    WEAR_PASS_BP,
    board_geometry_ok,
    checkout_possible,
    checkout_route,
    dart_points,
    match_fee_cents,
    visit_outcome,
)
from rinkline.darts_league_reports import _legs_won as _legs_won
from rinkline.darts_league_reports import darts_summary as darts_summary
from rinkline.darts_league_reports import issue_fine as issue_fine
from rinkline.darts_league_reports import match_position as match_position
from rinkline.darts_league_reports import matches_due as matches_due
from rinkline.darts_league_reports import player_position as player_position
from rinkline.darts_league_reports import quote_darts as quote_darts
from rinkline.darts_league_reports import record_practice as record_practice
from rinkline.darts_league_reports import settle_fine as settle_fine
from rinkline.darts_league_reports import standings as standings
from rinkline.errors import ValidationError
from rinkline.store import Record, Store


def schedule_match(
    store: Store,
    board_id: int,
    home_player_id: int,
    away_player_id: int,
    starts_at: str,
    ends_at: str,
    start_score: int,
    legs_to_win: int,
) -> Record:
    """Book a board for a match; fee follows the home division."""
    home = store.get("darts_players", home_player_id)
    fee = match_fee_cents(str(home["division"]), legs_to_win)
    row = store.add(
        "darts_matches",
        board_id=board_id,
        home_player_id=home_player_id,
        away_player_id=away_player_id,
        starts_at=starts_at,
        ends_at=ends_at,
        start_score=start_score,
        legs_to_win=legs_to_win,
        fee_cents=fee,
    )
    return row


def _open_leg(store: Store, match: Record, leg_number: int, starter_id: int) -> Record:
    return store.add(
        "darts_legs",
        match_id=int(match["id"]),
        leg_number=leg_number,
        starter_id=starter_id,
        home_remaining=int(match["start_score"]),
        away_remaining=int(match["start_score"]),
    )


def start_match(store: Store, match_id: int) -> Record:
    """Start a scheduled match and open leg one, home to throw."""
    match = store.get_in("darts_matches", match_id, ("scheduled",), "darts match")
    with store.transaction():
        row = store.transition("darts_matches", match_id, "in_progress")
        leg = _open_leg(store, match, 1, int(match["home_player_id"]))
    row["leg_id"] = leg["id"]
    row["leg_number"] = 1
    return row


def cancel_match(store: Store, match_id: int) -> Record:
    """Cancel a match that has not produced a winner."""
    return store.transition("darts_matches", match_id, "cancelled")


def record_visit(
    store: Store,
    leg_id: int,
    player_id: int,
    thrown_at: str,
    segments: tuple[int, ...],
    multipliers: tuple[int, ...],
    checkout_double: bool,
) -> Record:
    """Record three darts; busts, checkouts, legs, match settle.

    The visit, the leg remaining, and any leg or match
    completion move in one transaction, so the scoreboard can
    never show a checkout the leg table has not recorded.
    """
    if len(segments) != 3 or len(multipliers) != 3:
        raise ValidationError("a visit is exactly three segments and three multipliers")
    leg = store.get("darts_legs", leg_id)
    match = store.get("darts_matches", int(leg["match_id"]))
    total = sum(dart_points(seg, mult) for seg, mult in zip(segments, multipliers, strict=True))
    home_id = int(match["home_player_id"])
    remaining = int(leg["home_remaining"] if player_id == home_id else leg["away_remaining"])
    after, bust, checkout = visit_outcome(remaining, total, checkout_double)
    fields = {
        f"dart{n}_{kind}": value
        for n, (seg, mult) in enumerate(zip(segments, multipliers, strict=True), start=1)
        for kind, value in (("segment", seg), ("multiplier", mult))
    }
    with store.transaction():
        row = store.add(
            "darts_visits",
            leg_id=leg_id,
            player_id=player_id,
            thrown_at=thrown_at,
            total=total,
            remaining_after=after,
            checkout_double=checkout_double,
            bust=bust,
            **fields,
        )
        side = "home_remaining" if player_id == home_id else "away_remaining"
        store.patch("darts_legs", leg_id, **{side: after})
        if checkout:
            store.patch("darts_legs", leg_id, winner_id=player_id)
            store.transition("darts_legs", leg_id, "completed")
            won = _legs_won(store, int(match["id"]), player_id)
            if won >= int(match["legs_to_win"]):
                store.patch("darts_matches", int(match["id"]), winner_id=player_id)
                store.transition("darts_matches", int(match["id"]), "completed")
                row["match_winner_id"] = player_id
            else:
                # Leg starters alternate whoever took the leg.
                starter = int(leg["starter_id"])
                next_starter = int(match["away_player_id"]) if starter == home_id else home_id
                following = _open_leg(store, match, int(leg["leg_number"]) + 1, next_starter)
                row["next_leg_id"] = following["id"]
            row["legs_won"] = won
    row["bust"] = bust
    row["checkout"] = checkout
    row["checkout_possible"] = checkout_possible(after) if after else False
    if after and checkout_possible(after):
        row["suggested_route"] = list(checkout_route(after))
    return row


def abandon_leg(store: Store, leg_id: int) -> Record:
    """Abandon a leg in progress, e.g. a board fault mid-leg."""
    return store.transition("darts_legs", leg_id, "abandoned")


def inspect_board(
    store: Store,
    board_id: int,
    checked_at: str,
    checker_name: str,
    wear_bp: int,
    bull_height_mm: int,
    oche_mm: int,
) -> Record:
    """Inspect a board; a failure sidelines it, a pass returns it."""
    passed = wear_bp >= WEAR_PASS_BP and board_geometry_ok(bull_height_mm, oche_mm)
    board = store.get("darts_boards", board_id)
    with store.transaction():
        row = store.add(
            "darts_inspections",
            board_id=board_id,
            checked_at=checked_at,
            checker_name=checker_name,
            wear_bp=wear_bp,
            bull_height_mm=bull_height_mm,
            oche_mm=oche_mm,
            passed=1 if passed else 0,
        )
        if not passed and board["status"] in ("available", "in_use"):
            store.transition("darts_boards", board_id, "under_repair")
        if passed and board["status"] == "under_repair":
            store.transition("darts_boards", board_id, "available")
    row["board_status"] = store.get("darts_boards", board_id)["status"]
    return row
