"""Service layer for handball_club: transactional logic.

Sanction timing, timeout caps, and specs live in
``handball_club_domain``; this module keeps courts, teams,
players, balls, matches, goals, throws, sanctions, and
timeouts, settling league points in the transaction that
finishes a match.
"""

from __future__ import annotations

from rinkline import handball_club_domain as domain
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store
from rinkline.store_aggregates import goal_totals
from rinkline.store_spec import (
    cancel_fixture,
    finish_fixture,
    schedule_fixture,
    sign_player,
    start_fixture,
)
from rinkline.store_spec import register_team as _register_team


def add_court(store: Store, code: str, name: str, surface: str) -> Record:
    """Register a court by its surface."""
    if surface not in domain.COURT_SURFACES:
        raise ValidationError(f"surface must be one of {', '.join(domain.COURT_SURFACES)}")
    return store.add("han_courts", code=code, name=name, surface=surface)


def add_team(store: Store, code: str, name: str, captain_name: str) -> Record:
    """Register a team under its captain."""
    return _register_team(store, "han_teams", code, name, captain_name)


def add_player(
    store: Store, code: str, name: str, email: str, team_id: int, position: str
) -> Record:
    """Sign a handball player to a squad."""
    return sign_player(
        store,
        "han_players",
        "han_teams",
        domain.POSITIONS,
        code=code,
        name=name,
        email=email,
        team_id=team_id,
        position=position,
    )


def add_ball(store: Store, code: str, size: int, grip: str) -> Record:
    """Register a match ball by size and grip."""
    return store.add("han_balls", code=code, size=size, grip=grip)


def schedule_match(
    store: Store,
    court_id: int,
    home_team_id: int,
    starts_at: str,
    away_team_id: int,
    member_kind: str,
) -> Record:
    """Book a fixture on a court."""
    parse_ts(starts_at, "starts_at")
    return schedule_fixture(
        store,
        "han_matches",
        "court_id",
        court_id,
        starts_at,
        member_kind,
        domain.match_fee_cents(member_kind),
        home_team_id=home_team_id,
        away_team_id=away_team_id,
    )


def start_match(store: Store, match_id: int) -> Record:
    """Throw-off: the match goes live."""
    return start_fixture(store, "han_matches", "han_courts", "court_id", match_id)


def record_goal(
    store: Store,
    match_id: int,
    scoring_team_id: int,
    scorer_id: int,
    minute: int,
    kind: str,
    scored_at: str,
) -> Record:
    """Record one goal and restate the score.

    The half is derived from the minute in the validator;
    totals are re-counted in SQL inside the transaction and
    the scorer's register moves in the same write.
    """
    parse_ts(scored_at, "scored_at")
    if kind not in domain.GOAL_KINDS:
        raise ValidationError(f"kind must be one of {', '.join(domain.GOAL_KINDS)}")
    with store.transaction():
        match = store.get("han_matches", match_id)
        if match["status"] != "playing":
            raise ConflictError(f"match #{match_id} is {match['status']}")
        row = store.add(
            "han_goals",
            match_id=match_id,
            team_id=scoring_team_id,
            scorer_id=scorer_id,
            kind=kind,
            minute=minute,
            half=domain.half_of(minute),
            scored_at=scored_at,
        )
        totals = goal_totals(store, "han_goals", match)
        store.patch("han_matches", match_id, **totals)
        scorer = store.get("han_players", scorer_id)
        store.patch("han_players", scorer_id, goals=int(scorer["goals"]) + 1)
    row.update(totals)
    return row


def record_throw(
    store: Store,
    match_id: int,
    team_id: int,
    shooter_id: int,
    outcome: str,
    minute: int,
    taken_at: str,
) -> Record:
    """Register a seven-metre throw and its outcome.

    The throw register tracks conversion; a scored throw is
    also entered on the scoresheet as a seven-metre goal in
    the same transaction, so the two never disagree.
    """
    parse_ts(taken_at, "taken_at")
    if outcome not in domain.THROW_OUTCOMES:
        raise ValidationError(f"outcome must be one of {', '.join(domain.THROW_OUTCOMES)}")
    with store.transaction():
        row = store.add(
            "han_throws",
            match_id=match_id,
            team_id=team_id,
            shooter_id=shooter_id,
            outcome=outcome,
            minute=minute,
            half=domain.half_of(minute),
            taken_at=taken_at,
        )
        if outcome == "goal":
            goal = record_goal(
                store, match_id, team_id, shooter_id, minute, "seven_metre", taken_at
            )
            row["home_goals"] = goal["home_goals"]
            row["away_goals"] = goal["away_goals"]
    return row


def record_sanction(
    store: Store,
    match_id: int,
    player_id: int,
    kind: str,
    minute: int,
    offence: str,
    sanctioned_at: str,
) -> Record:
    """Sanction a player; the return minute is derived.

    A fourth team warning and a third suspension are refused
    by the validator: the referees show the next sanction up
    the ladder instead, and the register says so plainly.
    """
    parse_ts(sanctioned_at, "sanctioned_at")
    with store.transaction():
        return store.add(
            "han_sanctions",
            match_id=match_id,
            player_id=player_id,
            kind=kind,
            minute=minute,
            return_minute=domain.sanction_return_minute(kind, minute),
            offence=offence,
            sanctioned_at=sanctioned_at,
        )


def record_timeout(
    store: Store, match_id: int, team_id: int, minute: int, called_at: str
) -> Record:
    """Call a team timeout, inside the half and match caps."""
    parse_ts(called_at, "called_at")
    with store.transaction():
        return store.add(
            "han_timeouts",
            match_id=match_id,
            team_id=team_id,
            minute=minute,
            half=domain.half_of(minute),
            called_at=called_at,
        )


def finish_match(store: Store, match_id: int) -> Record:
    """Full time: settle league points from the recorded score."""
    return finish_fixture(
        store,
        "han_matches",
        match_id,
        lambda s, m: goal_totals(s, "han_goals", m),
        domain.league_points,
        "home_goals",
        "away_goals",
    )


def cancel_match(store: Store, match_id: int, cancelled_at: str) -> Record:
    """Cancel before throw-off, refunding by notice."""
    parse_ts(cancelled_at, "cancelled_at")
    return cancel_fixture(
        store,
        "han_matches",
        match_id,
        cancelled_at,
        domain.cancellation_refund_cents,
    )


def void_goal(store: Store, recorded_goal_id: int) -> Record:
    """Void the latest goal from the score.

    Only the last goal may be taken back, so the scoresheet
    minutes never need rewriting; totals are re-counted in
    SQL and the scorer's register drops in the same write.
    """
    with store.transaction():
        goal = store.get("han_goals", recorded_goal_id)
        if goal["status"] != "recorded":
            raise ConflictError(f"goal #{recorded_goal_id} is {goal['status']}")
        match = store.get("han_matches", int(goal["match_id"]))
        if match["status"] != "playing":
            raise ConflictError(f"match #{match['id']} is {match['status']}")
        latest = store.latest(
            "han_goals",
            where={"match_id": int(goal["match_id"]), "status": "recorded"},
            order="id",
        )
        if latest is None or int(latest["id"]) != recorded_goal_id:
            raise ConflictError("only the latest goal may be voided")
        row = store.transition("han_goals", recorded_goal_id, "void")
        totals = goal_totals(store, "han_goals", match)
        store.patch("han_matches", int(match["id"]), **totals)
        scorer = store.get("han_players", int(goal["scorer_id"]))
        store.patch("han_players", int(goal["scorer_id"]), goals=int(scorer["goals"]) - 1)
    row.update(totals)
    return row
