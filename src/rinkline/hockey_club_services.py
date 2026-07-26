"""Service layer for hockey_club: transactional logic.

Card suspensions, goal kinds, and specs live in
``hockey_club_domain``; this module keeps pitches, teams,
players, sticks, matches, goals, cards, and penalty corners,
settling league points in the transaction that finishes a
match.
"""

from __future__ import annotations

from rinkline import hockey_club_domain as domain
from rinkline import store_spec
from rinkline.dates import parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Record, Store
from rinkline.store_league import goal_finisher, goal_voider, record_goal_row

add_pitch = store_spec.venue_registrar("hoc_pitches", domain.PITCH_SURFACES)
add_team = store_spec.team_registrar("hoc_teams")
add_player = store_spec.player_signer("hoc", domain.POSITIONS)


def add_stick(store: Store, code: str, length_cm: int, bow: str) -> Record:
    """Register a stick by length and bow."""
    store_spec.require_choice("bow", bow, domain.STICK_BOWS)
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
    return store_spec.schedule_fixture(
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


start_match = store_spec.fixture_starter("hoc_matches", "hoc_pitches", "pitch_id")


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
    store_spec.require_choice("kind", kind, domain.GOAL_KINDS)
    return record_goal_row(
        store,
        "hoc",
        match_id,
        scorer_id,
        {
            "team_id": scoring_team_id,
            "scorer_id": scorer_id,
            "kind": kind,
            "minute": minute,
            "quarter": domain.quarter_of(minute),
            "scored_at": scored_at,
        },
    )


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


finish_match = goal_finisher("hoc", domain.league_points)
cancel_match = store_spec.fixture_canceller("hoc_matches", domain.cancellation_refund_cents)
void_goal = goal_voider("hoc", "scorer_id")
