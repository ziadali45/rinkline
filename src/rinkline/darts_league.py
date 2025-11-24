"""Darts league: boards, players, 501 legs, checkouts, fines.

Rules unique to this slice:
- A visit is three darts, each a segment and multiplier; the
  bull has no treble. Scoring past the remaining, leaving one,
  or reaching zero without a closing double busts the visit
  and the remaining stands.
- Checkouts are double-out: no finish exists over 170 or on
  the bogey numbers, and the route solver proves a shortest
  finish instead of reciting one. Leg starters alternate,
  visits alternate, and the match ends the visit a player
  takes their legs_to_win-th leg.
- A failed board inspection (wear, bull height, or oche
  distance) sidelines the board; a passing one returns it.
- Player names and emails are sensitive: registers, positions,
  standings, and the summary need a manager. Playing, practice,
  inspecting, and paying a fine are operator work; catalogue
  and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.darts_league_domain import (
    BOARD_KINDS,
    DIVISIONS,
    SPECS,
    average_x100,
    board_geometry_ok,
    checkout_possible,
    checkout_route,
    dart_label,
    dart_points,
    match_fee_cents,
    visit_outcome,
)
from rinkline.darts_league_services import (
    abandon_leg,
    cancel_match,
    darts_summary,
    inspect_board,
    issue_fine,
    match_position,
    matches_due,
    player_position,
    quote_darts,
    record_practice,
    record_visit,
    schedule_match,
    settle_fine,
    standings,
    start_match,
)

__all__ = [
    "BOARD_KINDS",
    "DIVISIONS",
    "SPECS",
    "abandon_leg",
    "average_x100",
    "board_geometry_ok",
    "cancel_match",
    "checkout_possible",
    "checkout_route",
    "dart_label",
    "dart_points",
    "darts_summary",
    "inspect_board",
    "issue_fine",
    "match_fee_cents",
    "match_position",
    "matches_due",
    "player_position",
    "quote_darts",
    "record_practice",
    "record_visit",
    "schedule_match",
    "settle_fine",
    "standings",
    "start_match",
    "visit_outcome",
]

# -- CLI layer -------------------------------------------------------
darts_catalogue = commands.catalogue_of(board_kinds=BOARD_KINDS, divisions=DIVISIONS)
darts_quote = commands.calculator(quote_darts, "remaining:int", "division", "legs_to_win:int")
darts_boards = commands.lister("darts_boards", order="code", filters=("kind", "status"))
darts_board_add = commands.creator("darts_boards", ("code", "name", "kind"))
darts_players = commands.lister("darts_players", order="name", filters=("division", "status"))
darts_player_add = commands.creator("darts_players", ("name", "email", "division", "joined_at"))
darts_matches = commands.lister(
    "darts_matches", order="starts_at", filters=("status",), int_filters=("board_id",)
)
darts_match_schedule = commands.delegate(
    schedule_match,
    "board_id:int",
    "home_player_id:int",
    "away_player_id:int",
    "starts_at:datestr",
    "ends_at:datestr",
    "start_score:int",
    "legs_to_win:int",
)
darts_match_start = commands.delegate(start_match, "match_id:int")
darts_match_cancel = commands.delegate(cancel_match, "match_id:int")
darts_visit = commands.delegate(
    record_visit,
    "leg_id:int",
    "player_id:int",
    "thrown_at:datestr",
    "segments:ints",
    "multipliers:ints",
    "checkout_double:flag",
)
darts_leg_abandon = commands.delegate(abandon_leg, "leg_id:int")
darts_inspect = commands.delegate(
    inspect_board,
    "board_id:int",
    "checked_at:datestr",
    "checker_name",
    "wear_bp:int",
    "bull_height_mm:int",
    "oche_mm:int",
)
darts_practice = commands.delegate(
    record_practice,
    "player_id:int",
    "practiced_at:datestr",
    "visits:int",
    "points:int",
    "checkouts_hit:int",
    "checkouts_tried:int",
)
darts_fine_issue = commands.delegate(
    issue_fine, "match_id:int", "player_id:int", "reason", "amount_cents:int", "issued_at:datestr"
)
darts_fine_settle = commands.delegate(settle_fine, "fine_id:int", "target")
darts_fines = commands.lister(
    "darts_fines", order="issued_at", filters=("status",), int_filters=("player_id",)
)
darts_matches_due = commands.delegate(matches_due, "at:date", "within_days:int=90")
darts_player_position = commands.delegate(player_position, "player_id:int")
darts_match_position = commands.delegate(match_position, "match_id:int")
darts_standings = commands.delegate(standings, "division")
darts_summary_cmd = commands.delegate(darts_summary, "window")

COMMANDS = commands.registry(
    "darts",
    ("catalogue", "Board kinds and divisions.", darts_catalogue),
    ("quote", "Checkout route and match fee.", darts_quote),
    ("boards", "Board register (manager).", darts_boards),
    ("board-add", "Add a board (manager).", darts_board_add),
    ("players", "Player register (manager).", darts_players),
    ("player-add", "Register a player (manager).", darts_player_add),
    ("matches", "Match register (manager).", darts_matches),
    ("match-schedule", "Schedule a match on a board.", darts_match_schedule),
    ("match-start", "Start a match; leg one opens.", darts_match_start),
    ("match-cancel", "Cancel a match.", darts_match_cancel),
    ("visit", "Record a three-dart visit.", darts_visit),
    ("leg-abandon", "Abandon a leg in progress.", darts_leg_abandon),
    ("inspect", "Inspect a board's wear and geometry.", darts_inspect),
    ("practice", "Log a practice session.", darts_practice),
    ("fine-issue", "Fine a player over a match (manager).", darts_fine_issue),
    ("fine-settle", "Pay or waive a fine.", darts_fine_settle),
    ("fines", "Fine register (manager).", darts_fines),
    ("matches-due", "Matches starting soon (manager).", darts_matches_due),
    ("player-position", "One player's record (manager).", darts_player_position),
    ("match-position", "One match's leg score (manager).", darts_match_position),
    ("standings", "Division league table (manager).", darts_standings),
    ("summary", "Darts summary over a window (manager).", darts_summary_cmd),
)
