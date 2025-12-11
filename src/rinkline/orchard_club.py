"""Orchard club: plots, trees, pruning, harvests, and pressing.

Rules unique to this slice:
- Pruning is judged against each variety's season — stone
  fruit in summer growth, pome fruit in winter dormancy — and
  the verdict is derived from the stated date, never typed.
- A harvest is refused while the tree's latest spraying is
  inside its withholding period, and only bearing trees pick;
  grade derives from measured sugar, dessert through windfall.
- Juice yield derives from variety and fruit weight, a press
  load may not exceed the press's capacity, and a young tree
  bears only after three seasons and a formative pruning.
- Canker past the ceiling rests a bearing tree in the same
  transaction that records the inspection, until a clean
  inspection returns it to bearing.
- Member names and emails are sensitive: registers, positions,
  and the summary need a manager. Booking, pruning, grafting,
  harvesting, pressing, and spraying are operator work;
  catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.orchard_club_domain import (
    ROOTSTOCKS,
    SOILS,
    SPECS,
    SPRAY_KINDS,
    TIERS,
    VARIETIES,
    canker_ok,
    dose_ok,
    expected_crop_grams,
    juice_ml,
    press_fee_cents,
    press_minutes,
    pruning_in_season,
    spray_safe_at,
    sugar_grade,
)
from rinkline.orchard_club_services import (
    advance_tree,
    book_press,
    cancel_press_booking,
    check_in_press_booking,
    complete_press_booking,
    graft_outcome,
    inspect_tree,
    orchard_summary,
    plot_position,
    press_bookings_due,
    press_fruit,
    quote_orchard,
    record_harvest,
    record_pruning,
    spray_tree,
    tree_position,
)

__all__ = [
    "ROOTSTOCKS",
    "SOILS",
    "SPECS",
    "SPRAY_KINDS",
    "TIERS",
    "VARIETIES",
    "advance_tree",
    "book_press",
    "cancel_press_booking",
    "canker_ok",
    "check_in_press_booking",
    "complete_press_booking",
    "dose_ok",
    "expected_crop_grams",
    "graft_outcome",
    "inspect_tree",
    "juice_ml",
    "orchard_summary",
    "plot_position",
    "press_bookings_due",
    "press_fee_cents",
    "press_fruit",
    "press_minutes",
    "pruning_in_season",
    "quote_orchard",
    "record_harvest",
    "record_pruning",
    "spray_safe_at",
    "spray_tree",
    "sugar_grade",
    "tree_position",
]

# -- CLI layer -------------------------------------------------------
orchard_catalogue = commands.catalogue_of(
    soils=SOILS,
    tiers=TIERS,
    varieties=VARIETIES,
    rootstocks=ROOTSTOCKS,
    spray_kinds=SPRAY_KINDS,
)
orchard_quote = commands.calculator(
    quote_orchard,
    "variety",
    "fruit_grams:int",
    "brix_bp:int",
    "rootstock",
    "age_years:int",
    "tier",
    "capacity_kg:int",
    "minutes:int",
)
orchard_plots = commands.lister("orchard_plots", order="code", filters=("soil", "status"))
orchard_plot_add = commands.creator("orchard_plots", ("code", "name", "soil", "area_m2"))
orchard_members = commands.lister("orchard_members", order="name", filters=("tier", "status"))
orchard_member_add = commands.creator("orchard_members", ("name", "tier", "email", "joined_at"))
orchard_trees = commands.lister(
    "orchard_trees", order="label", filters=("variety", "rootstock", "status")
)
orchard_tree_add = commands.creator(
    "orchard_trees", ("plot_id", "label", "variety", "rootstock", "planted_at")
)
orchard_tree_advance = commands.delegate(advance_tree, "tree_id:int", "target")
orchard_prune = commands.delegate(
    record_pruning,
    "tree_id:int",
    "pruned_at:datestr",
    "pruner_name",
    "cuts:int",
    "wood_grams:int",
)
orchard_grafts = commands.lister(
    "orchard_grafts", order="grafted_at", filters=("scion_variety", "status")
)
orchard_graft_add = commands.creator(
    "orchard_grafts", ("tree_id", "scion_variety", "grafted_at", "grafter_name")
)
orchard_graft_outcome = commands.delegate(graft_outcome, "graft_id:int", "took:flag")
orchard_harvest = commands.delegate(
    record_harvest,
    "tree_id:int",
    "harvested_at:datestr",
    "picker_name",
    "fruit_grams:int",
    "brix_bp:int",
)
orchard_presses = commands.lister("orchard_presses", order="code", filters=("status",))
orchard_press_add = commands.creator("orchard_presses", ("code", "name", "capacity_kg"))
orchard_book = commands.delegate(
    book_press, "press_id:int", "member_id:int", "starts_at:datestr", "ends_at:datestr"
)
orchard_booking_checkin = commands.delegate(check_in_press_booking, "booking_id:int")
orchard_booking_complete = commands.delegate(complete_press_booking, "booking_id:int")
orchard_booking_cancel = commands.delegate(cancel_press_booking, "booking_id:int")
orchard_bookings = commands.lister(
    "orchard_press_bookings", order="starts_at", filters=("status",), int_filters=("press_id",)
)
orchard_pressing = commands.delegate(
    press_fruit,
    "press_id:int",
    "member_id:int",
    "variety",
    "fruit_grams:int",
    "pressed_at:datestr",
)
orchard_spray = commands.delegate(
    spray_tree,
    "tree_id:int",
    "substance",
    "dose_ml:int",
    "sprayed_at:datestr",
    "sprayer_name",
)
orchard_inspect = commands.delegate(
    inspect_tree, "tree_id:int", "checked_at:datestr", "checker_name", "canker_bp:int"
)
orchard_bookings_due = commands.delegate(press_bookings_due, "at:date", "within_days:int=90")
orchard_tree_position = commands.delegate(tree_position, "tree_id:int", "at:date")
orchard_plot_position = commands.delegate(plot_position, "plot_id:int")
orchard_summary_cmd = commands.delegate(orchard_summary, "window")

COMMANDS = commands.registry(
    "orchard",
    ("catalogue", "Soils, tiers, varieties, rootstocks.", orchard_catalogue),
    ("quote", "Juice, grade, expected crop, press fee.", orchard_quote),
    ("plots", "Plot register (manager).", orchard_plots),
    ("plot-add", "Add a plot (manager).", orchard_plot_add),
    ("members", "Member register (manager).", orchard_members),
    ("member-add", "Register a member (manager).", orchard_member_add),
    ("trees", "Tree register (manager).", orchard_trees),
    ("tree-add", "Plant a tree (manager).", orchard_tree_add),
    ("tree-advance", "Advance a tree stage.", orchard_tree_advance),
    ("prune", "Record a pruning.", orchard_prune),
    ("grafts", "Graft register (manager).", orchard_grafts),
    ("graft-add", "Record a graft (manager).", orchard_graft_add),
    ("graft-outcome", "Settle a graft outcome.", orchard_graft_outcome),
    ("harvest", "Record a harvest.", orchard_harvest),
    ("presses", "Press register (manager).", orchard_presses),
    ("press-add", "Add a press (manager).", orchard_press_add),
    ("book", "Book the cider press.", orchard_book),
    ("booking-checkin", "Check in a press booking.", orchard_booking_checkin),
    ("booking-complete", "Complete a press booking.", orchard_booking_complete),
    ("booking-cancel", "Cancel a press booking.", orchard_booking_cancel),
    ("bookings", "Booking register (manager).", orchard_bookings),
    ("pressing", "Press a load of fruit.", orchard_pressing),
    ("spray", "Spray a tree.", orchard_spray),
    ("inspect", "Inspect a tree for canker.", orchard_inspect),
    ("bookings-due", "Bookings starting soon (manager).", orchard_bookings_due),
    ("tree-position", "One tree's position (manager).", orchard_tree_position),
    ("plot-position", "One plot's trees (manager).", orchard_plot_position),
    ("summary", "Orchard summary over a window (manager).", orchard_summary_cmd),
)
