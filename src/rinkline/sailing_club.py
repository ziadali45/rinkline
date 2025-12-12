"""Sailing club: boats, bookings, races, sails, and moorings.

Rules unique to this slice:
- A booking needs the class's minimum crew and a ready boat;
  check-out is refused when the boat's latest rig inspection
  failed, and a failed inspection sends the boat to repair in
  the same transaction that records the measurement.
- Race entries must match the race's class, corrected time
  derives from the class handicap, and a race is sailed only
  once every entry is settled with at least one finisher, so
  results and series points never rest on a partial fleet.
- Sail patch costs derive from cloth kind and patch area, and
  a repaired sail returns to use in the same transaction.
- A boat holds at most one active mooring, and assigning or
  releasing flips the mooring's occupancy with the record.
- Member names and emails are sensitive: registers, positions,
  results, and the summary need a manager. Booking, outings,
  finishing, inspection, and repair are operator work;
  catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.sailing_club_domain import (
    BOAT_CLASSES,
    LEVELS,
    SAIL_KINDS,
    SPECS,
    boat_fee_cents,
    boat_minutes,
    corrected_seconds,
    crew_ok,
    patch_cost_cents,
    place_points,
    rig_ok,
    speed_knots_x100,
)
from rinkline.sailing_club_services import (
    assign_mooring,
    boat_bookings_due,
    boat_position,
    book_boat,
    cancel_boat_booking,
    check_out_booking,
    finish_entry,
    inspect_boat,
    member_position,
    quote_sailing,
    race_results,
    record_outing,
    release_mooring,
    repair_sail,
    retire_entry,
    return_booking,
    sail_race,
    sailing_summary,
)

__all__ = [
    "BOAT_CLASSES",
    "LEVELS",
    "SAIL_KINDS",
    "SPECS",
    "assign_mooring",
    "boat_bookings_due",
    "boat_fee_cents",
    "boat_minutes",
    "boat_position",
    "book_boat",
    "cancel_boat_booking",
    "check_out_booking",
    "corrected_seconds",
    "crew_ok",
    "finish_entry",
    "inspect_boat",
    "member_position",
    "patch_cost_cents",
    "place_points",
    "quote_sailing",
    "race_results",
    "record_outing",
    "release_mooring",
    "repair_sail",
    "retire_entry",
    "return_booking",
    "rig_ok",
    "sail_race",
    "sailing_summary",
    "speed_knots_x100",
]

# -- CLI layer -------------------------------------------------------
sailing_catalogue = commands.catalogue_of(
    boat_classes=BOAT_CLASSES,
    levels=LEVELS,
    sail_kinds=SAIL_KINDS,
)
sailing_quote = commands.calculator(
    quote_sailing,
    "boat_class",
    "level",
    "minutes:int",
    "course_nm_x10:int",
    "elapsed_seconds:int",
    "sail_kind",
    "patch_dm2:int",
)
sailing_boats = commands.lister("sailing_boats", order="code", filters=("boat_class", "status"))
sailing_boat_add = commands.creator(
    "sailing_boats", ("code", "name", "boat_class", "sail_area_m2_x10")
)
sailing_members = commands.lister("sailing_members", order="name", filters=("level", "status"))
sailing_member_add = commands.creator("sailing_members", ("name", "level", "email", "joined_at"))
sailing_book = commands.delegate(
    book_boat,
    "boat_id:int",
    "member_id:int",
    "starts_at:datestr",
    "ends_at:datestr",
    "crew:int",
)
sailing_booking_checkout = commands.delegate(check_out_booking, "booking_id:int")
sailing_booking_return = commands.delegate(return_booking, "booking_id:int")
sailing_booking_cancel = commands.delegate(cancel_boat_booking, "booking_id:int")
sailing_bookings = commands.lister(
    "sailing_bookings", order="starts_at", filters=("status",), int_filters=("boat_id",)
)
sailing_outing = commands.delegate(
    record_outing,
    "boat_id:int",
    "member_id:int",
    "departed_at:datestr",
    "returned_at:datestr",
    "distance_nm_x10:int",
)
sailing_races = commands.lister(
    "sailing_races", order="starts_at", filters=("boat_class", "status")
)
sailing_race_add = commands.creator(
    "sailing_races", ("title", "boat_class", "starts_at", "ends_at", "course_nm_x10")
)
sailing_race_sail = commands.delegate(sail_race, "race_id:int")
sailing_entries = commands.lister(
    "sailing_entries", order="id", filters=("status",), int_filters=("race_id",)
)
sailing_entry_add = commands.creator("sailing_entries", ("race_id", "boat_id", "helm_id"))
sailing_entry_finish = commands.delegate(finish_entry, "entry_id:int", "elapsed_seconds:int")
sailing_entry_retire = commands.delegate(retire_entry, "entry_id:int")
sailing_results = commands.delegate(race_results, "race_id:int")
sailing_inspect = commands.delegate(
    inspect_boat, "boat_id:int", "checked_at:datestr", "checker_name", "rig_tension_bp:int"
)
sailing_sails = commands.lister("sailing_sails", order="code", filters=("kind", "status"))
sailing_sail_add = commands.creator("sailing_sails", ("code", "boat_id", "kind", "area_m2_x10"))
sailing_repair = commands.delegate(
    repair_sail, "sail_id:int", "repaired_at:datestr", "repairer_name", "patch_dm2:int"
)
sailing_moorings = commands.lister("sailing_moorings", order="code", filters=("status",))
sailing_mooring_add = commands.creator("sailing_moorings", ("code", "name", "depth_m_x10"))
sailing_mooring_assign = commands.delegate(
    assign_mooring, "mooring_id:int", "boat_id:int", "assigned_at:datestr"
)
sailing_mooring_release = commands.delegate(release_mooring, "assignment_id:int")
sailing_bookings_due = commands.delegate(boat_bookings_due, "at:date", "within_days:int=90")
sailing_boat_position = commands.delegate(boat_position, "boat_id:int")
sailing_member_position = commands.delegate(member_position, "member_id:int")
sailing_summary_cmd = commands.delegate(sailing_summary, "window")

COMMANDS = commands.registry(
    "sailing",
    ("catalogue", "Boat classes, levels, sail kinds.", sailing_catalogue),
    ("quote", "Hire fee, corrected time, speed, patch.", sailing_quote),
    ("boats", "Boat register (manager).", sailing_boats),
    ("boat-add", "Add a boat (manager).", sailing_boat_add),
    ("members", "Member register (manager).", sailing_members),
    ("member-add", "Register a member (manager).", sailing_member_add),
    ("book", "Book a boat.", sailing_book),
    ("booking-checkout", "Check out a boat booking.", sailing_booking_checkout),
    ("booking-return", "Return a checked-out boat.", sailing_booking_return),
    ("booking-cancel", "Cancel a boat booking.", sailing_booking_cancel),
    ("bookings", "Booking register (manager).", sailing_bookings),
    ("outing", "Log an outing.", sailing_outing),
    ("races", "Race register (manager).", sailing_races),
    ("race-add", "Schedule a race (manager).", sailing_race_add),
    ("race-sail", "Mark a race sailed.", sailing_race_sail),
    ("entries", "Entry register (manager).", sailing_entries),
    ("entry-add", "Enter a boat in a race (manager).", sailing_entry_add),
    ("entry-finish", "Finish a race entry.", sailing_entry_finish),
    ("entry-retire", "Retire a race entry.", sailing_entry_retire),
    ("results", "Race results in corrected order (manager).", sailing_results),
    ("inspect", "Measure rig tension.", sailing_inspect),
    ("sails", "Sail register (manager).", sailing_sails),
    ("sail-add", "Add a sail (manager).", sailing_sail_add),
    ("repair", "Patch a sail.", sailing_repair),
    ("moorings", "Mooring register (manager).", sailing_moorings),
    ("mooring-add", "Add a mooring (manager).", sailing_mooring_add),
    ("mooring-assign", "Assign a mooring to a boat.", sailing_mooring_assign),
    ("mooring-release", "Release a mooring assignment.", sailing_mooring_release),
    ("bookings-due", "Bookings starting soon (manager).", sailing_bookings_due),
    ("boat-position", "One boat's position (manager).", sailing_boat_position),
    ("member-position", "One member's position (manager).", sailing_member_position),
    ("summary", "Sailing summary over a window (manager).", sailing_summary_cmd),
)
