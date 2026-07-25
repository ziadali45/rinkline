"""Service layer for handball_club: transactional logic.

Sanction timing, timeout caps, and specs live in
``handball_club_domain``; this module keeps courts, teams,
players, balls, matches, goals, throws, sanctions, and
timeouts, settling league points in the transaction that
finishes a match.
"""

from __future__ import annotations

from rinkline import handball_club_domain as domain
from rinkline import store_spec
from rinkline.dates import parse_ts
from rinkline.store import Record, Store
from rinkline.store_league import goal_finisher, goal_voider, record_goal_row

add_court = store_spec.venue_registrar("han_courts", domain.COURT_SURFACES)
add_team = store_spec.team_registrar("han_teams")
add_player = store_spec.player_signer("han", domain.POSITIONS)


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
    return store_spec.schedule_fixture(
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


start_match = store_spec.fixture_starter("han_matches", "han_courts", "court_id")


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
    store_spec.require_choice("kind", kind, domain.GOAL_KINDS)
    return record_goal_row(
        store,
        "han",
        match_id,
        scorer_id,
        {
            "team_id": scoring_team_id,
            "scorer_id": scorer_id,
            "kind": kind,
            "minute": minute,
            "half": domain.half_of(minute),
            "scored_at": scored_at,
        },
    )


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
    store_spec.require_choice("outcome", outcome, domain.THROW_OUTCOMES)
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


finish_match = goal_finisher("han", domain.league_points)
cancel_match = store_spec.fixture_canceller("han_matches", domain.cancellation_refund_cents)
void_goal = goal_voider("han", "scorer_id")
