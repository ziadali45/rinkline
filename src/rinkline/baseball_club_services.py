"""Service layer for baseball_club: transactional logic.

Innings, mercy, averages, and specs live in
``baseball_club_domain``; this module keeps diamonds, teams,
players, bats, games, half-innings, and pitching lines,
closing a game in the transaction that records its deciding
half.
"""

from __future__ import annotations

from rinkline import baseball_club_domain as domain
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store


def add_diamond(store: Store, code: str, name: str, surface: str) -> Record:
    """Register a diamond by its surface."""
    if surface not in domain.DIAMOND_SURFACES:
        raise ValidationError(f"surface must be one of {', '.join(domain.DIAMOND_SURFACES)}")
    return store.add("bb_diamonds", code=code, name=name, surface=surface)


def add_team(store: Store, code: str, name: str, captain_name: str) -> Record:
    """Register a roster under its captain."""
    return store.add("bb_teams", code=code, name=name, captain_name=captain_name)


def add_player(
    store: Store, code: str, name: str, email: str, team_id: int, position: str
) -> Record:
    """Add a player to a roster at a stated position."""
    if position not in domain.POSITIONS:
        raise ValidationError(f"position must be one of {', '.join(domain.POSITIONS)}")
    with store.transaction():
        team = store.get("bb_teams", team_id)
        if team["status"] != "active":
            raise ConflictError(f"team {team['code']} is {team['status']}")
        return store.add(
            "bb_players", code=code, name=name, email=email, team_id=team_id, position=position
        )


def add_bat(store: Store, code: str, length_inches: int, material: str) -> Record:
    """Register a bat by length and material."""
    return store.add("bb_bats", code=code, length_inches=length_inches, material=material)


def schedule_game(
    store: Store,
    diamond_id: int,
    home_team_id: int,
    away_team_id: int,
    starts_at: str,
    member_kind: str,
    age_band: str,
) -> Record:
    """Book a game on a diamond for an age band."""
    parse_ts(starts_at, "starts_at")
    with store.transaction():
        return store.add(
            "bb_games",
            age_band=age_band,
            diamond_id=diamond_id,
            home_team_id=home_team_id,
            away_team_id=away_team_id,
            member_kind=member_kind,
            starts_at=starts_at,
            fee_cents=domain.match_fee_cents(member_kind),
        )


def start_game(store: Store, game_id: int) -> Record:
    """Play ball: the game goes live."""
    with store.transaction():
        game = store.get("bb_games", game_id)
        if game["status"] != "scheduled":
            raise ConflictError(f"game #{game_id} is {game['status']}")
        diamond = store.get("bb_diamonds", int(game["diamond_id"]))
        if diamond["status"] != "in_service":
            raise ConflictError(f"diamond {diamond['code']} is {diamond['status']}")
        return store.transition("bb_games", game_id, "playing")


def record_half(
    store: Store, game_id: int, runs: int, hits: int, outs: int, played_at: str
) -> Record:
    """Record the next half-inning and close a decided game.

    Inning, half, and batting side are counted in SQL from
    the recorded halves and re-derived by the validator, so
    the sequence cannot skip. Runs are re-summed per side in
    SQL, and a walk-off, mercy, or final half finishes the
    game in the same transaction.
    """
    parse_ts(played_at, "played_at")
    if runs < 0 or hits < 0:
        raise ValidationError("runs and hits cannot be negative")
    with store.transaction():
        game = store.get("bb_games", game_id)
        if game["status"] != "playing":
            raise ConflictError(f"game #{game_id} is {game['status']}")
        played = store.count("bb_halves", {"game_id": game_id, "status": "recorded"})
        inning, half = domain.half_label(played)
        batting = int(game["away_team_id"]) if half == "top" else int(game["home_team_id"])
        row = store.add(
            "bb_halves",
            game_id=game_id,
            batting_team_id=batting,
            inning=inning,
            half=half,
            runs=runs,
            hits=hits,
            outs=outs,
            played_at=played_at,
        )
        totals = {
            side: store.sum_field(
                "bb_halves",
                "runs",
                {
                    "game_id": game_id,
                    "batting_team_id": int(game[f"{side}_team_id"]),
                    "status": "recorded",
                },
            )
            for side in ("home", "away")
        }
        decided = domain.game_decided(
            str(game["age_band"]), inning, half, totals["home"], totals["away"]
        )
        changes = {"home_runs": totals["home"], "away_runs": totals["away"]}
        if decided is not None:
            store.transition("bb_games", game_id, "finished", changes)
        else:
            store.patch("bb_games", game_id, **changes)
    row["home_runs"] = totals["home"]
    row["away_runs"] = totals["away"]
    row["decided"] = decided or ""
    row["game_closed"] = 1 if decided else 0
    return row


def record_at_bat(store: Store, player_id: int, hits: int, at_bats: int) -> Record:
    """Add a batting line to a player's register totals.

    The average is recomputed from the summed register in
    exact thousandths, so a hot week cannot be typed over a
    cold season.
    """
    domain.batting_average_thousandths(hits, at_bats)
    with store.transaction():
        player = store.get("bb_players", player_id)
        if player["status"] != "active":
            raise ConflictError(f"player {player['code']} is {player['status']}")
        total_hits = int(player["hits"]) + hits
        total_at_bats = int(player["at_bats"]) + at_bats
        row = store.patch("bb_players", player_id, hits=total_hits, at_bats=total_at_bats)
    row["batting_average_thousandths"] = domain.batting_average_thousandths(
        total_hits, total_at_bats
    )
    return row


def record_pitching(
    store: Store,
    game_id: int,
    player_id: int,
    pitches: int,
    outs_recorded: int,
    earned_runs: int,
    recorded_at: str,
) -> Record:
    """Record a pitching line under the age band's ceiling.

    The ceiling and the earned-run average are recomputed in
    the validator from the game's age band, so an over-limit
    arm or a flattering ERA cannot be entered by hand.
    """
    parse_ts(recorded_at, "recorded_at")
    with store.transaction():
        game = store.get("bb_games", game_id)
        age_band = str(game["age_band"])
        if pitches > domain.pitch_limit(age_band):
            raise ValidationError(
                f"pitch count passes the {age_band} ceiling of {domain.pitch_limit(age_band)}"
            )
        return store.add(
            "bb_pitching",
            game_id=game_id,
            player_id=player_id,
            age_band=age_band,
            pitches=pitches,
            outs_recorded=outs_recorded,
            earned_runs=earned_runs,
            era_hundredths=domain.era_hundredths(earned_runs, outs_recorded),
            recorded_at=recorded_at,
        )


def cancel_game(store: Store, game_id: int, cancelled_at: str) -> Record:
    """Cancel before the first pitch, refunding by notice."""
    parse_ts(cancelled_at, "cancelled_at")
    with store.transaction():
        game = store.get("bb_games", game_id)
        if game["status"] != "scheduled":
            raise ConflictError(f"game #{game_id} cannot cancel: {game['status']}")
        refund = domain.cancellation_refund_cents(
            int(game["fee_cents"]), str(game["starts_at"]), cancelled_at
        )
        return store.transition("bb_games", game_id, "cancelled", {"refund_cents": refund})


def void_half(store: Store, half_id: int) -> Record:
    """Void the latest half-inning and restate the score.

    Only the last half may be taken back: the sequence is
    counted from the recorded halves, so voiding an earlier
    one would renumber every half after it. A game the voided
    half had decided reopens in the same transaction, because
    its deciding half no longer stands.
    """
    with store.transaction():
        half = store.get("bb_halves", half_id)
        if half["status"] != "recorded":
            raise ConflictError(f"half #{half_id} is {half['status']}")
        game = store.get("bb_games", int(half["game_id"]))
        if game["status"] not in ("playing", "finished"):
            raise ConflictError(f"game #{game['id']} is {game['status']}")
        latest = store.latest(
            "bb_halves",
            where={"game_id": int(half["game_id"]), "status": "recorded"},
            order="id",
        )
        if latest is None or int(latest["id"]) != half_id:
            raise ConflictError("only the latest half-inning may be voided")
        row = store.transition("bb_halves", half_id, "void")
        totals = {
            side: store.sum_field(
                "bb_halves",
                "runs",
                {
                    "game_id": int(game["id"]),
                    "batting_team_id": int(game[f"{side}_team_id"]),
                    "status": "recorded",
                },
            )
            for side in ("home", "away")
        }
        changes = {"home_runs": totals["home"], "away_runs": totals["away"]}
        if game["status"] == "finished":
            store.transition("bb_games", int(game["id"]), "playing", changes)
        else:
            store.patch("bb_games", int(game["id"]), **changes)
    row["home_runs"] = totals["home"]
    row["away_runs"] = totals["away"]
    return row
