"""Polling station hire: the lobby as a place to vote.

Rules unique to this slice:
- The returning officer books the lobby for one election day
  with an explicit poll window. The window must sit inside one
  calendar day at the rink and run at least the statutory span
  the booking declares, because a poll that opens late is a
  story nobody wants told about this building.
- Booths are counted, not assumed: the booking declares booths
  required and booths delivered, and the station may not open
  until delivered meets required. Step-free access, a lowered
  booth, and large-print notices are checklist rows with named
  checkers, and opening needs every required check passed.
- Ballot boxes arrive sealed. Each box carries a seal number,
  checked in by name, and custody moves are recorded hand to
  hand: a box cannot be handed over by someone who does not
  currently hold it, and the seal number is re-stated at every
  move so a swapped seal is caught at the table, not the count.
- Turnout is tallied by the hour in whole voters, never names:
  an hourly tally may not pass the registered electorate for
  the station, and the running total is the sum of tallies, so
  the figure phoned to the count is arithmetic, not memory.
- The hire fee is flat per station day with a late-close charge
  per started hour the hall is handed back after the agreed
  clear-by stamp. Payment settles the fee plus any late charge
  exactly; the council does not leave credit behind.
- Closing needs the poll window over, every box handed to the
  count, and the final tally recorded. Only then may the
  station be marked cleared and the fee position closed.
- Custody names are sensitive: box movements, checklists, and
  the summary need a manager; the station list and turnout
  position stay viewer-safe because turnout is public by law.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.polling_station_services import (
    BOX_SPEC,
    BOX_STATUSES,
    CHECK_RESULTS,
    CHECK_SPEC,
    CUSTODY_SPEC,
    LATE_CLEAR_CENTS_PER_HOUR,
    MAX_BOOTHS,
    MAX_ELECTORATE,
    MAX_POLL_HOURS,
    MIN_POLL_HOURS,
    REQUIRED_CHECKS,
    SPECS,
    STATION_SPEC,
    STATION_STATUSES,
    TALLY_SPEC,
    booth_shortfall,
    clear_station,
    close_station,
    deliver_booths,
    late_clear_cents,
    move_box,
    open_station,
    polling_summary,
    record_tally,
    send_to_count,
    station_position,
    turnout_basis_points,
)

__all__ = (
    "BOX_SPEC",
    "BOX_STATUSES",
    "CHECK_RESULTS",
    "CHECK_SPEC",
    "COMMANDS",
    "CUSTODY_SPEC",
    "LATE_CLEAR_CENTS_PER_HOUR",
    "MAX_BOOTHS",
    "MAX_ELECTORATE",
    "MAX_POLL_HOURS",
    "MIN_POLL_HOURS",
    "REQUIRED_CHECKS",
    "SPECS",
    "STATION_SPEC",
    "STATION_STATUSES",
    "TALLY_SPEC",
    "booth_shortfall",
    "box_add",
    "catalogue",
    "check",
    "clear",
    "clear_station",
    "close",
    "close_station",
    "create",
    "deliver",
    "deliver_booths",
    "late_clear_cents",
    "list_boxes",
    "list_checks",
    "list_stations",
    "move",
    "move_box",
    "open_cmd",
    "open_station",
    "polling_summary",
    "position",
    "record_tally",
    "send_to_count",
    "station_position",
    "summary",
    "tally",
    "to_count",
    "turnout_basis_points",
)

# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    min_poll_hours=MIN_POLL_HOURS,
    max_poll_hours=MAX_POLL_HOURS,
    required_checks=REQUIRED_CHECKS,
    late_clear_cents_per_hour=LATE_CLEAR_CENTS_PER_HOUR,
)
list_stations = commands.lister("polling_stations", order="opens_at", filters=("status",))
create = commands.creator(
    "polling_stations",
    (
        "election_name",
        "returning_officer_email",
        "opens_at",
        "closes_at",
        "clear_by",
        "booths_required",
        "electorate",
        "fee_cents",
    ),
)
deliver = commands.delegate(deliver_booths, "id:int", "booths_delivered:int")
check = commands.creator(
    "polling_checks", ("station_id", "check_kind", "result", "checked_at", "checker_name")
)
list_checks = commands.lister(
    "polling_checks",
    order="checked_at",
    filters=("check_kind", "result"),
    int_filters=("station_id",),
)
open_cmd = commands.delegate(open_station, "id:int", "at")
box_add = commands.creator("ballot_boxes", ("station_id", "seal_number", "holder_name"))
list_boxes = commands.lister(
    "ballot_boxes", order="seal_number", filters=("status",), int_filters=("station_id",)
)
move = commands.delegate(move_box, "id:int", "from_name", "to_name", "seal_number", "moved_at")
to_count = commands.delegate(send_to_count, "id:int", "from_name", "seal_number", "at")
tally = commands.delegate(record_tally, "station_id:int", "hour_ending_at", "voters:int", "@actor")
position = commands.delegate(station_position, "id:int")
close = commands.delegate(close_station, "id:int", "at")
clear = commands.delegate(clear_station, "id:int", "cleared_at", "paid_cents:int")
summary = commands.delegate(polling_summary, "window")

COMMANDS = commands.registry(
    "polling",
    ("catalogue", "Polling station rules and checks.", catalogue),
    ("stations", "Polling stations booked.", list_stations),
    ("create", "Book the lobby as a polling station (manager).", create),
    ("deliver-booths", "Record booths delivered (manager).", deliver),
    ("check", "Record an access checklist result (manager).", check),
    ("checks", "Access checklist rows (manager).", list_checks),
    ("open", "Open the station to voters (manager).", open_cmd),
    ("box-add", "Check in a sealed ballot box (manager).", box_add),
    ("boxes", "Ballot boxes and holders (manager).", list_boxes),
    ("box-move", "Hand a ballot box over (manager).", move),
    ("box-to-count", "Send a ballot box to the count (manager).", to_count),
    ("tally", "Tally one hour's voters.", tally),
    ("position", "Turnout and station position.", position),
    ("close", "Close the poll (manager).", close),
    ("clear", "Clear the hall and settle the fee (manager).", clear),
    ("summary", "Polling summary (manager).", summary),
)
