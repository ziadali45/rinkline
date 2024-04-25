"""Leagues, teams, players, games, standings, and playoffs.

Rules unique to this slice:
- A team name is unique inside its league, not globally: two leagues
  may both have a "Polar Bears", one league may not have two.
- Games only count inside the league's season window, both teams must
  belong to that league, and a team never plays itself.
- Standings are computed, never stored: 3 points for a win, 1 for a
  draw, a forfeit is recorded as a 3-0 win for the team that showed
  up. Ties break on goal difference, then goals for, then team name,
  so the table is total and deterministic. Each row also carries
  home/away points, clean sheets, and the last-five form string in
  chronological order, all derived from the same game rows.
- A roster needs at least 6 skaters (a line plus a goalie) and at
  most 25. Registered players may not exceed the declared roster
  size, jersey numbers are unique among a team's current players,
  and the roster report flags a team with no active goalie.
  Player names are personal data: roster reads need an operator.
- Playoffs seed 1v4 and 2v3 from the final table, and only once no
  scheduled games remain: seeding a table that can still move would
  bake in a guess. Rescheduling keeps the game inside the season
  and refuses a second game for either team on the same UTC day.
- A team with scheduled games cannot withdraw; cancel or play them
  first, so opponents are never left with phantom fixtures.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.leagues_standings import (
    compute_standings,
    playoff_pairings,
)
from rinkline.store import Record, Spec, Store, count, ref, stamp, status, text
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


def _validate_league(_store: Store, values: Record) -> None:
    starts = parse_ts(str(values["season_starts_at"]), "season_starts_at")
    ends = parse_ts(str(values["season_ends_at"]), "season_ends_at")
    require_order(starts, ends, "season")
    if (ends - starts).days < 28:
        raise ValidationError("a season runs at least 28 days")


LEAGUE_SPEC = Spec(
    table="leagues",
    fields=(
        text("name", 120),
        text("division", choices=DIVISIONS),
        stamp("season_starts_at"),
        stamp("season_ends_at"),
        status("active", ("active", "finished")),
    ),
    transitions={"active": ("finished",)},
    validate=_validate_league,
)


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


TEAM_SPEC = Spec(
    table="teams",
    fields=(
        ref("league_id"),
        text("name", 80),
        text("captain_name"),
        count("roster_size", minimum=MIN_ROSTER, maximum=MAX_ROSTER),
        status("active", ("active", "withdrawn")),
    ),
    transitions={"active": ("withdrawn",)},
    validate=_validate_team,
)


def _validate_player(store: Store, values: Record) -> None:
    team = store.get("teams", int(values["team_id"]))
    if team["status"] != "active":
        raise ConflictError(f"team {team['name']!r} has withdrawn")
    roster = current_players(store, int(team["id"]))
    if len(roster) >= int(team["roster_size"]):
        raise ConflictError(f"team {team['name']!r} roster is full ({team['roster_size']} players)")
    for other in roster:
        if int(other["jersey_number"]) == int(values["jersey_number"]):
            raise ConflictError(
                f"jersey {values['jersey_number']} is already worn by {other['player_name']!r}"
            )
        if str(other["player_name"]).lower() == str(values["player_name"]).lower():
            raise ConflictError(f"{values['player_name']!r} is already registered")


PLAYER_SPEC = Spec(
    table="team_players",
    fields=(
        ref("team_id"),
        text("player_name"),
        text("position", choices=POSITIONS),
        count("jersey_number", minimum=1, maximum=99),
        stamp("registered_at"),
        status("active", ("active", "injured", "released")),
    ),
    transitions={"active": ("injured", "released"), "injured": ("active", "released")},
    before_create=_validate_player,
)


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


GAME_SPEC = Spec(
    table="games",
    fields=(
        ref("league_id"),
        ref("home_team_id"),
        ref("away_team_id"),
        stamp("starts_at"),
        count("home_goals", maximum=50, default=0),
        count("away_goals", maximum=50, default=0),
        status("scheduled", ("scheduled", "played", "forfeited", "cancelled")),
        text("forfeited_by", choices=("home", "away"), required=False),
    ),
    transitions={"scheduled": ("played", "forfeited", "cancelled")},
    before_create=_validate_game,
)

SPECS = {spec.table: spec for spec in (LEAGUE_SPEC, TEAM_SPEC, PLAYER_SPEC, GAME_SPEC)}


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


COMMANDS = (
    commands.cmd("leagues add", "Create a league season.", add_league),
    commands.cmd("leagues list", "List leagues.", list_leagues),
    commands.cmd("teams add", "Register a team in a league.", add_team),
    commands.cmd("teams list", "List teams.", list_teams),
    commands.cmd("players register", "Register a player to a team.", register_player),
    commands.cmd("players list", "List players (names are sensitive).", list_players),
    commands.cmd("players release", "Release a player from the roster.", release_player),
    commands.cmd("players injure", "Mark a player injured.", injure_player),
    commands.cmd("players return", "Return an injured player to active.", return_player),
    commands.cmd("games schedule", "Schedule a league game.", schedule_game),
    commands.cmd("games list", "List games.", list_games),
    commands.cmd("games cancel", "Cancel a scheduled game.", cancel_game),
)
