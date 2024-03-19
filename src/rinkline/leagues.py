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
from rinkline.store import Record, Spec, Store, count, ref, stamp, status, text

POINTS_WIN = 3
POINTS_DRAW = 1
FORFEIT_GOALS = 3
MIN_ROSTER = 6
MAX_ROSTER = 25
DIVISIONS = ("youth", "adult", "veteran", "mixed")
POSITIONS = ("goalie", "defence", "forward")
PLAYOFF_TEAMS = 4
FORM_GAMES = 5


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


def current_players(store: Store, team_id: int) -> list[Record]:
    """Players still on the roster: active or injured, never released."""
    return [
        row
        for row in store.list("team_players", where={"team_id": team_id})
        if row["status"] in ("active", "injured")
    ]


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


def _blank_row(team: Record) -> Record:
    return {
        "team_id": int(team["id"]),
        "team": team["name"],
        "played": 0,
        "won": 0,
        "drawn": 0,
        "lost": 0,
        "goals_for": 0,
        "goals_against": 0,
        "points": 0,
        "home_points": 0,
        "away_points": 0,
        "clean_sheets": 0,
        "form": "",
    }


def _apply_result(row: Record, scored: int, conceded: int, venue_points: str) -> None:
    row["played"] += 1
    row["goals_for"] += scored
    row["goals_against"] += conceded
    if conceded == 0:
        row["clean_sheets"] += 1
    if scored > conceded:
        row["won"] += 1
        row["points"] += POINTS_WIN
        row[venue_points] += POINTS_WIN
        row["form"] += "W"
    elif scored < conceded:
        row["lost"] += 1
        row["form"] += "L"
    else:
        row["drawn"] += 1
        row["points"] += POINTS_DRAW
        row[venue_points] += POINTS_DRAW
        row["form"] += "D"


def compute_standings(teams: list[Record], games: list[Record]) -> list[Record]:
    """League table from played/forfeited games; pure and deterministic.

    Games apply in chronological order so each team's form string is
    its true last five results, oldest first.
    """
    table = {int(team["id"]): _blank_row(team) for team in teams}
    counted = [g for g in games if g["status"] in ("played", "forfeited")]
    for game in sorted(counted, key=lambda g: (str(g["starts_at"]), int(g["id"]))):
        home = table[int(game["home_team_id"])]
        away = table[int(game["away_team_id"])]
        _apply_result(home, int(game["home_goals"]), int(game["away_goals"]), "home_points")
        _apply_result(away, int(game["away_goals"]), int(game["home_goals"]), "away_points")
    rows = list(table.values())
    for row in rows:
        row["goal_difference"] = row["goals_for"] - row["goals_against"]
        row["form"] = row["form"][-FORM_GAMES:]
    rows.sort(key=lambda r: (-r["points"], -r["goal_difference"], -r["goals_for"], r["team"]))
    for position, row in enumerate(rows, start=1):
        row["position"] = position
    return rows


def playoff_pairings(table: list[Record]) -> list[Record]:
    """Semifinal seeds 1v4 and 2v3 from a finished standings table."""
    if len(table) < PLAYOFF_TEAMS:
        raise ValidationError(f"playoffs need at least {PLAYOFF_TEAMS} teams")
    seeds = table[:PLAYOFF_TEAMS]
    pairings = []
    for high, low in ((seeds[0], seeds[3]), (seeds[1], seeds[2])):
        pairings.append(
            {
                "semifinal": f"{high['position']}v{low['position']}",
                "home_team_id": high["team_id"],
                "home_team": high["team"],
                "away_team_id": low["team_id"],
                "away_team": low["team"],
            }
        )
    return pairings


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


def _scheduled_game(ctx: commands.Context, args: commands.Args) -> Record:
    game = ctx.store.get("games", commands.require_int(args, "id"))
    if game["status"] != "scheduled":
        raise ConflictError(f"game #{game['id']} is already {game['status']}")
    return game


@commands.options("id", "home_goals", "away_goals")
def record_result(ctx: commands.Context, args: commands.Args) -> Record:
    game = _scheduled_game(ctx, args)
    return ctx.store.transition(
        "games",
        int(game["id"]),
        "played",
        {
            "home_goals": commands.require_int(args, "home_goals"),
            "away_goals": commands.require_int(args, "away_goals"),
        },
    )


@commands.options("id", "forfeited_by")
def forfeit_game(ctx: commands.Context, args: commands.Args) -> Record:
    game = _scheduled_game(ctx, args)
    side = commands.require(args, "forfeited_by")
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


def _league_table(ctx: commands.Context, league_id: int) -> list[Record]:
    ctx.store.get("leagues", league_id)  # must exist
    teams = ctx.store.list("teams", where={"league_id": league_id})
    games = ctx.store.list("games", where={"league_id": league_id})
    return compute_standings(teams, games)


@commands.options("league_id")
def standings(ctx: commands.Context, args: commands.Args) -> list[Record]:
    return _league_table(ctx, commands.require_int(args, "league_id"))


@commands.options("league_id")
def playoffs(ctx: commands.Context, args: commands.Args) -> Record:
    """Seed the semifinals, but only from a table that cannot move."""
    league_id = commands.require_int(args, "league_id")
    league = ctx.store.get("leagues", league_id)
    remaining = ctx.store.count("games", {"league_id": league_id, "status": "scheduled"})
    if remaining:
        raise ConflictError(f"{remaining} scheduled game(s) remain; table is not final")
    table = _league_table(ctx, league_id)
    return {
        "league_id": league_id,
        "league": league["name"],
        "semifinals": playoff_pairings(table),
        "champion_seed": table[0]["team"] if table else None,
    }


@commands.options("team_id")
def roster(ctx: commands.Context, args: commands.Args) -> Record:
    """Roster health: counts by state, goalie cover, and places left."""
    team = ctx.store.get("teams", commands.require_int(args, "team_id"))
    players = ctx.store.list("team_players", where={"team_id": team["id"]})
    active = [p for p in players if p["status"] == "active"]
    goalies = [p for p in active if p["position"] == "goalie"]
    current = len(current_players(ctx.store, int(team["id"])))
    return {
        "team_id": team["id"],
        "team": team["name"],
        "roster_size": team["roster_size"],
        "registered": current,
        "places_left": int(team["roster_size"]) - current,
        "active": len(active),
        "injured": sum(1 for p in players if p["status"] == "injured"),
        "released": sum(1 for p in players if p["status"] == "released"),
        "active_goalies": len(goalies),
        "needs_goalie": len(goalies) == 0,
        "players": sorted(players, key=lambda p: int(p["jersey_number"])),
    }


@commands.options("id", "starts_at")
def reschedule_game(ctx: commands.Context, args: commands.Args) -> Record:
    """Move a scheduled game inside its season, one game per team-day."""
    game = _scheduled_game(ctx, args)
    league = ctx.store.get("leagues", int(game["league_id"]))
    starts = commands.require_date(args, "starts_at")
    season_start = parse_ts(str(league["season_starts_at"]))
    season_end = parse_ts(str(league["season_ends_at"]))
    if not season_start <= starts <= season_end:
        raise ValidationError("game starts outside the league season window")
    day = starts.date()
    for other in ctx.store.list("games", where={"league_id": league["id"]}):
        if other["id"] == game["id"] or other["status"] != "scheduled":
            continue
        teams = {int(other["home_team_id"]), int(other["away_team_id"])}
        mine = {int(game["home_team_id"]), int(game["away_team_id"])}
        if teams & mine and parse_ts(str(other["starts_at"])).date() == day:
            raise ConflictError(f"a team already plays game #{other['id']} that day")
    return ctx.store.update("games", int(game["id"]), {"starts_at": args["starts_at"]})


@commands.options("id")
def withdraw_team(ctx: commands.Context, args: commands.Args) -> Record:
    """Withdraw a team only once its fixture list is empty."""
    team = commands.get_guarded(ctx, "teams", args, ("active",), "team #{id} is {status}")
    pending = [
        game
        for game in ctx.store.list("games", where={"league_id": team["league_id"]})
        if game["status"] == "scheduled"
        and int(team["id"]) in (int(game["home_team_id"]), int(game["away_team_id"]))
    ]
    if pending:
        raise ConflictError(f"team {team['name']!r} still has {len(pending)} scheduled game(s)")
    return ctx.store.transition("teams", int(team["id"]), "withdrawn")


COMMANDS = (
    commands.cmd("leagues add", "Create a league season.", add_league),
    commands.cmd("leagues list", "List leagues.", list_leagues),
    commands.cmd("leagues standings", "Computed league table with form.", standings),
    commands.cmd("leagues playoffs", "Seed semifinals from the final table.", playoffs),
    commands.cmd("teams add", "Register a team in a league.", add_team),
    commands.cmd("teams list", "List teams.", list_teams),
    commands.cmd("teams roster", "Roster health and goalie cover.", roster),
    commands.cmd("teams withdraw", "Withdraw a team with no fixtures left.", withdraw_team),
    commands.cmd("players register", "Register a player to a team.", register_player),
    commands.cmd("players list", "List players (names are sensitive).", list_players),
    commands.cmd("players release", "Release a player from the roster.", release_player),
    commands.cmd("players injure", "Mark a player injured.", injure_player),
    commands.cmd("players return", "Return an injured player to active.", return_player),
    commands.cmd("games schedule", "Schedule a league game.", schedule_game),
    commands.cmd("games list", "List games.", list_games),
    commands.cmd("games record", "Record a final score.", record_result),
    commands.cmd("games forfeit", "Record a 3-0 forfeit.", forfeit_game),
    commands.cmd("games reschedule", "Move a game inside the season.", reschedule_game),
    commands.cmd("games cancel", "Cancel a scheduled game.", cancel_game),
)
