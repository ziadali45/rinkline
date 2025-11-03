"""Indoor bowls: rinks, teams, players, matches, ends, coaching.

Rules unique to this slice:
- A rink and a team cannot be double-booked, a team cannot play
  itself, and the rink fee follows the home division for the
  exact booked minutes.
- Ends record in sequence with the winner computed from shots;
  a match finishes only when every planned end is in, and
  league points add an ends bonus to the result.
- Bowl sets sit inside the legal weight band for their bias,
  and coaching fees split across the players sharing a session.
- Captain and player names and emails are sensitive: registers,
  positions, and the summary need a manager. Scheduling,
  scoring, and coaching are operator work; catalogue and quote
  name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.indoor_bowls_domain import (
    BIASES,
    COACHING_SPEC,
    DIVISIONS,
    END_SPEC,
    MATCH_SPEC,
    PLAYER_SPEC,
    RINK_SPEC,
    SET_SPEC,
    SPECS,
    SURFACES,
    TEAM_SPEC,
    basis_points,
    bowl_weight_ok,
    coaching_fee_cents,
    end_winner,
    ends_share_bp,
    grams_from_kg,
    handicap_adjusted,
    match_minutes,
    match_points,
    rink_fee_cents,
    shot_difference,
)
from rinkline.indoor_bowls_services import (
    abandon_match,
    book_coaching,
    bowls_summary,
    finish_match,
    hold_coaching,
    loan_set,
    match_position,
    matches_due,
    player_position,
    quote_bowls,
    record_end,
    return_set,
    schedule_match,
    start_match,
    team_position,
)

__all__ = [
    "BIASES",
    "COACHING_SPEC",
    "DIVISIONS",
    "END_SPEC",
    "MATCH_SPEC",
    "PLAYER_SPEC",
    "RINK_SPEC",
    "SET_SPEC",
    "SPECS",
    "SURFACES",
    "TEAM_SPEC",
    "abandon_match",
    "basis_points",
    "book_coaching",
    "bowl_weight_ok",
    "bowls_summary",
    "coaching_fee_cents",
    "end_winner",
    "ends_share_bp",
    "finish_match",
    "grams_from_kg",
    "handicap_adjusted",
    "hold_coaching",
    "loan_set",
    "match_minutes",
    "match_points",
    "match_position",
    "matches_due",
    "player_position",
    "quote_bowls",
    "record_end",
    "return_set",
    "rink_fee_cents",
    "schedule_match",
    "shot_difference",
    "start_match",
    "team_position",
]

# -- CLI layer -------------------------------------------------------
bowls_catalogue = commands.catalogue_of(divisions=DIVISIONS, surfaces=SURFACES)
bowls_quote = commands.calculator(
    quote_bowls, "division", "minutes:int", "home_shots:int", "away_shots:int", "players:int"
)
bowls_rinks = commands.lister("bowls_rinks", order="code", filters=("surface", "status"))
bowls_rink_add = commands.creator("bowls_rinks", ("code", "name", "surface", "length_m"))
bowls_teams = commands.lister("bowls_teams", order="code", filters=("division", "status"))
bowls_team_add = commands.creator(
    "bowls_teams", ("code", "name", "division", "captain_name", "captain_email")
)
bowls_players = commands.lister(
    "bowls_players", order="name", filters=("status",), int_filters=("team_id",)
)
bowls_player_add = commands.creator(
    "bowls_players", ("name", "email", "team_id", "handicap", "joined_at")
)
bowls_schedule = commands.delegate(
    schedule_match,
    "rink_id:int",
    "home_team_id:int",
    "away_team_id:int",
    "starts_at:datestr",
    "ends_at:datestr",
    "ends_planned:int",
)
bowls_match_start = commands.delegate(start_match, "match_id:int")
bowls_end_record = commands.delegate(
    record_end, "match_id:int", "home_shots:int", "away_shots:int", "recorded_at:datestr"
)
bowls_match_finish = commands.delegate(finish_match, "match_id:int")
bowls_match_abandon = commands.delegate(abandon_match, "match_id:int")
bowls_matches = commands.lister(
    "bowls_matches", order="starts_at", filters=("status",), int_filters=("rink_id",)
)
bowls_ends = commands.lister("bowls_ends", order="end_number", int_filters=("match_id",))
bowls_sets = commands.lister("bowls_sets", order="code", filters=("bias", "status"))
bowls_set_add = commands.creator(
    "bowls_sets", ("code", "owner_name", "weight_grams", "bias", "size")
)
bowls_set_loan = commands.delegate(loan_set, "set_id:int")
bowls_set_return = commands.delegate(return_set, "set_id:int")
bowls_coaching_book = commands.delegate(
    book_coaching,
    "player_id:int",
    "coach_name",
    "starts_at:datestr",
    "ends_at:datestr",
    "players:int",
)
bowls_coaching_hold = commands.delegate(hold_coaching, "coaching_id:int")
bowls_coaching = commands.lister("bowls_coaching", order="starts_at", filters=("status",))
bowls_matches_due = commands.delegate(matches_due, "at:date", "within_days:int=90")
bowls_match_position = commands.delegate(match_position, "match_id:int")
bowls_team_position = commands.delegate(team_position, "team_id:int")
bowls_player_position = commands.delegate(player_position, "player_id:int")
bowls_summary_cmd = commands.delegate(bowls_summary, "window")

COMMANDS = commands.registry(
    "bowls",
    ("catalogue", "Divisions and surfaces.", bowls_catalogue),
    ("quote", "Rink fee, coaching share, and points.", bowls_quote),
    ("rinks", "Rink register (manager).", bowls_rinks),
    ("rink-add", "Add a rink (manager).", bowls_rink_add),
    ("teams", "Team register (manager).", bowls_teams),
    ("team-add", "Add a team (manager).", bowls_team_add),
    ("players", "Player register (manager).", bowls_players),
    ("player-add", "Add a player (manager).", bowls_player_add),
    ("schedule", "Schedule a match.", bowls_schedule),
    ("match-start", "Start a scheduled match.", bowls_match_start),
    ("end-record", "Record the next end.", bowls_end_record),
    ("match-finish", "Finish a completed match.", bowls_match_finish),
    ("match-abandon", "Abandon an in-play match.", bowls_match_abandon),
    ("matches", "Match register (manager).", bowls_matches),
    ("ends", "End register (manager).", bowls_ends),
    ("sets", "Bowl set register (manager).", bowls_sets),
    ("set-add", "Add a set of bowls (manager).", bowls_set_add),
    ("set-loan", "Loan a set of bowls.", bowls_set_loan),
    ("set-return", "Return a set of bowls.", bowls_set_return),
    ("coaching-book", "Book a coaching session.", bowls_coaching_book),
    ("coaching-hold", "Mark coaching held.", bowls_coaching_hold),
    ("coaching", "Coaching register (manager).", bowls_coaching),
    ("matches-due", "Matches starting soon (manager).", bowls_matches_due),
    ("match-position", "One match's score (manager).", bowls_match_position),
    ("team-position", "One team's points (manager).", bowls_team_position),
    ("player-position", "One player's coaching (manager).", bowls_player_position),
    ("summary", "Bowls summary over a window (manager).", bowls_summary_cmd),
)
