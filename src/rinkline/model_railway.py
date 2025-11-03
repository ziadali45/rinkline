"""Model railway club: layouts, locomotives, exhibitions, faults.

Rules unique to this slice:
- A layout's gauge is fixed by its scale, a locomotive runs only
  on a layout of its own scale, and a DCC decoder address is
  unique among the locos that can run on one layout.
- Exhibition entry fees are computed from the hall base plus
  frontage at the scale rate, never chosen, and capacity counts
  every live entry.
- Running sessions record trains and derailments with the share
  computed exact; a grounded fault takes its loco off the roster
  until the last open fault resolves.
- Owner, operator, and reporter names and emails are sensitive:
  registers, positions, and the summary need a manager. Entering,
  sessions, and fault reports are operator work; catalogue and
  quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.model_railway_domain import (
    ENTRY_SPEC,
    EXHIBITION_SPEC,
    FAULT_KINDS,
    FAULT_SPEC,
    GAUGES_MM,
    LAYOUT_SPEC,
    LOCO_SPEC,
    POWER_KINDS,
    SCALE_RATIOS,
    SCALES,
    SESSION_SPEC,
    SEVERITIES,
    SPECS,
    basis_points,
    decoder_address_ok,
    derailment_bp,
    exhibition_fee_cents,
    fault_priority_bp,
    gradient_bp,
    gradient_climbable,
    grams_from_kg,
    power_draw_tenths_watt,
    scale_ratio,
    scale_speed_tenths_kmh,
)
from rinkline.model_railway_services import (
    confirm_entry,
    enter_exhibition,
    exhibition_position,
    exhibitions_due,
    layout_position,
    open_faults,
    quote_railway,
    railway_summary,
    record_session,
    report_fault,
    resolve_fault,
    start_repair,
    withdraw_entry,
)

__all__ = [
    "ENTRY_SPEC",
    "EXHIBITION_SPEC",
    "FAULT_KINDS",
    "FAULT_SPEC",
    "GAUGES_MM",
    "LAYOUT_SPEC",
    "LOCO_SPEC",
    "POWER_KINDS",
    "SCALES",
    "SCALE_RATIOS",
    "SESSION_SPEC",
    "SEVERITIES",
    "SPECS",
    "basis_points",
    "confirm_entry",
    "decoder_address_ok",
    "derailment_bp",
    "enter_exhibition",
    "exhibition_fee_cents",
    "exhibition_position",
    "exhibitions_due",
    "fault_priority_bp",
    "gradient_bp",
    "gradient_climbable",
    "grams_from_kg",
    "layout_position",
    "open_faults",
    "power_draw_tenths_watt",
    "quote_railway",
    "railway_summary",
    "record_session",
    "report_fault",
    "resolve_fault",
    "scale_ratio",
    "scale_speed_tenths_kmh",
    "start_repair",
    "withdraw_entry",
]

# -- CLI layer -------------------------------------------------------
rail_catalogue = commands.catalogue_of(scales=SCALES, power_kinds=POWER_KINDS)
rail_quote = commands.calculator(
    quote_railway, "scale", "model_mm_per_second:int", "rise_mm:int", "run_mm:int", "frontage_m:int"
)
rail_layouts = commands.lister("rail_layouts", order="code", filters=("scale", "status"))
rail_layout_add = commands.creator(
    "rail_layouts", ("code", "name", "scale", "gauge_mm", "frontage_m", "length_m", "owner_name")
)
rail_locos = commands.lister(
    "rail_locomotives", order="code", filters=("scale", "status"), int_filters=("layout_id",)
)
rail_loco_add = commands.creator(
    "rail_locomotives",
    ("code", "name", "layout_id", "scale", "power_kind", "decoder_address", "weight_grams"),
)
rail_exhibitions = commands.lister("rail_exhibitions", order="starts_at", filters=("status",))
rail_exhibition_add = commands.creator(
    "rail_exhibitions", ("title", "starts_at", "ends_at", "venue", "capacity", "base_fee_cents")
)
rail_enter = commands.delegate(
    enter_exhibition, "exhibition_id:int", "layout_id:int", "operator_name", "operator_email"
)
rail_entry_confirm = commands.delegate(confirm_entry, "entry_id:int")
rail_entry_withdraw = commands.delegate(withdraw_entry, "entry_id:int")
rail_entries = commands.lister(
    "rail_entries", order="id", filters=("status",), int_filters=("exhibition_id",)
)
rail_session_record = commands.delegate(
    record_session,
    "layout_id:int",
    "starts_at:datestr",
    "ends_at:datestr",
    "operator_name",
    "trains_run:int",
    "derailments:int",
)
rail_sessions = commands.lister("rail_sessions", order="starts_at", int_filters=("layout_id",))
rail_fault_report = commands.delegate(
    report_fault,
    "locomotive_id:int",
    "reported_at:datestr",
    "reporter_name",
    "kind",
    "severity",
)
rail_fault_repair = commands.delegate(start_repair, "fault_id:int")
rail_fault_resolve = commands.delegate(resolve_fault, "fault_id:int", "cost_cents:int")
rail_faults = commands.lister("rail_faults", order="reported_at", filters=("kind", "status"))
rail_faults_open = commands.delegate(open_faults, "at:date")
rail_exhibitions_due = commands.delegate(exhibitions_due, "at:date", "within_days:int=90")
rail_layout_position = commands.delegate(layout_position, "layout_id:int")
rail_exhibition_position = commands.delegate(exhibition_position, "exhibition_id:int")
rail_summary_cmd = commands.delegate(railway_summary, "window")

COMMANDS = commands.registry(
    "modelrailway",
    ("catalogue", "Scales and power kinds.", rail_catalogue),
    ("quote", "Scale speed, gradient, and frontage fee.", rail_quote),
    ("layouts", "Layout register (manager).", rail_layouts),
    ("layout-add", "Add a layout (manager).", rail_layout_add),
    ("locos", "Locomotive register (manager).", rail_locos),
    ("loco-add", "Add a locomotive (manager).", rail_loco_add),
    ("exhibitions", "Exhibition register (manager).", rail_exhibitions),
    ("exhibition-add", "Add an exhibition (manager).", rail_exhibition_add),
    ("enter", "Enter a layout in an exhibition.", rail_enter),
    ("entry-confirm", "Confirm an exhibition entry (manager).", rail_entry_confirm),
    ("entry-withdraw", "Withdraw an exhibition entry.", rail_entry_withdraw),
    ("entries", "Entry register (manager).", rail_entries),
    ("session-record", "Record a running session.", rail_session_record),
    ("sessions", "Session register (manager).", rail_sessions),
    ("fault-report", "Report a locomotive fault.", rail_fault_report),
    ("fault-repair", "Move a fault into the workshop.", rail_fault_repair),
    ("fault-resolve", "Resolve a fault at a stated cost (manager).", rail_fault_resolve),
    ("faults", "Fault register (manager).", rail_faults),
    ("faults-open", "Open faults by priority (manager).", rail_faults_open),
    ("exhibitions-due", "Exhibitions starting soon (manager).", rail_exhibitions_due),
    ("layout-position", "One layout's locos and sessions (manager).", rail_layout_position),
    ("exhibition-position", "One exhibition's entries (manager).", rail_exhibition_position),
    ("summary", "Model railway summary over a window (manager).", rail_summary_cmd),
)
