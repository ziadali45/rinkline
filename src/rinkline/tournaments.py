"""League game outcomes and single-elimination tournament brackets.

Recording results, forfeits, standings, playoffs, rosters,
rescheduling, and withdrawal moved here from ``leagues`` so that
module keeps league, team, player, and game registration; this
module owns what happens once fixtures exist.

Bracket rules unique to this slice:
- A tournament seeds 4 or 8 teams from the final league table,
  and only once no scheduled league games remain, for the same
  reason playoff seeding waits: a table that can still move would
  bake in a guess. Seeds pair strongest against weakest
  (1v4, 2v3 in a four; 1v8, 4v5, 2v7, 3v6 in an eight) so the
  top two seeds can only meet in the final.
- Bracket games cannot draw. The winner advances immediately:
  when both feeders of a next-round slot are decided, that match
  is created in the same transaction as the result that decided
  it, so the bracket on disk is always the bracket as played.
- Winning the final crowns the champion and completes the
  tournament in that same transaction. Team names and scores are
  public, so bracket reads stay viewer; creating a tournament
  needs a manager and recording a result an operator.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.leagues_standings import compute_standings, playoff_pairings
from rinkline.store import Record, Spec, Store, count, ref, stamp, status, text

FORFEIT_GOALS = 3
TOURNAMENT_SIZES = (4, 8)
ROUND_NAMES = {4: ("semifinal", "final"), 8: ("quarterfinal", "semifinal", "final")}
# Seed pairings per size, ordered so winners feed the next round in
# slot order and the top two seeds sit in opposite halves.
SEED_PAIRINGS = {
    4: ((1, 4), (2, 3)),
    8: ((1, 8), (4, 5), (2, 7), (3, 6)),
}


def current_players(store: Store, team_id: int) -> list[Record]:
    """Players still on the roster: active or injured, never released."""
    return [
        row
        for row in store.list("team_players", where={"team_id": team_id})
        if row["status"] in ("active", "injured")
    ]


def _validate_tournament(store: Store, values: Record) -> None:
    league = store.get("leagues", int(values["league_id"]))
    if int(values["team_count"]) not in TOURNAMENT_SIZES:
        raise ValidationError(f"team_count must be 4 or 8: {values['team_count']}")
    for other in store.list("tournaments", where={"league_id": league["id"]}):
        if str(other["name"]).lower() == str(values["name"]).lower():
            raise ConflictError(
                f"tournament {values['name']!r} already exists in league {league['name']!r}"
            )


TOURNAMENT_SPEC = Spec(
    table="tournaments",
    fields=(
        ref("league_id"),
        text("name", 120),
        stamp("starts_at"),
        count("team_count", minimum=4, maximum=8),
        status("seeded", ("seeded", "in_progress", "completed", "cancelled")),
        count("champion_team_id", minimum=1, required=False),
    ),
    transitions={
        "seeded": ("in_progress", "cancelled"),
        "in_progress": ("completed", "cancelled"),
    },
    before_create=_validate_tournament,
)


def _validate_bracket_match(store: Store, values: Record) -> None:
    if int(values["home_team_id"]) == int(values["away_team_id"]):
        raise ValidationError("a team cannot play itself in a bracket")
    tournament = store.get("tournaments", int(values["tournament_id"]))
    for side in ("home_team_id", "away_team_id"):
        team = store.get("teams", int(values[side]))
        if int(team["league_id"]) != int(tournament["league_id"]):
            raise ValidationError(f"team {team['name']!r} is not in this league")


BRACKET_SPEC = Spec(
    table="bracket_matches",
    fields=(
        ref("tournament_id"),
        text("round_name", choices=("quarterfinal", "semifinal", "final")),
        count("slot", minimum=1, maximum=4),
        count("home_team_id", minimum=1),
        count("away_team_id", minimum=1),
        count("home_goals", maximum=50, default=0),
        count("away_goals", maximum=50, default=0),
        count("winner_team_id", minimum=1, required=False),
        status("scheduled", ("scheduled", "played")),
    ),
    transitions={"scheduled": ("played",)},
    before_create=_validate_bracket_match,
)

SPECS = {spec.table: spec for spec in (TOURNAMENT_SPEC, BRACKET_SPEC)}

list_tournaments = commands.lister(
    "tournaments", order="starts_at", filters=("status",), int_filters=("league_id",)
)


def seed_order(team_count: int) -> tuple[tuple[int, int], ...]:
    try:
        return SEED_PAIRINGS[team_count]
    except KeyError:
        raise ValidationError(f"team_count must be 4 or 8: {team_count}") from None


@commands.options("league_id", "name", "starts_at", "team_count")
def create_tournament(ctx: commands.Context, args: commands.Args) -> Record:
    """Seed a bracket from the final table, strongest against weakest."""
    league_id = commands.require_int(args, "league_id")
    league = ctx.store.get("leagues", league_id)
    team_count = commands.require_int(args, "team_count")
    pairings = seed_order(team_count)
    remaining = ctx.store.count("games", {"league_id": league_id, "status": "scheduled"})
    if remaining:
        raise ConflictError(f"{remaining} scheduled game(s) remain; table is not final")
    teams = ctx.store.list("teams", where={"league_id": league_id})
    active = [team for team in teams if team["status"] == "active"]
    if len(active) < team_count:
        raise ConflictError(
            f"league {league['name']!r} has {len(active)} active teams, needs {team_count}"
        )
    table = compute_standings(teams, ctx.store.list("games", where={"league_id": league_id}))
    seeded = [row for row in table if row["team_id"] in {int(t["id"]) for t in active}]
    first_round = ROUND_NAMES[team_count][0]
    with ctx.store.transaction():
        tournament = ctx.store.create(
            "tournaments",
            {
                "league_id": league_id,
                "name": commands.require(args, "name"),
                "starts_at": commands.require(args, "starts_at"),
                "team_count": team_count,
            },
        )
        matches = []
        for slot, (home_seed, away_seed) in enumerate(pairings, start=1):
            matches.append(
                ctx.store.create(
                    "bracket_matches",
                    {
                        "tournament_id": tournament["id"],
                        "round_name": first_round,
                        "slot": slot,
                        "home_team_id": seeded[home_seed - 1]["team_id"],
                        "away_team_id": seeded[away_seed - 1]["team_id"],
                    },
                )
            )
    tournament["matches"] = matches
    tournament["seeds"] = [
        {"seed": index + 1, "team_id": row["team_id"], "team": row["team"]}
        for index, row in enumerate(seeded[:team_count])
    ]
    return tournament


@commands.options("id")
def show_tournament(ctx: commands.Context, args: commands.Args) -> Record:
    tournament = ctx.store.get("tournaments", commands.require_int(args, "id"))
    names = {int(team["id"]): team["name"] for team in ctx.store.list("teams")}
    matches = ctx.store.list(
        "bracket_matches", where={"tournament_id": tournament["id"]}, order="id"
    )
    for match in matches:
        match["home_team"] = names.get(int(match["home_team_id"]))
        match["away_team"] = names.get(int(match["away_team_id"]))
        winner = match["winner_team_id"]
        match["winner_team"] = names.get(int(winner)) if winner else None
    tournament["matches"] = matches
    champion = tournament["champion_team_id"]
    tournament["champion_team"] = names.get(int(champion)) if champion else None
    return tournament


def _advance(ctx: commands.Context, tournament: Record, match: Record) -> Record | None:
    """Create the next-round match once both its feeders are decided."""
    rounds = ROUND_NAMES[int(tournament["team_count"])]
    round_index = rounds.index(str(match["round_name"]))
    if round_index == len(rounds) - 1:
        return None
    slot = int(match["slot"])
    next_slot = (slot + 1) // 2
    sibling_slot = slot + 1 if slot % 2 == 1 else slot - 1
    siblings = ctx.store.list("bracket_matches", where={"tournament_id": tournament["id"]})
    sibling = next(
        (
            row
            for row in siblings
            if row["round_name"] == match["round_name"] and int(row["slot"]) == sibling_slot
        ),
        None,
    )
    if sibling is None or sibling["status"] != "played":
        return None
    first, second = (match, sibling) if slot % 2 == 1 else (sibling, match)
    return ctx.store.create(
        "bracket_matches",
        {
            "tournament_id": tournament["id"],
            "round_name": rounds[round_index + 1],
            "slot": next_slot,
            "home_team_id": first["winner_team_id"],
            "away_team_id": second["winner_team_id"],
        },
    )


@commands.options("id", "home_goals", "away_goals")
def record_bracket_result(ctx: commands.Context, args: commands.Args) -> Record:
    """Record a bracket score; winner advances, champion is crowned."""
    match = commands.get_guarded(
        ctx, "bracket_matches", args, ("scheduled",), "bracket match #{id} is {status}"
    )
    home_goals = commands.require_int(args, "home_goals")
    away_goals = commands.require_int(args, "away_goals")
    if home_goals == away_goals:
        raise ValidationError("a bracket match cannot draw; someone must advance")
    winner = match["home_team_id"] if home_goals > away_goals else match["away_team_id"]
    tournament = ctx.store.get("tournaments", int(match["tournament_id"]))
    with ctx.store.transaction():
        played = ctx.store.transition(
            "bracket_matches",
            int(match["id"]),
            "played",
            {
                "home_goals": home_goals,
                "away_goals": away_goals,
                "winner_team_id": winner,
            },
        )
        if tournament["status"] == "seeded":
            tournament = ctx.store.transition("tournaments", int(tournament["id"]), "in_progress")
        if match["round_name"] == "final":
            tournament = ctx.store.transition(
                "tournaments",
                int(tournament["id"]),
                "completed",
                {"champion_team_id": winner},
            )
            played["champion_team_id"] = winner
        else:
            nxt = _advance(ctx, tournament, played)
            played["next_match_id"] = nxt["id"] if nxt else None
    played["tournament_status"] = tournament["status"]
    return played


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
    commands.cmd("leagues standings", "Computed league table with form.", standings),
    commands.cmd("leagues playoffs", "Seed semifinals from the final table.", playoffs),
    commands.cmd("teams roster", "Roster health and goalie cover.", roster),
    commands.cmd("teams withdraw", "Withdraw a team with no fixtures left.", withdraw_team),
    commands.cmd("games record", "Record a final score.", record_result),
    commands.cmd("games forfeit", "Record a 3-0 forfeit.", forfeit_game),
    commands.cmd("games reschedule", "Move a game inside the season.", reschedule_game),
    commands.cmd("tournaments create", "Seed a bracket from the final table.", create_tournament),
    commands.cmd("tournaments list", "List tournaments.", list_tournaments),
    commands.cmd("tournaments show", "Show a bracket with team names.", show_tournament),
    commands.cmd(
        "tournaments record", "Record a bracket result; winner advances.", record_bracket_result
    ),
)
