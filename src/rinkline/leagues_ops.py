"""League outcomes: standings, playoffs, rosters, fixtures.

Split from ``tournaments`` so that module keeps brackets; this
module owns what happens to league fixtures once they exist.
Roster counts, same-day clashes, and pending fixtures are SQL
aggregates and bounded queries, not whole tables filtered in
Python; only the rows a report actually names leave the database.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.leagues_standings import compute_standings, playoff_pairings
from rinkline.store import Record, Spec
from rinkline.tournaments import _scheduled_game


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
    # Counts aggregate in SQL; the player rows themselves are the
    # report, ordered by jersey number in the query.
    by_status = ctx.store.group_counts(
        "team_players",
        "status",
        where={"team_id": team["id"]},
        choices=("active", "injured", "released"),
    )
    goalies = ctx.store.count(
        "team_players",
        {"team_id": team["id"], "status": "active", "position": "goalie"},
    )
    current = ctx.store.count(
        "team_players", {"team_id": team["id"], "status": ("active", "injured")}
    )
    return {
        "team_id": team["id"],
        "team": team["name"],
        "roster_size": team["roster_size"],
        "registered": current,
        "places_left": int(team["roster_size"]) - current,
        "active": by_status["active"],
        "injured": by_status["injured"],
        "released": by_status["released"],
        "active_goalies": goalies,
        "needs_goalie": goalies == 0,
        "players": ctx.store.list(
            "team_players", where={"team_id": team["id"]}, order="jersey_number"
        ),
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
    # Only that day's scheduled games in this league can clash, so
    # the window and status filter run in SQL; the team overlap is
    # checked over that bounded day, not the league's whole history.
    day_start = starts.replace(hour=0, minute=0, second=0, microsecond=0)
    same_day = ctx.store.list_between(
        "games",
        "starts_at",
        format_ts(day_start),
        format_ts(day_start + timedelta(days=1)),
        where={"league_id": league["id"], "status": "scheduled"},
        exclude={"id": game["id"]},
    )
    mine = {int(game["home_team_id"]), int(game["away_team_id"])}
    for other in same_day:
        teams = {int(other["home_team_id"]), int(other["away_team_id"])}
        if teams & mine:
            raise ConflictError(f"a team already plays game #{other['id']} that day")
    return ctx.store.update("games", int(game["id"]), {"starts_at": args["starts_at"]})


@commands.options("id")
def withdraw_team(ctx: commands.Context, args: commands.Args) -> Record:
    """Withdraw a team only once its fixture list is empty."""
    team = commands.get_guarded(ctx, "teams", args, ("active",), "team #{id} is {status}")
    # Pending fixtures count in SQL, home and away; no game rows
    # are loaded to discover the team still has some.
    pending = ctx.store.count(
        "games",
        {"league_id": team["league_id"], "status": "scheduled", "home_team_id": team["id"]},
    ) + ctx.store.count(
        "games",
        {"league_id": team["league_id"], "status": "scheduled", "away_team_id": team["id"]},
    )
    if pending:
        raise ConflictError(f"team {team['name']!r} still has {pending} scheduled game(s)")
    return ctx.store.transition("teams", int(team["id"]), "withdrawn")


SPECS: dict[str, Spec] = {}

COMMANDS = (
    commands.cmd("leagues standings", "Computed league table with form.", standings),
    commands.cmd("leagues playoffs", "Seed semifinals from the final table.", playoffs),
    commands.cmd("teams roster", "Roster health and goalie cover.", roster),
    commands.cmd("teams withdraw", "Withdraw a team with no fixtures left.", withdraw_team),
    commands.cmd("games reschedule", "Move a game inside the season.", reschedule_game),
)
