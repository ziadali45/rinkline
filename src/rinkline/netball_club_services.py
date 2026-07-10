"""Service layer for netball_club: transactional logic.

Centre-pass alternation, shooter rules, and specs live in
``netball_club_domain``; this module keeps courts, teams,
players, balls, matches, goals, and infringements, settling
league points in the transaction that finishes a match.
"""

from __future__ import annotations

from rinkline import netball_club_domain as domain
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store
from rinkline.store_aggregates import goal_totals
from rinkline.store_spec import (
    cancel_fixture,
    register_team,
    schedule_fixture,
    sign_player,
    start_fixture,
)


def add_court(store: Store, code: str, name: str, surface: str, indoor: int) -> Record:
    """Register a court by surface and whether it is indoors."""
    if surface not in domain.COURT_SURFACES:
        raise ValidationError(f"surface must be one of {', '.join(domain.COURT_SURFACES)}")
    if indoor not in (0, 1):
        raise ValidationError("indoor is 1 for an indoor court, 0 otherwise")
    return store.add("net_courts", code=code, name=name, surface=surface, indoor=indoor)


def add_team(store: Store, code: str, name: str, captain_name: str) -> Record:
    """Register a team under its captain."""
    return register_team(store, "net_teams", code, name, captain_name)


def add_player(
    store: Store, code: str, name: str, email: str, team_id: int, position: str
) -> Record:
    """Sign a player to a squad at a stated position."""
    return sign_player(
        store,
        "net_players",
        "net_teams",
        domain.POSITIONS,
        code,
        name,
        email,
        team_id,
        position,
    )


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
    return schedule_fixture(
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


def start_match(store: Store, match_id: int) -> Record:
    """First centre pass: the match goes live."""
    return start_fixture(store, "net_matches", "net_courts", "court_id", match_id)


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
    with store.transaction():
        match = store.get("net_matches", match_id)
        if match["status"] != "playing":
            raise ConflictError(f"match #{match_id} is {match['status']}")
        row = store.add(
            "net_goals",
            match_id=match_id,
            team_id=team_id,
            shooter_id=shooter_id,
            centre_pass_team_id=centre_pass_team_id,
            minute=minute,
            quarter=domain.quarter_of(minute),
            scored_at=scored_at,
        )
        totals = goal_totals(store, "net_goals", match)
        store.patch("net_matches", match_id, **totals)
        shooter = store.get("net_players", shooter_id)
        store.patch("net_players", shooter_id, goals=int(shooter["goals"]) + 1)
    row.update(totals)
    return row


def record_infringement(
    store: Store, match_id: int, player_id: int, kind: str, minute: int, recorded_at: str
) -> Record:
    """Record a contact or obstruction call against a player."""
    parse_ts(recorded_at, "recorded_at")
    if kind not in domain.INFRINGEMENT_KINDS:
        raise ValidationError(f"kind must be one of {', '.join(domain.INFRINGEMENT_KINDS)}")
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


def cancel_match(store: Store, match_id: int, cancelled_at: str) -> Record:
    """Cancel before the first pass, refunding by notice."""
    parse_ts(cancelled_at, "cancelled_at")
    return cancel_fixture(
        store,
        "net_matches",
        match_id,
        cancelled_at,
        domain.cancellation_refund_cents,
    )


def void_goal(store: Store, goal_id: int) -> Record:
    """Void the latest goal; the centre-pass order restates.

    Only the last goal may be taken back, because the centre
    pass sequence is built on the goals before it: voiding an
    earlier goal would flip every pass that followed. Totals
    are re-counted in SQL and the shooter's register drops in
    the same transaction.
    """
    with store.transaction():
        goal = store.get("net_goals", goal_id)
        if goal["status"] != "recorded":
            raise ConflictError(f"goal #{goal_id} is {goal['status']}")
        match = store.get("net_matches", int(goal["match_id"]))
        if match["status"] != "playing":
            raise ConflictError(f"match #{match['id']} is {match['status']}")
        latest = store.latest(
            "net_goals",
            where={"match_id": int(goal["match_id"]), "status": "recorded"},
            order="id",
        )
        if latest is None or int(latest["id"]) != goal_id:
            raise ConflictError("only the latest goal may be voided")
        row = store.transition("net_goals", goal_id, "void")
        totals = goal_totals(store, "net_goals", match)
        store.patch("net_matches", int(match["id"]), **totals)
        shooter = store.get("net_players", int(goal["shooter_id"]))
        store.patch("net_players", int(goal["shooter_id"]), goals=int(shooter["goals"]) - 1)
    row.update(totals)
    return row
