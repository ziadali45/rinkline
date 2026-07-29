"""Service layer for netball_club: transactional logic.

Centre-pass alternation, shooter rules, and specs live in
``netball_club_domain``; this module keeps courts, teams,
players, balls, matches, goals, and infringements, settling
league points in the transaction that finishes a match.
"""

from __future__ import annotations

from rinkline import netball_club_domain as domain
from rinkline import store_spec
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store
from rinkline.store_league import goal_totals, goal_voider, record_goal_row


def add_court(store: Store, code: str, name: str, surface: str, indoor: int) -> Record:
    """Register a court by surface and whether it is indoors."""
    store_spec.require_choice("surface", surface, domain.COURT_SURFACES)
    if indoor not in (0, 1):
        raise ValidationError("indoor is 1 for an indoor court, 0 otherwise")
    return store.add("net_courts", code=code, name=name, surface=surface, indoor=indoor)


add_team = store_spec.team_registrar("net_teams")
add_player = store_spec.player_signer("net", domain.POSITIONS)


def add_ball(store: Store, code: str, size: int, grip: str) -> Record:
    """Register a match ball by size and grip."""
    return store.add("net_balls", code=code, size=size, grip=grip)


def schedule_match(
    store: Store,
    court_id: int,
    home_team_id: int,
    away_team_id: int,
    first_centre_pass_team_id: int,
    starts_at: str,
    member_kind: str,
) -> Record:
    """Book a fixture on a court, naming the first centre pass."""
    parse_ts(starts_at, "starts_at")
    return store_spec.schedule_fixture(
        store,
        "net_matches",
        "court_id",
        court_id,
        starts_at,
        member_kind,
        domain.match_fee_cents(member_kind),
        home_team_id,
        away_team_id,
        extra={"first_centre_pass_team_id": first_centre_pass_team_id},
    )


start_match = store_spec.fixture_starter("net_matches", "net_courts", "court_id")


def record_goal(
    store: Store,
    match_id: int,
    team_id: int,
    shooter_id: int,
    centre_pass_team_id: int,
    minute: int,
    scored_at: str,
) -> Record:
    """Record one goal and restate the score.

    The validator pins the quarter from the minute, refuses a
    non-shooter, and checks the centre pass alternated; the
    totals are re-counted in SQL inside the transaction and
    the shooter's register moves in the same write.
    """
    parse_ts(scored_at, "scored_at")
    return record_goal_row(
        store,
        "net",
        match_id,
        shooter_id,
        {
            "team_id": team_id,
            "shooter_id": shooter_id,
            "centre_pass_team_id": centre_pass_team_id,
            "minute": minute,
            "quarter": domain.quarter_of(minute),
            "scored_at": scored_at,
        },
    )


def record_infringement(
    store: Store, match_id: int, player_id: int, kind: str, minute: int, recorded_at: str
) -> Record:
    """Record a contact or obstruction call against a player."""
    parse_ts(recorded_at, "recorded_at")
    store_spec.require_choice("kind", kind, domain.INFRINGEMENT_KINDS)
    with store.transaction():
        return store.add(
            "net_infringements",
            match_id=match_id,
            player_id=player_id,
            kind=kind,
            minute=minute,
            quarter=domain.quarter_of(minute),
            recorded_at=recorded_at,
        )


def finish_match(store: Store, match_id: int) -> Record:
    """Full time: settle league points from the recorded goals."""
    with store.transaction():
        match = store.get("net_matches", match_id)
        if match["status"] != "playing":
            raise ConflictError(f"match #{match_id} is {match['status']}")
        totals = goal_totals(store, "net_goals", match)
        home_points, home_bonus = domain.league_points(totals["home_goals"], totals["away_goals"])
        away_points, away_bonus = domain.league_points(totals["away_goals"], totals["home_goals"])
        row = store.transition(
            "net_matches",
            match_id,
            "finished",
            {
                **totals,
                "home_league_points": home_points,
                "away_league_points": away_points,
            },
        )
    row["home_losing_bonus"] = home_bonus
    row["away_losing_bonus"] = away_bonus
    return row


cancel_match = store_spec.fixture_canceller("net_matches", domain.cancellation_refund_cents)
void_goal = goal_voider("net", "shooter_id")
