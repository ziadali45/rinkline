"""Leagues, teams, games, and standings.

Rules unique to this slice:
- A team name is unique inside its league, not globally: two leagues
  may both have a "Polar Bears", one league may not have two.
- Games only count inside the league's season window, both teams must
  belong to that league, and a team never plays itself.
- Standings are computed, never stored: 3 points for a win, 1 for a
  draw, a forfeit is recorded as a 3-0 win for the team that showed
  up. Ties break on goal difference, then goals for, then team name,
  so the table is total and deterministic.
- A roster needs at least 6 skaters (a line plus a goalie) and at
  most 25; results cannot be recorded twice.
"""

from __future__ import annotations

from rinkline.commands import Args, Command, Context, creator, lister, require, require_int
from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, ref, stamp, status, text

POINTS_WIN = 3
POINTS_DRAW = 1
FORFEIT_GOALS = 3
MIN_ROSTER = 6
MAX_ROSTER = 25
DIVISIONS = ("youth", "adult", "veteran", "mixed")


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
    status_field="status",
    transitions={"active": ("finished",), "finished": ()},
    before_create=_validate_league,
    before_update=_validate_league,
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
    status_field="status",
    transitions={"active": ("withdrawn",), "withdrawn": ()},
    before_create=_validate_team,
    before_update=_validate_team,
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
    status_field="status",
    transitions={
        "scheduled": ("played", "forfeited", "cancelled"),
        "played": (),
        "forfeited": (),
        "cancelled": (),
    },
    before_create=_validate_game,
)

SPECS = {spec.table: spec for spec in (LEAGUE_SPEC, TEAM_SPEC, GAME_SPEC)}


def compute_standings(teams: list[Record], games: list[Record]) -> list[Record]:
    """League table from played/forfeited games; pure and deterministic."""
    table: dict[int, Record] = {
        int(team["id"]): {
            "team_id": int(team["id"]),
            "team": team["name"],
            "played": 0,
            "won": 0,
            "drawn": 0,
            "lost": 0,
            "goals_for": 0,
            "goals_against": 0,
            "points": 0,
        }
        for team in teams
    }
    for game in games:
        if game["status"] not in ("played", "forfeited"):
            continue
        home, away = table[int(game["home_team_id"])], table[int(game["away_team_id"])]
        home_goals, away_goals = int(game["home_goals"]), int(game["away_goals"])
        for row, scored, conceded in (
            (home, home_goals, away_goals),
            (away, away_goals, home_goals),
        ):
            row["played"] += 1
            row["goals_for"] += scored
            row["goals_against"] += conceded
        if home_goals > away_goals:
            home["won"] += 1
            home["points"] += POINTS_WIN
            away["lost"] += 1
        elif away_goals > home_goals:
            away["won"] += 1
            away["points"] += POINTS_WIN
            home["lost"] += 1
        else:
            for row in (home, away):
                row["drawn"] += 1
                row["points"] += POINTS_DRAW
    rows = list(table.values())
    for row in rows:
        row["goal_difference"] = row["goals_for"] - row["goals_against"]
    rows.sort(key=lambda r: (-r["points"], -r["goal_difference"], -r["goals_for"], r["team"]))
    for position, row in enumerate(rows, start=1):
        row["position"] = position
    return rows


add_league = creator("leagues", ("name", "division", "season_starts_at", "season_ends_at"))
list_leagues = lister("leagues", order="name", filters=("division", "status"))
add_team = creator("teams", ("league_id", "name", "captain_name", "roster_size"))
list_teams = lister("teams", order="name", int_filters=("league_id",))
schedule_game = creator("games", ("league_id", "home_team_id", "away_team_id", "starts_at"))
list_games = lister("games", order="starts_at", filters=("status",), int_filters=("league_id",))


def _scheduled_game(ctx: Context, args: Args) -> Record:
    game = ctx.store.get("games", require_int(args, "id"))
    if game["status"] != "scheduled":
        raise ConflictError(f"game #{game['id']} is already {game['status']}")
    return game


def record_result(ctx: Context, args: Args) -> Record:
    game = _scheduled_game(ctx, args)
    return ctx.store.transition(
        "games",
        int(game["id"]),
        "played",
        {
            "home_goals": require_int(args, "home_goals"),
            "away_goals": require_int(args, "away_goals"),
        },
    )


def forfeit_game(ctx: Context, args: Args) -> Record:
    game = _scheduled_game(ctx, args)
    side = require(args, "forfeited_by")
    if side not in ("home", "away"):
        raise ValidationError(f"forfeited_by must be home or away: {side!r}")
    goals = (
        {"home_goals": 0, "away_goals": FORFEIT_GOALS}
        if side == "home"
        else {"home_goals": FORFEIT_GOALS, "away_goals": 0}
    )
    return ctx.store.transition(
        "games", int(game["id"]), "forfeited", {**goals, "forfeited_by": side}
    )


def standings(ctx: Context, args: Args) -> list[Record]:
    league_id = require_int(args, "league_id")
    ctx.store.get("leagues", league_id)  # must exist
    teams = ctx.store.list("teams", where={"league_id": league_id})
    games = ctx.store.list("games", where={"league_id": league_id})
    return compute_standings(teams, games)


COMMANDS = (
    Command(
        "leagues add",
        "Create a league season.",
        add_league,
        ("name", "division", "season_starts_at", "season_ends_at"),
    ),
    Command("leagues list", "List leagues.", list_leagues, ("division", "status")),
    Command("leagues standings", "Computed league table.", standings, ("league_id",)),
    Command(
        "teams add",
        "Register a team in a league.",
        add_team,
        ("league_id", "name", "captain_name", "roster_size"),
    ),
    Command("teams list", "List teams.", list_teams, ("league_id",)),
    Command(
        "games schedule",
        "Schedule a league game.",
        schedule_game,
        ("league_id", "home_team_id", "away_team_id", "starts_at"),
    ),
    Command("games list", "List games.", list_games, ("league_id", "status")),
    Command(
        "games record", "Record a final score.", record_result, ("id", "home_goals", "away_goals")
    ),
    Command("games forfeit", "Record a 3-0 forfeit.", forfeit_game, ("id", "forfeited_by")),
)
