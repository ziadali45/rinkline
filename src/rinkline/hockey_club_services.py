"""Service layer for hockey_club: transactional logic.

Card suspensions, goal kinds, and specs live in
``hockey_club_domain``; this module keeps pitches, teams,
players, sticks, matches, goals, cards, and penalty corners,
settling league points in the transaction that finishes a
match.
"""

from __future__ import annotations

from rinkline import hockey_club_domain as domain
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


def add_pitch(store: Store, code: str, name: str, surface: str) -> Record:
    """Register a pitch by its turf surface."""
    if surface not in domain.PITCH_SURFACES:
        raise ValidationError(f"surface must be one of {', '.join(domain.PITCH_SURFACES)}")
    return store.add("hoc_pitches", code=code, name=name, surface=surface)


def add_team(store: Store, code: str, name: str, captain_name: str) -> Record:
    """Register a team under its captain."""
    return _register_team(store, "hoc_teams", code, name, captain_name)


def add_player(
    store: Store, code: str, name: str, email: str, team_id: int, position: str
) -> Record:
    """Register a player with a hockey squad."""
    return sign_player(
        store,
        "hoc_players",
        "hoc_teams",
        domain.POSITIONS,
        code=code,
        name=name,
        email=email,
        team_id=team_id,
        position=position,
    )


def add_stick(store: Store, code: str, length_cm: int, bow: str) -> Record:
    """Register a stick by length and bow."""
    if bow not in domain.STICK_BOWS:
        raise ValidationError(f"bow must be one of {', '.join(domain.STICK_BOWS)}")
    return store.add("hoc_sticks", code=code, length_cm=length_cm, bow=bow)


def schedule_match(
    store: Store,
    pitch_id: int,
    starts_at: str,
    member_kind: str,
    home_team_id: int,
    away_team_id: int,
) -> Record:
    """Book a fixture on a pitch."""
    parse_ts(starts_at, "starts_at")
    return schedule_fixture(
        store,
        "hoc_matches",
        "pitch_id",
        pitch_id,
        starts_at,
        member_kind,
        domain.match_fee_cents(member_kind),
        home_team_id=home_team_id,
        away_team_id=away_team_id,
    )


def start_match(store: Store, match_id: int) -> Record:
    """Push back: the match goes live."""
    return start_fixture(store, "hoc_matches", "hoc_pitches", "pitch_id", match_id)


def record_goal(
    store: Store,
    match_id: int,
    scoring_team_id: int,
    kind: str,
    scorer_id: int,
    minute: int,
    scored_at: str,
) -> Record:
    """Record one goal and restate the score.

    The quarter is derived from the minute in the validator;
    totals are re-counted in SQL inside the transaction and
    the scorer's register moves in the same write.
    """
    parse_ts(scored_at, "scored_at")
    if kind not in domain.GOAL_KINDS:
        raise ValidationError(f"kind must be one of {', '.join(domain.GOAL_KINDS)}")
    with store.transaction():
        match = store.get("hoc_matches", match_id)
        if match["status"] != "playing":
            raise ConflictError(f"match #{match_id} is {match['status']}")
        row = store.add(
            "hoc_goals",
            match_id=match_id,
            team_id=scoring_team_id,
            scorer_id=scorer_id,
            kind=kind,
            minute=minute,
            quarter=domain.quarter_of(minute),
            scored_at=scored_at,
        )
        totals = goal_totals(store, "hoc_goals", match)
        store.patch("hoc_matches", match_id, **totals)
        scorer = store.get("hoc_players", scorer_id)
        store.patch("hoc_players", scorer_id, goals=int(scorer["goals"]) + 1)
    row.update(totals)
    return row


def record_card(
    store: Store,
    match_id: int,
    player_id: int,
    kind: str,
    minute: int,
    offence: str,
    carded_at: str,
) -> Record:
    """Card a player; the return minute is derived.

    A second yellow is refused by the validator: the umpire
    shows red instead, and the register says so plainly.
    """
    parse_ts(carded_at, "carded_at")
    with store.transaction():
        return store.add(
            "hoc_cards",
            match_id=match_id,
            player_id=player_id,
            kind=kind,
            minute=minute,
            return_minute=domain.card_return_minute(kind, minute),
            offence=offence,
            carded_at=carded_at,
        )


def record_corner(
    store: Store, match_id: int, team_id: int, minute: int, outcome: str, recorded_at: str
) -> Record:
    """Record a penalty corner and whether it was converted."""
    parse_ts(recorded_at, "recorded_at")
    if outcome not in ("goal", "no_goal"):
        raise ValidationError("outcome must be goal or no_goal")
    with store.transaction():
        return store.add(
            "hoc_penalty_corners",
            match_id=match_id,
            team_id=team_id,
            minute=minute,
            quarter=domain.quarter_of(minute),
            outcome=outcome,
            recorded_at=recorded_at,
        )


def finish_match(store: Store, match_id: int) -> Record:
    """Full time: settle league points from the recorded score."""
    return finish_fixture(
        store,
        "hoc_matches",
        match_id,
        lambda s, m: goal_totals(s, "hoc_goals", m),
        domain.league_points,
        "home_goals",
        "away_goals",
    )


def cancel_match(store: Store, match_id: int, cancelled_at: str) -> Record:
    """Cancel before push-back, refunding by notice."""
    parse_ts(cancelled_at, "cancelled_at")
    return cancel_fixture(
        store,
        "hoc_matches",
        match_id,
        cancelled_at,
        domain.cancellation_refund_cents,
    )


def void_goal(store: Store, recorded_goal_id: int) -> Record:
    """Void a recorded goal and restate the score.

    Only the last goal may be taken back, so the scoresheet
    minutes never need rewriting; totals are re-counted in
    SQL and the scorer's register drops in the same write.
    """
    with store.transaction():
        goal = store.get("hoc_goals", recorded_goal_id)
        if goal["status"] != "recorded":
            raise ConflictError(f"goal #{recorded_goal_id} is {goal['status']}")
        match = store.get("hoc_matches", int(goal["match_id"]))
        if match["status"] != "playing":
            raise ConflictError(f"match #{match['id']} is {match['status']}")
        latest = store.latest(
            "hoc_goals",
            where={"match_id": int(goal["match_id"]), "status": "recorded"},
            order="id",
        )
        if latest is None or int(latest["id"]) != recorded_goal_id:
            raise ConflictError("only the latest goal may be voided")
        row = store.transition("hoc_goals", recorded_goal_id, "void")
        totals = goal_totals(store, "hoc_goals", match)
        store.patch("hoc_matches", int(match["id"]), **totals)
        scorer = store.get("hoc_players", int(goal["scorer_id"]))
        store.patch("hoc_players", int(goal["scorer_id"]), goals=int(scorer["goals"]) - 1)
    row.update(totals)
    return row
