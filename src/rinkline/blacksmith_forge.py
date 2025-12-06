"""Blacksmith forge: hearths, steel lots, projects, quenches.

Rules unique to this slice:
- Steel draws bar by bar in the same transaction as the use
  that spends it, grade must match the project, and lots flag
  low and depleted as the rack empties toward the last bars.
- A project finishes only after a passed quench — temperature
  inside the grade's window, a medium the grade tolerates
  without cracking, and hardness at the grade's mark — so soft
  or cracked work is scrapped or reworked, never finished.
- Tool faces are dressed against each kind's flatness ceiling;
  a dished anvil is sidelined in the same transaction that
  records the dressing, before it prints into the next piece.
- Every coal burn is recorded against its lot as it draws,
  so fuel cost per project night can be audited later.
- Member names and emails are sensitive: registers, positions,
  and the summary need a manager. Booking, steel use, quench,
  dressing, and coal burning are operator work; catalogue and
  quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.blacksmith_forge_domain import (
    FORGE_SKILLS,
    HEARTH_KINDS,
    PROJECT_KINDS,
    QUENCH_MEDIA,
    SPECS,
    STEEL_GRADES,
    TOOL_KINDS,
    carbon_bp,
    face_sound,
    grind_loss_bp,
    hearth_fee_cents,
    hearth_minutes,
    quench_passed,
    steel_cost_cents,
    temper_colour,
)
from rinkline.blacksmith_forge_services import (
    advance_project,
    book_hearth,
    burn_coal,
    cancel_hearth_booking,
    check_in_hearth_booking,
    complete_hearth_booking,
    dress_tool,
    forge_summary,
    hearth_bookings_due,
    hearth_position,
    project_position,
    quote_forge,
    record_quench,
    restock_steel,
    use_steel,
)

__all__ = [
    "FORGE_SKILLS",
    "HEARTH_KINDS",
    "PROJECT_KINDS",
    "QUENCH_MEDIA",
    "SPECS",
    "STEEL_GRADES",
    "TOOL_KINDS",
    "advance_project",
    "book_hearth",
    "burn_coal",
    "cancel_hearth_booking",
    "carbon_bp",
    "check_in_hearth_booking",
    "complete_hearth_booking",
    "dress_tool",
    "face_sound",
    "forge_summary",
    "grind_loss_bp",
    "hearth_bookings_due",
    "hearth_fee_cents",
    "hearth_minutes",
    "hearth_position",
    "project_position",
    "quench_passed",
    "quote_forge",
    "record_quench",
    "restock_steel",
    "steel_cost_cents",
    "temper_colour",
    "use_steel",
]

# -- CLI layer -------------------------------------------------------
forge_catalogue = commands.catalogue_of(
    hearth_kinds=HEARTH_KINDS,
    skills=FORGE_SKILLS,
    steel_grades=STEEL_GRADES,
    project_kinds=PROJECT_KINDS,
    tool_kinds=TOOL_KINDS,
    quench_media=QUENCH_MEDIA,
)
forge_quote = commands.calculator(
    quote_forge,
    "grade",
    "bars:int",
    "price_cents_per_bar:int",
    "forged_grams:int",
    "finished_grams:int",
    "temper_temp_c:int",
    "skill",
    "hearth_kind",
    "minutes:int",
)
forge_hearths = commands.lister("forge_hearths", order="code", filters=("kind", "status"))
forge_hearth_add = commands.creator("forge_hearths", ("code", "name", "kind", "firepot_mm"))
forge_members = commands.lister("forge_members", order="name", filters=("skill", "status"))
forge_member_add = commands.creator("forge_members", ("name", "skill", "email", "joined_at"))
forge_steel = commands.lister("forge_steel_lots", order="code", filters=("grade", "status"))
forge_steel_add = commands.creator(
    "forge_steel_lots",
    (
        "code",
        "grade",
        "bar_weight_grams",
        "bars_total",
        "bars_left",
        "price_cents_per_bar",
    ),
)
forge_steel_restock = commands.delegate(restock_steel, "steel_lot_id:int", "bars:int")
forge_projects = commands.lister(
    "forge_projects", order="title", filters=("kind", "grade", "status")
)
forge_project_add = commands.creator(
    "forge_projects", ("member_id", "title", "kind", "grade", "target_grams")
)
forge_project_advance = commands.delegate(advance_project, "project_id:int", "target")
forge_book = commands.delegate(
    book_hearth, "hearth_id:int", "member_id:int", "starts_at:datestr", "ends_at:datestr"
)
forge_booking_checkin = commands.delegate(check_in_hearth_booking, "booking_id:int")
forge_booking_complete = commands.delegate(complete_hearth_booking, "booking_id:int")
forge_booking_cancel = commands.delegate(cancel_hearth_booking, "booking_id:int")
forge_bookings = commands.lister(
    "forge_bookings", order="starts_at", filters=("status",), int_filters=("hearth_id",)
)
forge_steel_use = commands.delegate(
    use_steel, "project_id:int", "steel_lot_id:int", "bars:int", "used_at:datestr"
)
forge_tools = commands.lister("forge_tools", order="code", filters=("kind", "status"))
forge_tool_add = commands.creator("forge_tools", ("code", "name", "kind"))
forge_dress = commands.delegate(
    dress_tool, "tool_id:int", "dressed_at:datestr", "dresser_name", "flatness_um:int"
)
forge_quench = commands.delegate(
    record_quench,
    "project_id:int",
    "quenched_at:datestr",
    "smith_name",
    "medium",
    "temp_c:int",
    "hardness_hrc_x10:int",
)
forge_coal = commands.lister("forge_coal_lots", order="code", filters=("status",))
forge_coal_add = commands.creator(
    "forge_coal_lots", ("code", "kg_total", "kg_left", "price_cents_per_kg")
)
forge_coal_burn = commands.delegate(burn_coal, "coal_lot_id:int", "kg:int", "burned_at:datestr")
forge_bookings_due = commands.delegate(hearth_bookings_due, "at:date", "within_days:int=90")
forge_project_position = commands.delegate(project_position, "project_id:int")
forge_hearth_position = commands.delegate(hearth_position, "hearth_id:int")
forge_summary_cmd = commands.delegate(forge_summary, "window")

COMMANDS = commands.registry(
    "forge",
    ("catalogue", "Hearth kinds, grades, projects, tools.", forge_catalogue),
    ("quote", "Steel cost, grind loss, temper, fee.", forge_quote),
    ("hearths", "Hearth register (manager).", forge_hearths),
    ("hearth-add", "Add a hearth (manager).", forge_hearth_add),
    ("members", "Member register (manager).", forge_members),
    ("member-add", "Register a member (manager).", forge_member_add),
    ("steel", "Steel lot register (manager).", forge_steel),
    ("steel-add", "Add a steel lot (manager).", forge_steel_add),
    ("steel-restock", "Restock a steel lot.", forge_steel_restock),
    ("projects", "Project register (manager).", forge_projects),
    ("project-add", "Add a project (manager).", forge_project_add),
    ("project-advance", "Advance a project stage.", forge_project_advance),
    ("book", "Book hearth time.", forge_book),
    ("booking-checkin", "Check in a hearth booking.", forge_booking_checkin),
    ("booking-complete", "Complete a hearth booking.", forge_booking_complete),
    ("booking-cancel", "Cancel a hearth booking.", forge_booking_cancel),
    ("bookings", "Booking register (manager).", forge_bookings),
    ("steel-use", "Draw bars for a project.", forge_steel_use),
    ("tools", "Tool register (manager).", forge_tools),
    ("tool-add", "Add a tool (manager).", forge_tool_add),
    ("dress", "Dress a tool face.", forge_dress),
    ("quench", "Record a quench.", forge_quench),
    ("coal", "Coal lot register (manager).", forge_coal),
    ("coal-add", "Add a coal lot (manager).", forge_coal_add),
    ("coal-burn", "Burn coal from a lot.", forge_coal_burn),
    ("bookings-due", "Bookings starting soon (manager).", forge_bookings_due),
    ("project-position", "One project's position (manager).", forge_project_position),
    ("hearth-position", "One hearth's bookings (manager).", forge_hearth_position),
    ("summary", "Forge summary over a window (manager).", forge_summary_cmd),
)
