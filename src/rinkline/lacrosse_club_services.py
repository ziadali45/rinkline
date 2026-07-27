"""Service layer for lacrosse_club: transactional logic.

Two-point goals, penalty timing, and specs live in
``lacrosse_club_domain``; this module keeps fields, teams,
players, helmets, matches, goals, penalties, and faceoffs,
settling league points in the transaction that finishes a
match.
"""

from __future__ import annotations

from rinkline import lacrosse_club_domain as domain
from rinkline import store_spec
from rinkline.dates import parse_ts
from rinkline.store import Record, Store
from rinkline.store_league import bump_register, goal_finisher, record_goal_row, void_latest_goal

add_field = store_spec.venue_registrar("lac_fields", domain.FIELD_SURFACES)
add_team = store_spec.team_registrar("lac_teams")
add_player = store_spec.player_signer("lac", domain.POSITIONS)


def add_helmet(store: Store, code: str, size: str, shell: str) -> Record:
    """Register a helmet by size and shell finish."""
    store_spec.require_choice("size", size, domain.HELMET_SIZES)
    return store.add("lac_helmets", code=code, size=size, shell=shell)


def schedule_match(
    store: Store,
    field_id: int,
    home_team_id: int,
    away_team_id: int,
    starts_at: str,
    member_kind: str,
) -> Record:
    """Book a fixture on a field."""
    parse_ts(starts_at, "starts_at")
    return store_spec.schedule_fixture(
        store,
        "lac_matches",
        "field_id",
        field_id,
        starts_at,
        member_kind,
        domain.match_fee_cents(member_kind),
        home_team_id,
        away_team_id,
    )


start_match = store_spec.fixture_starter("lac_matches", "lac_fields", "field_id")


def _totals(store: Store, match: Record) -> dict[str, int]:
    """Points and goals per side, aggregated in bound SQL."""
    totals: dict[str, int] = {}
    for side, key in (("home", "home_team_id"), ("away", "away_team_id")):
        where = {
            "match_id": int(match["id"]),
            "team_id": int(match[key]),
            "status": "recorded",
        }
        totals[f"{side}_points"] = store.sum_field("lac_goals", "points", where)
        totals[f"{side}_goals"] = store.count("lac_goals", where)
    return totals


def record_goal(
    store: Store,
    match_id: int,
    team_id: int,
    scorer_id: int,
    assist_player_id: int,
    kind: str,
    minute: int,
    scored_at: str,
) -> Record:
    """Record one goal and restate the score.

    An assist player id of nought means the goal was
    unassisted; any other id must be a team-mate of the
    scorer, checked in the validator. Points come from the
    kind, totals are re-summed in SQL, and the scorer and
    assister registers move in the same transaction.
    """
    parse_ts(scored_at, "scored_at")
    return record_goal_row(
        store,
        "lac",
        match_id,
        scorer_id,
        {
            "team_id": team_id,
            "scorer_id": scorer_id,
            "assist_player_id": assist_player_id or None,
            "kind": kind,
            "points": domain.goal_points(kind),
            "minute": minute,
            "quarter": domain.quarter_of(minute),
            "scored_at": scored_at,
        },
        totals_of=_totals,
        on_record=(
            (lambda: bump_register(store, "lac", assist_player_id, "assists", 1))
            if assist_player_id
            else None
        ),
    )


def record_penalty(
    store: Store,
    match_id: int,
    player_id: int,
    kind: str,
    minutes: int,
    minute: int,
    offence: str,
    called_at: str,
) -> Record:
    """Penalise a player; the seconds sat out are derived."""
    parse_ts(called_at, "called_at")
    with store.transaction():
        return store.add(
            "lac_penalties",
            match_id=match_id,
            player_id=player_id,
            kind=kind,
            minutes=minutes,
            minute=minute,
            penalty_seconds=domain.penalty_seconds(kind, minutes, minute),
            offence=offence,
            called_at=called_at,
        )


def record_faceoff(
    store: Store,
    match_id: int,
    winner_team_id: int,
    winner_player_id: int,
    minute: int,
    taken_at: str,
) -> Record:
    """Record a faceoff win for a team and its specialist."""
    parse_ts(taken_at, "taken_at")
    with store.transaction():
        return store.add(
            "lac_faceoffs",
            match_id=match_id,
            winner_team_id=winner_team_id,
            winner_player_id=winner_player_id,
            minute=minute,
            quarter=domain.quarter_of(minute),
            taken_at=taken_at,
        )


finish_match = goal_finisher("lac", domain.league_points, _totals, "home_points", "away_points")
cancel_match = store_spec.fixture_canceller("lac_matches", domain.cancellation_refund_cents)


def void_goal(store: Store, goal_id: int) -> Record:
    """Void a goal, its points leaving the score.

    Only the last goal may be taken back; totals are
    re-summed in SQL and the scorer and assister registers
    drop in the same transaction.
    """
    return void_latest_goal(
        store,
        "lac",
        goal_id,
        "scorer_id",
        totals_of=_totals,
        on_void=lambda goal: (
            bump_register(store, "lac", int(goal["assist_player_id"]), "assists", -1)
            if goal["assist_player_id"] is not None
            else None
        ),
    )
