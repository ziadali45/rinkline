"""Service layer for cricket_club: transactional logic.

Legal-ball, extras, and rate rules live in
``cricket_club_domain``; this module keeps pitches, players,
teams, matches, deliveries, and kit bags, closing an innings in
the transaction that bowls its last legal ball or takes its
tenth wicket.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.cricket_club_domain import (
    BALLS_PER_OVER,
    MEMBER_KINDS,
    PLAYER_ROLES,
    SURFACES,
    WICKETS_PER_INNINGS,
    cancellation_refund_cents,
    delivery_runs,
    is_legal_ball,
    match_fee_cents,
    over_notation,
    run_rate_hundredths,
)
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store


def add_pitch(store: Store, code: str, name: str, surface: str) -> Record:
    """Register a pitch by its surface."""
    if surface not in SURFACES:
        raise ValidationError(f"surface must be one of {', '.join(SURFACES)}")
    return store.add("cri_pitches", code=code, name=name, surface=surface)


def add_player(store: Store, code: str, name: str, email: str, role: str) -> Record:
    """Register a player by their role in the side."""
    if role not in PLAYER_ROLES:
        raise ValidationError(f"role must be one of {', '.join(PLAYER_ROLES)}")
    return store.add("cri_players", code=code, name=name, email=email, role=role)


def add_team(store: Store, code: str, name: str, captain_name: str) -> Record:
    """Register a side under its captain."""
    return store.add("cri_teams", code=code, name=name, captain_name=captain_name)


def add_kit_bag(store: Store, code: str, pads_pairs: int, helmets: int) -> Record:
    """Register a shared kit bag by pads and helmets."""
    return store.add("cri_kit_bags", code=code, pads_pairs=pads_pairs, helmets=helmets)


def schedule_match(
    store: Store,
    pitch_id: int,
    team_id: int,
    opponent_name: str,
    starts_at: str,
    overs_limit: int,
    member_kind: str,
) -> Record:
    """Book a limited-overs match on a pitch."""
    parse_ts(starts_at, "starts_at")
    with store.transaction():
        return store.add(
            "cri_matches",
            pitch_id=pitch_id,
            team_id=team_id,
            opponent_name=opponent_name,
            starts_at=starts_at,
            overs_limit=overs_limit,
            member_kind=member_kind,
            fee_cents=match_fee_cents(member_kind),
        )


def start_match(store: Store, match_id: int) -> Record:
    """Toss done: the innings goes live."""
    with store.transaction():
        match = store.get("cri_matches", match_id)
        if match["status"] != "scheduled":
            raise ConflictError(f"match #{match_id} is {match['status']}")
        return store.transition("cri_matches", match_id, "playing")


def record_ball(
    store: Store,
    match_id: int,
    bowler_id: int,
    batter_id: int,
    runs_off_bat: int,
    extras_kind: str,
    extra_runs: int,
    wicket: int,
    bowled_at: str,
) -> Record:
    """Score one delivery and close the innings if it ends it.

    The over and ball numbers are derived from the legal-ball
    count in SQL, so a wide is re-bowled at the same ball number
    rather than advancing the over. Totals are summed in SQL
    after the delivery lands, and the tenth wicket or the last
    legal ball finishes the match in the same transaction.
    """
    parse_ts(bowled_at, "bowled_at")
    if wicket not in (0, 1):
        raise ValidationError("wicket must be 0 or 1")
    total = delivery_runs(runs_off_bat, extras_kind, extra_runs)
    legal = 1 if is_legal_ball(extras_kind) else 0
    with store.transaction():
        match = store.get("cri_matches", match_id)
        if match["status"] != "playing":
            raise ConflictError(f"match #{match_id} is {match['status']}")
        bowled_legal = store.sum_field(
            "cri_balls", "legal_ball", {"match_id": match_id, "status": "recorded"}
        )
        row = store.add(
            "cri_balls",
            match_id=match_id,
            over_number=bowled_legal // BALLS_PER_OVER + 1,
            ball_in_over=bowled_legal % BALLS_PER_OVER + 1,
            bowler_id=bowler_id,
            batter_id=batter_id,
            runs_off_bat=runs_off_bat,
            extras_kind=extras_kind,
            extra_runs=extra_runs,
            wicket=wicket,
            total_runs=total,
            legal_ball=legal,
            bowled_at=bowled_at,
        )
        runs = store.sum_field(
            "cri_balls", "total_runs", {"match_id": match_id, "status": "recorded"}
        )
        wickets = store.sum_field(
            "cri_balls", "wicket", {"match_id": match_id, "status": "recorded"}
        )
        legal_balls = bowled_legal + legal
        closed = (
            wickets >= WICKETS_PER_INNINGS
            or legal_balls >= int(match["overs_limit"]) * BALLS_PER_OVER
        )
        totals = {"runs": runs, "wickets": wickets, "legal_balls": legal_balls}
        if closed:
            store.transition("cri_matches", match_id, "finished", totals)
        else:
            store.patch("cri_matches", match_id, **totals)
    row["runs"] = runs
    row["wickets"] = wickets
    row["overs"] = over_notation(legal_balls)
    row["run_rate_hundredths"] = run_rate_hundredths(runs, legal_balls) if legal_balls else 0
    row["innings_closed"] = 1 if closed else 0
    return row


def cancel_match(store: Store, match_id: int, cancelled_at: str) -> Record:
    """Cancel before the toss, refunding by notice."""
    parse_ts(cancelled_at, "cancelled_at")
    with store.transaction():
        match = store.get("cri_matches", match_id)
        if match["status"] != "scheduled":
            raise ConflictError(f"match #{match_id} is already {match['status']}")
        refund = cancellation_refund_cents(
            int(match["fee_cents"]), str(match["starts_at"]), cancelled_at
        )
        return store.transition("cri_matches", match_id, "cancelled", {"refund_cents": refund})


def match_position(store: Store, match_id: int) -> Record:
    """One innings so far: score, overs, rate, and extras split."""
    match = store.get("cri_matches", match_id)
    legal_balls = int(match["legal_balls"])
    return {
        "match": match,
        "overs": over_notation(legal_balls),
        "run_rate_hundredths": (
            run_rate_hundredths(int(match["runs"]), legal_balls) if legal_balls else 0
        ),
        "deliveries": store.count("cri_balls", {"match_id": match_id, "status": "recorded"}),
        "wides": store.count(
            "cri_balls", {"match_id": match_id, "status": "recorded", "extras_kind": "wide"}
        ),
        "no_balls": store.count(
            "cri_balls", {"match_id": match_id, "status": "recorded", "extras_kind": "no_ball"}
        ),
        "boundaries": store.count(
            "cri_balls", {"match_id": match_id, "status": "recorded", "runs_off_bat": (4, 6)}
        ),
    }


def player_position(store: Store, player_id: int) -> Record:
    """One player's runs, wickets taken, and balls faced, in SQL."""
    player = store.get("cri_players", player_id)
    return {
        "player": player,
        "runs_off_bat": store.sum_field(
            "cri_balls", "runs_off_bat", {"batter_id": player_id, "status": "recorded"}
        ),
        "balls_faced": store.count(
            "cri_balls", {"batter_id": player_id, "status": "recorded", "legal_ball": 1}
        ),
        "wickets_taken": store.sum_field(
            "cri_balls", "wicket", {"bowler_id": player_id, "status": "recorded"}
        ),
        "legal_balls_bowled": store.sum_field(
            "cri_balls", "legal_ball", {"bowler_id": player_id, "status": "recorded"}
        ),
    }


def cricket_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Pitches, players, matches, and deliveries in a window."""
    window = store.window(start, end)
    return {
        "pitches_by_surface": store.group_counts("cri_pitches", "surface", choices=SURFACES),
        "players_by_role": store.group_counts("cri_players", "role", choices=PLAYER_ROLES),
        "teams_active": store.count("cri_teams", {"status": "active"}),
        "kit_bags_in_service": store.count("cri_kit_bags", {"status": "in_service"}),
        "matches": window.count("cri_matches", "starts_at"),
        "matches_finished": store.count("cri_matches", {"status": "finished"}),
        "deliveries": window.count("cri_balls", "bowled_at"),
        "runs": store.sum_field("cri_balls", "total_runs", {"status": "recorded"}),
        "wickets": store.sum_field("cri_balls", "wicket", {"status": "recorded"}),
        "fees_cents": store.sum_field(
            "cri_matches", "fee_cents", {"status": ("scheduled", "playing", "finished")}
        ),
        "member_kinds": list(MEMBER_KINDS),
    }
