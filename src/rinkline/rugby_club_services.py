"""Service layer for rugby_club: transactional logic.

Scoring values, bonus points, and specs live in
``rugby_club_domain``; this module keeps pitches, teams,
players, balls, matches, scores, and cards, settling league
points in the transaction that finishes a match.
"""

from __future__ import annotations

from rinkline import rugby_club_domain as domain
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store


def add_pitch(store: Store, code: str, name: str, surface: str) -> Record:
    """Register a pitch by its surface."""
    if surface not in domain.PITCH_SURFACES:
        raise ValidationError(f"surface must be one of {', '.join(domain.PITCH_SURFACES)}")
    return store.add("rug_pitches", code=code, name=name, surface=surface)


def add_team(store: Store, code: str, name: str, captain_name: str) -> Record:
    """Register a team under its captain."""
    return store.add("rug_teams", code=code, name=name, captain_name=captain_name)


def add_player(
    store: Store, code: str, name: str, email: str, team_id: int, position: str
) -> Record:
    """Sign a player to a squad at a stated position."""
    if position not in domain.POSITIONS:
        raise ValidationError(f"position must be one of {', '.join(domain.POSITIONS)}")
    with store.transaction():
        team = store.get("rug_teams", team_id)
        if team["status"] != "active":
            raise ConflictError(f"team {team['code']} is {team['status']}")
        return store.add(
            "rug_players", code=code, name=name, email=email, team_id=team_id, position=position
        )


def add_ball(store: Store, code: str, size: int, grip: str) -> Record:
    """Register a match ball by size and grip."""
    return store.add("rug_balls", code=code, size=size, grip=grip)


def schedule_match(
    store: Store,
    pitch_id: int,
    home_team_id: int,
    away_team_id: int,
    starts_at: str,
    member_kind: str,
) -> Record:
    """Book a fixture on a pitch."""
    parse_ts(starts_at, "starts_at")
    with store.transaction():
        return store.add(
            "rug_matches",
            pitch_id=pitch_id,
            home_team_id=home_team_id,
            away_team_id=away_team_id,
            starts_at=starts_at,
            member_kind=member_kind,
            fee_cents=domain.match_fee_cents(member_kind),
        )


def start_match(store: Store, match_id: int) -> Record:
    """Kick off: the match goes live."""
    with store.transaction():
        match = store.get("rug_matches", match_id)
        if match["status"] != "scheduled":
            raise ConflictError(f"match #{match_id} is {match['status']}")
        pitch = store.get("rug_pitches", int(match["pitch_id"]))
        if pitch["status"] != "in_service":
            raise ConflictError(f"pitch {pitch['code']} is {pitch['status']}")
        return store.transition("rug_matches", match_id, "playing")


def _totals(store: Store, match: Record) -> dict[str, int]:
    """Score and try totals per side, summed in bound SQL."""
    totals: dict[str, int] = {}
    for side, key in (("home", "home_team_id"), ("away", "away_team_id")):
        team_id = int(match[key])
        totals[f"{side}_points"] = store.sum_field(
            "rug_scores",
            "points",
            {"match_id": int(match["id"]), "team_id": team_id, "status": "recorded"},
        )
        totals[f"{side}_tries"] = store.count(
            "rug_scores",
            {
                "match_id": int(match["id"]),
                "team_id": team_id,
                "kind": domain.TRY_KINDS,
                "status": "recorded",
            },
        )
    return totals


def record_score(
    store: Store,
    match_id: int,
    team_id: int,
    player_id: int,
    kind: str,
    minute: int,
    scored_at: str,
) -> Record:
    """Record one scoring event and restate the score.

    Points come from the kind, in the validator and here
    alike; the match totals are re-summed in SQL from the
    recorded events inside the transaction, and a try credits
    the scorer's register in the same write.
    """
    parse_ts(scored_at, "scored_at")
    points = domain.score_points(kind)
    with store.transaction():
        match = store.get("rug_matches", match_id)
        if match["status"] != "playing":
            raise ConflictError(f"match #{match_id} is {match['status']}")
        row = store.add(
            "rug_scores",
            match_id=match_id,
            team_id=team_id,
            player_id=player_id,
            kind=kind,
            points=points,
            minute=minute,
            scored_at=scored_at,
        )
        totals = _totals(store, match)
        store.patch("rug_matches", match_id, **totals)
        if domain.is_try(kind):
            player = store.get("rug_players", player_id)
            store.patch("rug_players", player_id, tries=int(player["tries"]) + 1)
    row.update(totals)
    return row


def record_card(
    store: Store, match_id: int, player_id: int, minute: int, offence: str, carded_at: str
) -> Record:
    """Sin-bin a player; the return minute is derived."""
    parse_ts(carded_at, "carded_at")
    with store.transaction():
        return store.add(
            "rug_cards",
            match_id=match_id,
            player_id=player_id,
            minute=minute,
            return_minute=domain.sin_bin_return_minute(minute),
            offence=offence,
            carded_at=carded_at,
        )


def finish_match(store: Store, match_id: int) -> Record:
    """Full time: settle league points from the recorded score.

    Bonus points are derived from the SQL totals at the
    whistle, so a four-try defeat inside seven points banks
    both bonuses exactly as the table rules state.
    """
    with store.transaction():
        match = store.get("rug_matches", match_id)
        if match["status"] != "playing":
            raise ConflictError(f"match #{match_id} is {match['status']}")
        totals = _totals(store, match)
        home_league, home_try_bonus, home_losing = domain.league_points(
            totals["home_points"], totals["away_points"], totals["home_tries"]
        )
        away_league, away_try_bonus, away_losing = domain.league_points(
            totals["away_points"], totals["home_points"], totals["away_tries"]
        )
        row = store.transition(
            "rug_matches",
            match_id,
            "finished",
            {
                **totals,
                "home_league_points": home_league,
                "away_league_points": away_league,
            },
        )
    row["home_try_bonus"] = home_try_bonus
    row["home_losing_bonus"] = home_losing
    row["away_try_bonus"] = away_try_bonus
    row["away_losing_bonus"] = away_losing
    return row


def cancel_match(store: Store, match_id: int, cancelled_at: str) -> Record:
    """Cancel before kick-off, refunding by notice."""
    parse_ts(cancelled_at, "cancelled_at")
    with store.transaction():
        match = store.get("rug_matches", match_id)
        if match["status"] != "scheduled":
            raise ConflictError(f"match #{match_id} cannot cancel: {match['status']}")
        return store.transition(
            "rug_matches",
            match_id,
            "cancelled",
            {
                "refund_cents": domain.cancellation_refund_cents(
                    int(match["fee_cents"]), str(match["starts_at"]), cancelled_at
                )
            },
        )


def void_score(store: Store, score_id: int) -> Record:
    """Void the latest scoring event and restate the score.

    Only the last event may be taken back, because a
    conversion belongs to the try before it: voiding an
    earlier try would orphan its conversion. Totals are
    re-summed in SQL and a voided try leaves the scorer's
    register in the same transaction.
    """
    with store.transaction():
        score = store.get("rug_scores", score_id)
        if score["status"] != "recorded":
            raise ConflictError(f"score #{score_id} is {score['status']}")
        match = store.get("rug_matches", int(score["match_id"]))
        if match["status"] != "playing":
            raise ConflictError(f"match #{match['id']} is {match['status']}")
        latest = store.latest(
            "rug_scores",
            where={"match_id": int(score["match_id"]), "status": "recorded"},
            order="id",
        )
        if latest is None or int(latest["id"]) != score_id:
            raise ConflictError("only the latest scoring event may be voided")
        row = store.transition("rug_scores", score_id, "void")
        totals = _totals(store, match)
        store.patch("rug_matches", int(match["id"]), **totals)
        if domain.is_try(str(score["kind"])):
            player = store.get("rug_players", int(score["player_id"]))
            store.patch("rug_players", int(score["player_id"]), tries=int(player["tries"]) - 1)
    row.update(totals)
    return row
