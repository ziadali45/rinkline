"""Service layer for the darts league: matches played visit by visit.

Constants, dart arithmetic, validators, and specs live in
``darts_league_domain``; this module keeps the functions that
read and write through the store.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.darts_league_domain import (
    BOARD_KINDS,
    BOARD_STATUSES,
    DIVISIONS,
    FINE_STATUSES,
    LEG_STATUSES,
    LOW_REMAINING,
    MATCH_STATUSES,
    PLAYER_STATUSES,
    WEAR_PASS_BP,
    average_x100,
    board_geometry_ok,
    checkout_possible,
    checkout_route,
    dart_points,
    match_fee_cents,
    visit_outcome,
)
from rinkline.errors import ConflictError, ValidationError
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


def _legs_won(store: Store, match_id: int, player_id: int) -> int:
    return store.count(
        "darts_legs", {"match_id": match_id, "winner_id": player_id, "status": "completed"}
    )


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


def record_practice(
    store: Store,
    player_id: int,
    practiced_at: str,
    visits: int,
    points: int,
    checkouts_hit: int,
    checkouts_tried: int,
) -> Record:
    """Log a practice session; impossible tallies refuse."""
    player = store.get("darts_players", player_id)
    if player["status"] != "active":
        raise ConflictError(f"player {player['name']} is {player['status']}")
    if points > visits * 180:
        raise ValidationError("practice points exceed 180 per visit")
    if checkouts_hit > checkouts_tried:
        raise ValidationError("checkouts_hit cannot exceed checkouts_tried")
    row = store.add(
        "darts_practice",
        player_id=player_id,
        practiced_at=practiced_at,
        visits=visits,
        points=points,
        checkouts_hit=checkouts_hit,
        checkouts_tried=checkouts_tried,
    )
    row["average_x100"] = average_x100(points, visits)
    return row


def issue_fine(
    store: Store, match_id: int, player_id: int, reason: str, amount_cents: int, issued_at: str
) -> Record:
    """Fine a player over a match, e.g. a no-show."""
    return store.add(
        "darts_fines",
        match_id=match_id,
        player_id=player_id,
        reason=reason,
        amount_cents=amount_cents,
        issued_at=issued_at,
    )


def settle_fine(store: Store, fine_id: int, target: str) -> Record:
    """Pay or waive an issued fine; settled fines stay settled."""
    if target not in ("paid", "waived"):
        raise ValidationError("a fine settles as paid or waived")
    return store.transition("darts_fines", fine_id, target)


def matches_due(store: Store, at: datetime, within_days: int) -> list[Record]:
    """Scheduled matches starting inside a stated horizon."""
    rows = store.list_due(
        "darts_matches", "starts_at", at, within_days, where={"status": "scheduled"}
    )
    for row in rows:
        row["board_code"] = store.get("darts_boards", int(row["board_id"]))["code"]
        row["home_name"] = store.get("darts_players", int(row["home_player_id"]))["name"]
        row["away_name"] = store.get("darts_players", int(row["away_player_id"]))["name"]
    return rows


def player_position(store: Store, player_id: int) -> Record:
    """Matches, legs, averages, practice, and fines for a player."""
    player = store.get("darts_players", player_id)
    visits = store.list("darts_visits", where={"player_id": player_id, "status": "recorded"})
    # Bust visits scored nothing: their points stay out of the
    # average numerator, but the visit still counts as thrown.
    scoring = [row for row in visits if not int(row["bust"])]
    practice_visits = store.sum_field(
        "darts_practice", "visits", {"player_id": player_id, "status": "recorded"}
    )
    practice_points = store.sum_field(
        "darts_practice", "points", {"player_id": player_id, "status": "recorded"}
    )
    return {
        "player_id": player_id,
        "name": player["name"],
        "division": player["division"],
        "status": player["status"],
        "matches_won": store.count(
            "darts_matches", {"winner_id": player_id, "status": "completed"}
        ),
        "legs_won": store.count("darts_legs", {"winner_id": player_id, "status": "completed"}),
        "visits": len(visits),
        "match_average_x100": (
            average_x100(sum(int(row["total"]) for row in scoring), len(visits)) if visits else None
        ),
        "practice_average_x100": (
            average_x100(practice_points, practice_visits) if practice_visits else None
        ),
        "checkouts_hit": store.sum_field(
            "darts_practice", "checkouts_hit", {"player_id": player_id, "status": "recorded"}
        ),
        "fines_open_cents": store.sum_field(
            "darts_fines", "amount_cents", {"player_id": player_id, "status": "issued"}
        ),
    }


def match_position(store: Store, match_id: int) -> Record:
    """Leg score, current remaining, and visits for one match."""
    match = store.get("darts_matches", match_id)
    legs = store.list("darts_legs", where={"match_id": match_id}, order="leg_number")
    live = next((leg for leg in legs if leg["status"] == "in_progress"), None)
    return {
        "match_id": match_id,
        "status": match["status"],
        "home_name": store.get("darts_players", int(match["home_player_id"]))["name"],
        "away_name": store.get("darts_players", int(match["away_player_id"]))["name"],
        "home_legs": _legs_won(store, match_id, int(match["home_player_id"])),
        "away_legs": _legs_won(store, match_id, int(match["away_player_id"])),
        "legs_to_win": match["legs_to_win"],
        "live_leg_number": live["leg_number"] if live else None,
        "home_remaining": live["home_remaining"] if live else None,
        "away_remaining": live["away_remaining"] if live else None,
        "visits": sum(
            store.count("darts_visits", {"leg_id": int(leg["id"]), "status": "recorded"})
            for leg in legs
        ),
        "fee_cents": match["fee_cents"],
        "winner_id": match["winner_id"],
    }


def standings(store: Store, division: str) -> list[Record]:
    """League table for a division: two points a match win.

    Leg difference breaks ties before legs won, then name, so
    the order is total and repeatable from the same records.
    """
    if division not in DIVISIONS:
        raise ValidationError(f"division must be one of {', '.join(DIVISIONS)}")
    players = store.list("darts_players", where={"division": division}, order="name")
    table: list[Record] = []
    for player in players:
        pid = int(player["id"])
        won = store.count("darts_matches", {"winner_id": pid, "status": "completed"})
        played = store.count(
            "darts_matches", {"home_player_id": pid, "status": "completed"}
        ) + store.count("darts_matches", {"away_player_id": pid, "status": "completed"})
        legs_for = store.count("darts_legs", {"winner_id": pid, "status": "completed"})
        table.append(
            {
                "player_id": pid,
                "name": player["name"],
                "played": played,
                "won": won,
                "lost": played - won,
                "legs_won": legs_for,
                "points": won * 2,
            }
        )
    table.sort(key=lambda row: (-int(row["points"]), -int(row["legs_won"]), str(row["name"])))
    for rank, row in enumerate(table, start=1):
        row["rank"] = rank
    return table


def darts_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Boards, players, matches, visits, and fines in a window."""
    window = store.window(start, end)
    return {
        **store.grouped(
            (
                ("boards_by_kind", "darts_boards", "kind", BOARD_KINDS),
                ("boards_by_status", "darts_boards", "status", BOARD_STATUSES),
                ("players_by_division", "darts_players", "division", DIVISIONS),
                ("players_by_status", "darts_players", "status", PLAYER_STATUSES),
                ("matches_by_status", "darts_matches", "status", MATCH_STATUSES),
                ("legs_by_status", "darts_legs", "status", LEG_STATUSES),
                ("fines_by_status", "darts_fines", "status", FINE_STATUSES),
            )
        ),
        "matches": window.count("darts_matches", "starts_at"),
        "visits": window.count("darts_visits", "thrown_at", status="recorded"),
        "points_scored": window.total("darts_visits", "total", "thrown_at", status="recorded"),
        "fines_open_cents": store.sum_field("darts_fines", "amount_cents", {"status": "issued"}),
        "low_remaining_legs": store.count_compared(
            "darts_legs", "home_remaining", "<=", LOW_REMAINING, where={"status": "in_progress"}
        ),
    }


def quote_darts(remaining: int, division: str, legs_to_win: int) -> Record:
    """Checkout route and match fee for a stated remaining."""
    return {
        "remaining": remaining,
        "checkout_possible": checkout_possible(remaining),
        "route": list(checkout_route(remaining)) if checkout_possible(remaining) else [],
        "match_fee_cents": match_fee_cents(division, legs_to_win),
        "average_x100": average_x100(501, 12),
    }
