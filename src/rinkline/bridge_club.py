"""Bridge club: duplicate sessions, matchpoints, pair rankings.

Rules unique to this slice:
- A contract score is derived from level, strain, doubling,
  tricks, and vulnerability — game and partscore bonuses,
  slams, insult, overtricks, and undertrick penalties exactly
  as duplicate scoring states them, never typed by hand.
- Dealer and vulnerability follow the board number cycle, so
  board 1 is north, none vulnerable, and the pattern repeats
  every sixteen boards without a director's say-so.
- Boards are matchpointed among the pairs who played them,
  doubled so ties stay whole; east-west take the complement.
  A session completes only when every board has a result.
- Member names and emails are sensitive: registers, pair
  positions, standings, and the summary need a manager.
  Entering, checking in, recording results, and inspecting
  decks are operator work; catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.bridge_club_domain import (
    DIRECTIONS,
    GRADES,
    MOVEMENTS,
    SPECS,
    contract_score,
    dealer_for_board,
    imps_for_difference,
    matchpoints_x2,
    percentage_bp,
    score_for_ns,
    session_fee_cents,
    vulnerability_for_board,
)
from rinkline.bridge_club_services import (
    bridge_summary,
    cancel_session,
    check_in_entry,
    complete_session,
    enter_pair,
    inspect_deck,
    pair_position,
    quote_bridge,
    record_result,
    schedule_session,
    session_standings,
    sessions_due,
    start_session,
    withdraw_entry,
)

__all__ = [
    "DIRECTIONS",
    "GRADES",
    "MOVEMENTS",
    "SPECS",
    "bridge_summary",
    "cancel_session",
    "check_in_entry",
    "complete_session",
    "contract_score",
    "dealer_for_board",
    "enter_pair",
    "imps_for_difference",
    "inspect_deck",
    "matchpoints_x2",
    "pair_position",
    "percentage_bp",
    "quote_bridge",
    "record_result",
    "schedule_session",
    "score_for_ns",
    "session_fee_cents",
    "session_standings",
    "sessions_due",
    "start_session",
    "vulnerability_for_board",
    "withdraw_entry",
]

# -- CLI layer -------------------------------------------------------
bridge_catalogue = commands.catalogue_of(grades=GRADES, movements=MOVEMENTS, directions=DIRECTIONS)
bridge_quote = commands.calculator(
    quote_bridge, "level:int", "strain", "double_state", "tricks_taken:int", "vulnerable:flag"
)
bridge_tables = commands.lister("bridge_tables", order="code", filters=("status",))
bridge_table_add = commands.creator("bridge_tables", ("code", "name"))
bridge_members = commands.lister("bridge_members", order="name", filters=("grade", "status"))
bridge_member_add = commands.creator("bridge_members", ("name", "email", "grade", "joined_at"))
bridge_pairs = commands.lister("bridge_pairs", order="code", filters=("status",))
bridge_pair_add = commands.creator("bridge_pairs", ("code", "first_member_id", "second_member_id"))
bridge_sessions = commands.lister(
    "bridge_sessions", order="starts_at", filters=("movement", "status")
)
bridge_session_schedule = commands.delegate(
    schedule_session,
    "title",
    "movement",
    "starts_at:datestr",
    "ends_at:datestr",
    "tables_count:int",
    "boards_planned:int",
)
bridge_enter = commands.delegate(
    enter_pair, "session_id:int", "pair_id:int", "direction", "table_number:int"
)
bridge_entry_checkin = commands.delegate(check_in_entry, "entry_id:int")
bridge_entry_withdraw = commands.delegate(withdraw_entry, "entry_id:int")
bridge_session_start = commands.delegate(start_session, "session_id:int")
bridge_session_cancel = commands.delegate(cancel_session, "session_id:int")
bridge_session_complete = commands.delegate(complete_session, "session_id:int")
bridge_result = commands.delegate(
    record_result,
    "deal_id:int",
    "ns_pair_id:int",
    "ew_pair_id:int",
    "contract_level:int",
    "strain",
    "double_state",
    "declarer_side",
    "tricks_taken:int",
)
bridge_deals = commands.lister(
    "bridge_deals", order="board_number", filters=("status",), int_filters=("session_id",)
)
bridge_decks = commands.lister("bridge_decks", order="code", filters=("status",))
bridge_deck_add = commands.creator("bridge_decks", ("code", "pattern"))
bridge_deck_inspect = commands.delegate(
    inspect_deck,
    "deck_id:int",
    "checked_at:datestr",
    "checker_name",
    "cards_counted:int",
    "marked_cards:int",
)
bridge_sessions_due = commands.delegate(sessions_due, "at:date", "within_days:int=90")
bridge_pair_position = commands.delegate(pair_position, "pair_id:int")
bridge_standings = commands.delegate(session_standings, "session_id:int")
bridge_summary_cmd = commands.delegate(bridge_summary, "window")

COMMANDS = commands.registry(
    "bridge",
    ("catalogue", "Grades, movements, and directions.", bridge_catalogue),
    ("quote", "Contract score and IMP swing.", bridge_quote),
    ("tables", "Table register (manager).", bridge_tables),
    ("table-add", "Add a table (manager).", bridge_table_add),
    ("members", "Member register (manager).", bridge_members),
    ("member-add", "Register a member (manager).", bridge_member_add),
    ("pairs", "Pair register (manager).", bridge_pairs),
    ("pair-add", "Form a pair (manager).", bridge_pair_add),
    ("sessions", "Session register (manager).", bridge_sessions),
    ("session-schedule", "Schedule a duplicate session.", bridge_session_schedule),
    ("enter", "Enter a pair in a session.", bridge_enter),
    ("entry-checkin", "Check an entered pair in.", bridge_entry_checkin),
    ("entry-withdraw", "Withdraw an entered pair.", bridge_entry_withdraw),
    ("session-start", "Start a session; boards are laid out.", bridge_session_start),
    ("session-cancel", "Cancel a session.", bridge_session_cancel),
    ("session-complete", "Complete a fully scored session (manager).", bridge_session_complete),
    ("result", "Record a board result; score derived.", bridge_result),
    ("deals", "Deal register (manager).", bridge_deals),
    ("decks", "Deck register (manager).", bridge_decks),
    ("deck-add", "Add a card deck (manager).", bridge_deck_add),
    ("deck-inspect", "Count and check a deck.", bridge_deck_inspect),
    ("sessions-due", "Sessions starting soon (manager).", bridge_sessions_due),
    ("pair-position", "One pair's record (manager).", bridge_pair_position),
    ("standings", "Session matchpoint ranking (manager).", bridge_standings),
    ("summary", "Bridge summary over a window (manager).", bridge_summary_cmd),
)
