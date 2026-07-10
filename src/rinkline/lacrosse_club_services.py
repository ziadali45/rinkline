"""Service layer for lacrosse_club: transactional logic.

Two-point goals, penalty timing, and specs live in
``lacrosse_club_domain``; this module keeps fields, teams,
players, helmets, matches, goals, penalties, and faceoffs,
settling league points in the transaction that finishes a
match.
"""

from __future__ import annotations

from rinkline import lacrosse_club_domain as domain
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store
from rinkline.store_spec import (
    cancel_fixture,
    finish_fixture,
    register_team,
    schedule_fixture,
    sign_player,
    start_fixture,
)


def add_field(store: Store, code: str, name: str, surface: str) -> Record:
    """Register a field by its surface."""
    if surface not in domain.FIELD_SURFACES:
        raise ValidationError(f"surface must be one of {', '.join(domain.FIELD_SURFACES)}")
    return store.add("lac_fields", code=code, name=name, surface=surface)


def add_team(store: Store, code: str, name: str, captain_name: str) -> Record:
    """Register a team under its captain."""
    return register_team(store, "lac_teams", code, name, captain_name)


def add_player(
    store: Store, code: str, name: str, email: str, team_id: int, position: str
) -> Record:
    """Add a player to a lacrosse squad."""
    return sign_player(
        store,
        "lac_players",
        "lac_teams",
        domain.POSITIONS,
        code,
        name,
        email,
        team_id,
        position,
    )


def add_helmet(store: Store, code: str, size: str, shell: str) -> Record:
    """Register a helmet by size and shell finish."""
    if size not in domain.HELMET_SIZES:
        raise ValidationError(f"size must be one of {', '.join(domain.HELMET_SIZES)}")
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
    return schedule_fixture(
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


def start_match(store: Store, match_id: int) -> Record:
    """Opening faceoff: the match goes live."""
    return start_fixture(store, "lac_matches", "lac_fields", "field_id", match_id)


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
    points = domain.goal_points(kind)
    with store.transaction():
        match = store.get("lac_matches", match_id)
        if match["status"] != "playing":
            raise ConflictError(f"match #{match_id} is {match['status']}")
        row = store.add(
            "lac_goals",
            match_id=match_id,
            team_id=team_id,
            scorer_id=scorer_id,
            assist_player_id=assist_player_id or None,
            kind=kind,
            points=points,
            minute=minute,
            quarter=domain.quarter_of(minute),
            scored_at=scored_at,
        )
        totals = _totals(store, match)
        store.patch("lac_matches", match_id, **totals)
        scorer = store.get("lac_players", scorer_id)
        store.patch("lac_players", scorer_id, goals=int(scorer["goals"]) + 1)
        if assist_player_id:
            assister = store.get("lac_players", assist_player_id)
            store.patch("lac_players", assist_player_id, assists=int(assister["assists"]) + 1)
    row.update(totals)
    return row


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


def finish_match(store: Store, match_id: int) -> Record:
    """Full time: settle league points from the recorded score."""
    return finish_fixture(
        store,
        "lac_matches",
        match_id,
        _totals,
        domain.league_points,
        "home_points",
        "away_points",
    )


def cancel_match(store: Store, match_id: int, cancelled_at: str) -> Record:
    """Cancel before the faceoff, refunding by notice."""
    parse_ts(cancelled_at, "cancelled_at")
    return cancel_fixture(
        store,
        "lac_matches",
        match_id,
        cancelled_at,
        domain.cancellation_refund_cents,
    )


def void_goal(store: Store, goal_id: int) -> Record:
    """Void a goal, its points leaving the score.

    Only the last goal may be taken back; totals are
    re-summed in SQL and the scorer and assister registers
    drop in the same transaction.
    """
    with store.transaction():
        goal = store.get("lac_goals", goal_id)
        if goal["status"] != "recorded":
            raise ConflictError(f"goal #{goal_id} is {goal['status']}")
        match = store.get("lac_matches", int(goal["match_id"]))
        if match["status"] != "playing":
            raise ConflictError(f"match #{match['id']} is {match['status']}")
        latest = store.latest(
            "lac_goals",
            where={"match_id": int(goal["match_id"]), "status": "recorded"},
            order="id",
        )
        if latest is None or int(latest["id"]) != goal_id:
            raise ConflictError("only the latest goal may be voided")
        row = store.transition("lac_goals", goal_id, "void")
        totals = _totals(store, match)
        store.patch("lac_matches", int(match["id"]), **totals)
        scorer = store.get("lac_players", int(goal["scorer_id"]))
        store.patch("lac_players", int(goal["scorer_id"]), goals=int(scorer["goals"]) - 1)
        if goal["assist_player_id"] is not None:
            assister = store.get("lac_players", int(goal["assist_player_id"]))
            store.patch(
                "lac_players",
                int(goal["assist_player_id"]),
                assists=int(assister["assists"]) - 1,
            )
    row.update(totals)
    return row
