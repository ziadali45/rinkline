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

from rinkline import commands
from rinkline.leagues_services import (
    AWARD_KINDS,
    AWARD_SPEC,
    DIVISIONS,
    GAME_SPEC,
    LEAGUE_SPEC,
    MAX_GAMES_BANNED,
    MAX_ROSTER,
    MIN_ROSTER,
    PLAYER_SPEC,
    POSITIONS,
    SPECS,
    SUSPENSION_SPEC,
    TEAM_SPEC,
    award_league_honour,
    player_eligibility,
    serve_suspension,
    suspend_player,
)
from rinkline.leagues_standings import compute_standings, playoff_pairings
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
    "AWARD_KINDS",
    "AWARD_SPEC",
    "COMMANDS",
    "DIVISIONS",
    "GAME_SPEC",
    "LEAGUE_SPEC",
    "MAX_GAMES_BANNED",
    "MAX_ROSTER",
    "MIN_ROSTER",
    "PLAYER_SPEC",
    "POSITIONS",
    "SPECS",
    "SUSPENSION_SPEC",
    "TEAM_SPEC",
    "award_league_honour",
    "compute_standings",
    "current_players",
    "forfeit_game",
    "player_eligibility",
    "playoff_pairings",
    "playoffs",
    "record_result",
    "reschedule_game",
    "roster",
    "serve_suspension",
    "standings",
    "suspend_player",
    "withdraw_team",
]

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


player_suspend = commands.delegate(
    suspend_player,
    "player_id:int",
    "starts_at",
    "games_banned:int",
    "reason",
    "@actor",
)


suspension_serve = commands.delegate(serve_suspension, "id:int", "at:date")


player_check = commands.delegate(player_eligibility, "player_id:int", "at:date")


award_add = commands.delegate(
    award_league_honour,
    "league_id:int",
    "award_kind",
    "recipient_name",
    "awarded_at",
    "team_id:int?",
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
