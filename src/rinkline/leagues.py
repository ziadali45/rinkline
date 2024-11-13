"""Leagues: teams, players, games, suspensions, and awards.

Rules unique to this slice:
- A team name is unique inside its league, not globally: two
  leagues may both have a "Polar Bears", one league may not have
  two. Games only count inside the league's season window, both
  teams must belong to that league, and a team never plays itself.
- Standings are computed, never stored: 3 points for a win, 1 for
  a draw, a forfeit recorded as a 3-0 win for the team that
  showed up, ties broken deterministically. Playoffs seed 1v4
  and 2v3 only once no scheduled games remain.
- A roster needs at least 6 skaters and at most 25; jersey
  numbers are unique among a team's current players. Player
  names are personal data: roster reads need an operator.
- Suspensions are discipline with a paper trail: a named player,
  an exact number of games banned (1-20), a reason in words, and
  the issuing manager stamped from the actor. One live suspension
  per player; serving it is recorded at an explicit date, and
  overturning keeps the row. The eligibility check answers for
  an explicit date and names the ban that blocks the player, so
  a captain never fields a suspended skater by accident.
- League awards are one live award per kind per league — MVP,
  top scorer, best goalie, fair play — with the recipient named
  and, when a team is named, checked to belong to that league.
- Discipline records are sensitive: suspensions and their
  reasons need a manager, even though eligibility is operator
  work at the bench.
- The service functions take a store and typed values; the CLI
  handlers only parse and delegate.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import format_ts, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.leagues_standings import (
    compute_standings,
    playoff_pairings,
)
from rinkline.store import Record, Store, count, ref, spec, stamp, status, text
from rinkline.store_spec import creating
from rinkline.tournaments import (
    current_players,
    forfeit_game,
    playoffs,
    record_result,
    reschedule_game,
    roster,
    standings,
    withdraw_team,
)

__all__ = [
    "COMMANDS",
    "SPECS",
    "compute_standings",
    "current_players",
    "forfeit_game",
    "playoff_pairings",
    "playoffs",
    "record_result",
    "reschedule_game",
    "roster",
    "standings",
    "withdraw_team",
]

MIN_ROSTER = 6
MAX_ROSTER = 25
DIVISIONS = ("youth", "adult", "veteran", "mixed")
POSITIONS = ("goalie", "defence", "forward")
AWARD_KINDS = ("mvp", "top_scorer", "best_goalie", "fair_play")
MAX_GAMES_BANNED = 20


def _validate_league(_store: Store, values: Record) -> None:
    starts = parse_ts(str(values["season_starts_at"]), "season_starts_at")
    ends = parse_ts(str(values["season_ends_at"]), "season_ends_at")
    require_order(starts, ends, "season")
    if (ends - starts).days < 28:
        raise ValidationError("a season runs at least 28 days")


def _validate_team(store: Store, values: Record) -> None:
    league = store.get("leagues", int(values["league_id"]))
    if league["status"] != "active":
        raise ConflictError(f"league {league['name']!r} is finished")
    for other in store.list("teams", where={"league_id": values["league_id"]}):
        same_name = str(other["name"]).lower() == str(values["name"]).lower()
        if same_name and other["id"] != values.get("id"):
            raise ConflictError(
                f"team {values['name']!r} already exists in league {league['name']!r}"
            )


def _validate_player(store: Store, values: Record) -> None:
    team = store.get("teams", int(values["team_id"]))
    if team["status"] != "active":
        raise ConflictError(f"team {team['name']!r} has withdrawn")
    roster_rows = current_players(store, int(team["id"]))
    if len(roster_rows) >= int(team["roster_size"]):
        raise ConflictError(f"team {team['name']!r} roster is full ({team['roster_size']} players)")
    for other in roster_rows:
        if int(other["jersey_number"]) == int(values["jersey_number"]):
            raise ConflictError(
                f"jersey {values['jersey_number']} is already worn by {other['player_name']!r}"
            )
        if str(other["player_name"]).lower() == str(values["player_name"]).lower():
            raise ConflictError(f"{values['player_name']!r} is already registered")


def _team_in_league(store: Store, team_id: int, league_id: int, side: str) -> Record:
    team = store.get("teams", team_id)
    if int(team["league_id"]) != league_id:
        raise ValidationError(f"{side} team {team['name']!r} is not in this league")
    if team["status"] != "active":
        raise ConflictError(f"{side} team {team['name']!r} has withdrawn")
    return team


def _validate_game(store: Store, values: Record) -> None:
    league = store.get("leagues", int(values["league_id"]))
    home_id, away_id = int(values["home_team_id"]), int(values["away_team_id"])
    if home_id == away_id:
        raise ValidationError("a team cannot play itself")
    _team_in_league(store, home_id, int(league["id"]), "home")
    _team_in_league(store, away_id, int(league["id"]), "away")
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    season_start = parse_ts(str(league["season_starts_at"]))
    season_end = parse_ts(str(league["season_ends_at"]))
    if not season_start <= starts <= season_end:
        raise ValidationError("game starts outside the league season window")


def _validate_suspension(store: Store, values: Record) -> None:
    player = store.get("team_players", int(values["player_id"]))
    if creating(values):
        if player["status"] == "released":
            raise ConflictError(f"player {player['player_name']!r} has been released")
        if len(str(values["reason"]).strip()) < 10:
            raise ValidationError("suspension reason needs at least 10 characters")
        live = store.list(
            "player_suspensions", where={"player_id": player["id"], "status": "active"}
        )
        if live:
            raise ConflictError(
                f"{player['player_name']!r} already holds a live "
                f"{live[0]['games_banned']}-game suspension"
            )


def _validate_award(store: Store, values: Record) -> None:
    league = store.get("leagues", int(values["league_id"]))
    if values.get("team_id") is not None:
        team = store.get("teams", int(values["team_id"]))
        if int(team["league_id"]) != int(league["id"]):
            raise ValidationError(f"team {team['name']!r} is not in league {league['name']!r}")
    if creating(values):
        live = [
            row
            for row in store.list("league_awards", where={"league_id": league["id"]})
            if row["award_kind"] == values["award_kind"] and row["status"] == "awarded"
        ]
        if live:
            raise ConflictError(
                f"league {league['name']!r} already awarded {values['award_kind']} "
                f"to {live[0]['recipient_name']!r}"
            )


LEAGUE_SPEC = spec(
    "leagues",
    name=text(max_length=120),
    division=text(choices=DIVISIONS),
    season_starts_at=stamp(),
    season_ends_at=stamp(),
    status=status("active", ("active", "finished")),
    transitions={"active": ("finished",)},
    validate=_validate_league,
)

TEAM_SPEC = spec(
    "teams",
    league_id=ref(),
    name=text(max_length=80),
    captain_name=text(),
    roster_size=count(minimum=MIN_ROSTER, maximum=MAX_ROSTER),
    status=status("active", ("active", "withdrawn")),
    transitions={"active": ("withdrawn",)},
    validate=_validate_team,
)

PLAYER_SPEC = spec(
    "team_players",
    team_id=ref(),
    player_name=text(),
    position=text(choices=POSITIONS),
    jersey_number=count(minimum=1, maximum=99),
    registered_at=stamp(),
    status=status("active", ("active", "injured", "released")),
    transitions={"active": ("injured", "released"), "injured": ("active", "released")},
    before_create=_validate_player,
)

GAME_SPEC = spec(
    "games",
    league_id=ref(),
    home_team_id=ref(),
    away_team_id=ref(),
    starts_at=stamp(),
    home_goals=count(maximum=50, default=0),
    away_goals=count(maximum=50, default=0),
    status=status("scheduled", ("scheduled", "played", "forfeited", "cancelled")),
    forfeited_by=text(choices=("home", "away"), required=False),
    transitions={"scheduled": ("played", "forfeited", "cancelled")},
    before_create=_validate_game,
)

SUSPENSION_SPEC = spec(
    "player_suspensions",
    player_id=ref(),
    starts_at=stamp(),
    games_banned=count(minimum=1, maximum=MAX_GAMES_BANNED),
    reason=text(max_length=300),
    issued_by=text(),
    status=status("active", ("active", "served", "overturned")),
    served_at=stamp(required=False),
    transitions={"active": ("served", "overturned")},
    validate=_validate_suspension,
)

AWARD_SPEC = spec(
    "league_awards",
    league_id=ref(),
    award_kind=text(choices=AWARD_KINDS),
    recipient_name=text(),
    team_id=count(minimum=1, required=False),
    awarded_at=stamp(),
    status=status("awarded", ("awarded", "revoked")),
    transitions={"awarded": ("revoked",)},
    validate=_validate_award,
)

SPECS = {
    s.table: s
    for s in (LEAGUE_SPEC, TEAM_SPEC, PLAYER_SPEC, GAME_SPEC, SUSPENSION_SPEC, AWARD_SPEC)
}


# -- service layer ---------------------------------------------------
def suspend_player(
    store: Store, player_id: int, starts_at: str, games_banned: int, reason: str, issued_by: str
) -> Record:
    """Suspend a player for an exact number of games (manager)."""
    parse_ts(starts_at, "starts_at")
    return store.create(
        "player_suspensions",
        {
            "player_id": player_id,
            "starts_at": starts_at,
            "games_banned": games_banned,
            "reason": reason,
            "issued_by": issued_by,
        },
    )


def serve_suspension(store: Store, suspension_id: int, at: datetime) -> Record:
    """Mark a suspension served at an explicit date."""
    entry = store.get("player_suspensions", suspension_id)
    if entry["status"] != "active":
        raise ConflictError(f"suspension #{suspension_id} is {entry['status']}")
    if at < parse_ts(str(entry["starts_at"])):
        raise ValidationError("a suspension cannot be served before it starts")
    return store.transition(
        "player_suspensions", suspension_id, "served", {"served_at": format_ts(at)}
    )


def player_eligibility(store: Store, player_id: int, at: datetime) -> Record:
    """May this player play at an explicit date, and if not, why?"""
    player = store.get("team_players", player_id)
    result: Record = {
        "player_id": player_id,
        "player_name": player["player_name"],
        "eligible": player["status"] == "active",
        "reason": "active roster player" if player["status"] == "active" else player["status"],
        "games_banned": 0,
    }
    for row in store.list("player_suspensions", where={"player_id": player_id, "status": "active"}):
        if parse_ts(str(row["starts_at"])) <= at:
            result["eligible"] = False
            result["reason"] = f"suspended for {row['games_banned']} game(s)"
            result["games_banned"] = row["games_banned"]
            result["suspension_id"] = row["id"]
    return result


def award_league_honour(
    store: Store,
    league_id: int,
    award_kind: str,
    recipient_name: str,
    awarded_at: str,
    team_id: int | None = None,
) -> Record:
    """Award one live honour per kind per league (manager)."""
    parse_ts(awarded_at, "awarded_at")
    values: Record = {
        "league_id": league_id,
        "award_kind": award_kind,
        "recipient_name": recipient_name,
        "awarded_at": awarded_at,
    }
    if team_id is not None:
        values["team_id"] = team_id
    return store.create("league_awards", values)


# -- CLI layer -------------------------------------------------------
add_league = commands.creator("leagues", ("name", "division", "season_starts_at", "season_ends_at"))
list_leagues = commands.lister("leagues", order="name", filters=("division", "status"))
add_team = commands.creator("teams", ("league_id", "name", "captain_name", "roster_size"))
list_teams = commands.lister("teams", order="name", int_filters=("league_id",))
schedule_game = commands.creator(
    "games", ("league_id", "home_team_id", "away_team_id", "starts_at")
)
list_games = commands.lister(
    "games", order="starts_at", filters=("status",), int_filters=("league_id",)
)
register_player = commands.creator(
    "team_players", ("team_id", "player_name", "position", "jersey_number", "registered_at")
)
list_players = commands.lister(
    "team_players", order="jersey_number", filters=("status",), int_filters=("team_id",)
)
release_player = commands.transitioner("team_players", "released")
injure_player = commands.transitioner("team_players", "injured")
return_player = commands.transitioner("team_players", "active")
cancel_game = commands.transitioner("games", "cancelled")
list_suspensions = commands.lister(
    "player_suspensions", order="starts_at", filters=("status",), int_filters=("player_id",)
)
overturn_suspension = commands.transitioner("player_suspensions", "overturned")
list_awards = commands.lister(
    "league_awards",
    order="awarded_at",
    filters=("award_kind", "status"),
    int_filters=("league_id",),
)
revoke_award = commands.transitioner("league_awards", "revoked")


@commands.options("player_id", "starts_at", "games_banned", "reason")
def player_suspend(ctx: commands.Context, args: commands.Args) -> Record:
    """Suspend a player for an exact number of games (manager)."""
    return suspend_player(
        ctx.store,
        commands.require_int(args, "player_id"),
        commands.require(args, "starts_at"),
        commands.require_int(args, "games_banned"),
        commands.require(args, "reason"),
        ctx.actor.name,
    )


@commands.options("id", "at")
def suspension_serve(ctx: commands.Context, args: commands.Args) -> Record:
    """Mark a suspension served (manager)."""
    return serve_suspension(
        ctx.store, commands.require_int(args, "id"), commands.require_date(args, "at")
    )


@commands.options("player_id", "at")
def player_check(ctx: commands.Context, args: commands.Args) -> Record:
    """May this player play at a date?"""
    return player_eligibility(
        ctx.store, commands.require_int(args, "player_id"), commands.require_date(args, "at")
    )


@commands.options("league_id", "award_kind", "recipient_name", "awarded_at", "team_id")
def award_add(ctx: commands.Context, args: commands.Args) -> Record:
    """Award a league honour (manager)."""
    return award_league_honour(
        ctx.store,
        commands.require_int(args, "league_id"),
        commands.require(args, "award_kind"),
        commands.require(args, "recipient_name"),
        commands.require(args, "awarded_at"),
        commands.require_int(args, "team_id") if "team_id" in args else None,
    )


COMMANDS = (
    commands.registry(
        "leagues",
        ("add", "Create a league season.", add_league),
        ("list", "List leagues.", list_leagues),
        ("award-add", "Award a league honour (manager).", award_add),
        ("awards", "League awards.", list_awards),
        ("award-revoke", "Revoke a league award (manager).", revoke_award),
    )
    + commands.registry(
        "teams",
        ("add", "Register a team in a league.", add_team),
        ("list", "List teams.", list_teams),
    )
    + commands.registry(
        "players",
        ("register", "Register a player to a team.", register_player),
        ("list", "List players (names are sensitive).", list_players),
        ("release", "Release a player from the roster.", release_player),
        ("injure", "Mark a player injured.", injure_player),
        ("return", "Return an injured player to active.", return_player),
        ("suspend", "Suspend a player (manager).", player_suspend),
        ("suspensions", "Player suspensions (manager).", list_suspensions),
        ("suspension-serve", "Mark a suspension served (manager).", suspension_serve),
        ("suspension-overturn", "Overturn a suspension (manager).", overturn_suspension),
        ("check", "May this player play at a date?", player_check),
    )
    + commands.registry(
        "games",
        ("schedule", "Schedule a league game.", schedule_game),
        ("list", "List games.", list_games),
        ("cancel", "Cancel a scheduled game.", cancel_game),
    )
)
