"""Orienteering club: areas, courses, controls, and results.

Rules unique to this slice:
- Controls punch in course order except in score events, where
  any order banks the control points and overtime docks ten
  points per started minute. Missed controls in a classic
  event are a did-not-finish, however fast the run was.
- Starts on one course sit at least sixty seconds apart and
  dibbers issue once per event, so nobody follows a rival or
  punches on another competitor's timing chip.
- Estimated winning time folds climb into effective distance
  at class pace; leg splits state time lost to the fastest
  split on every leg, not just a finishing total.
- Member names and emails are sensitive: registers, results,
  splits, positions, and the summary need a manager. Entering,
  starting, punching, finishing, and kit checks are operator
  work; catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.orienteering_club_domain import (
    CLASS_CODES,
    FORMATS,
    SPECS,
    TERRAINS,
    climb_ratio_bp,
    effective_metres,
    estimated_seconds,
    event_fee_cents,
    overtime_penalty,
    split_seconds,
)
from rinkline.orienteering_club_services import (
    cancel_event,
    complete_event,
    course_position,
    enter_event,
    entry_splits,
    event_results,
    events_due,
    finish_entry,
    inspect_kit,
    member_position,
    orienteering_summary,
    quote_orienteering,
    record_punch,
    schedule_event,
    start_entry,
    start_event,
    withdraw_entry,
)

__all__ = [
    "CLASS_CODES",
    "FORMATS",
    "SPECS",
    "TERRAINS",
    "cancel_event",
    "climb_ratio_bp",
    "complete_event",
    "course_position",
    "effective_metres",
    "enter_event",
    "entry_splits",
    "estimated_seconds",
    "event_fee_cents",
    "event_results",
    "events_due",
    "finish_entry",
    "inspect_kit",
    "member_position",
    "orienteering_summary",
    "overtime_penalty",
    "quote_orienteering",
    "record_punch",
    "schedule_event",
    "split_seconds",
    "start_entry",
    "start_event",
    "withdraw_entry",
]

# -- CLI layer -------------------------------------------------------
orienteering_catalogue = commands.catalogue_of(
    terrains=TERRAINS, class_codes=CLASS_CODES, formats=FORMATS
)
orienteering_quote = commands.calculator(
    quote_orienteering,
    "length_m:int",
    "climb_m:int",
    "class_code",
    "format_name",
    "controls_planned:int",
)
orienteering_areas = commands.lister(
    "orienteering_areas", order="code", filters=("terrain", "status")
)
orienteering_area_add = commands.creator(
    "orienteering_areas", ("code", "name", "terrain", "map_scale")
)
orienteering_members = commands.lister(
    "orienteering_members", order="name", filters=("class_code", "status")
)
orienteering_member_add = commands.creator(
    "orienteering_members", ("name", "class_code", "email", "joined_at")
)
orienteering_courses = commands.lister(
    "orienteering_courses", order="name", filters=("class_code", "status")
)
orienteering_course_add = commands.creator(
    "orienteering_courses",
    ("area_id", "name", "class_code", "length_m", "climb_m", "controls_count"),
)
orienteering_controls = commands.lister(
    "orienteering_controls",
    order="control_number",
    filters=("status",),
    int_filters=("course_id",),
)
orienteering_control_add = commands.creator(
    "orienteering_controls", ("course_id", "control_number", "code", "feature", "points")
)
orienteering_events = commands.lister(
    "orienteering_events", order="starts_at", filters=("format", "status")
)
orienteering_event_schedule = commands.delegate(
    schedule_event,
    "area_id:int",
    "title",
    "format_name",
    "starts_at:datestr",
    "ends_at:datestr",
    "controls_planned:int",
    "time_limit_minutes:int",
)
orienteering_enter = commands.delegate(
    enter_event,
    "event_id:int",
    "member_id:int",
    "course_id:int",
    "start_at:datestr",
    "dibber_number:int",
)
orienteering_entry_withdraw = commands.delegate(withdraw_entry, "entry_id:int")
orienteering_event_start = commands.delegate(start_event, "event_id:int")
orienteering_event_complete = commands.delegate(complete_event, "event_id:int")
orienteering_event_cancel = commands.delegate(cancel_event, "event_id:int")
orienteering_entry_start = commands.delegate(start_entry, "entry_id:int")
orienteering_punch = commands.delegate(
    record_punch, "entry_id:int", "control_id:int", "punched_at:datestr"
)
orienteering_finish = commands.delegate(finish_entry, "entry_id:int", "finish_at:datestr")
orienteering_kits = commands.lister("orienteering_kits", order="code", filters=("status",))
orienteering_kit_add = commands.creator("orienteering_kits", ("code", "kind"))
orienteering_kit_inspect = commands.delegate(
    inspect_kit,
    "kit_id:int",
    "checked_at:datestr",
    "checker_name",
    "battery_bp:int",
    "signal_ok:flag",
)
orienteering_events_due = commands.delegate(events_due, "at:date", "within_days:int=90")
orienteering_results = commands.delegate(event_results, "event_id:int")
orienteering_splits = commands.delegate(entry_splits, "entry_id:int")
orienteering_member_position = commands.delegate(member_position, "member_id:int")
orienteering_course_position = commands.delegate(course_position, "course_id:int")
orienteering_summary_cmd = commands.delegate(orienteering_summary, "window")

COMMANDS = commands.registry(
    "orienteering",
    ("catalogue", "Terrains, classes, and formats.", orienteering_catalogue),
    ("quote", "Estimated winning time and entry fee.", orienteering_quote),
    ("areas", "Area register (manager).", orienteering_areas),
    ("area-add", "Add an area (manager).", orienteering_area_add),
    ("members", "Member register (manager).", orienteering_members),
    ("member-add", "Register a member (manager).", orienteering_member_add),
    ("courses", "Course register (manager).", orienteering_courses),
    ("course-add", "Add a course (manager).", orienteering_course_add),
    ("controls", "Control register (manager).", orienteering_controls),
    ("control-add", "Place a control (manager).", orienteering_control_add),
    ("events", "Event register (manager).", orienteering_events),
    ("event-schedule", "Schedule an event.", orienteering_event_schedule),
    ("enter", "Enter a member with a dibber.", orienteering_enter),
    ("entry-withdraw", "Withdraw an entry.", orienteering_entry_withdraw),
    ("event-start", "Start an event.", orienteering_event_start),
    ("event-complete", "Complete an event (manager).", orienteering_event_complete),
    ("event-cancel", "Cancel an event.", orienteering_event_cancel),
    ("entry-start", "Start a competitor.", orienteering_entry_start),
    ("punch", "Punch a control.", orienteering_punch),
    ("finish", "Finish a competitor.", orienteering_finish),
    ("kits", "Timing kit register (manager).", orienteering_kits),
    ("kit-add", "Add a timing kit (manager).", orienteering_kit_add),
    ("kit-inspect", "Check a timing kit.", orienteering_kit_inspect),
    ("events-due", "Events starting soon (manager).", orienteering_events_due),
    ("results", "Event results ranking (manager).", orienteering_results),
    ("splits", "Leg splits with time lost (manager).", orienteering_splits),
    ("member-position", "One member's record (manager).", orienteering_member_position),
    ("course-position", "One course's position (manager).", orienteering_course_position),
    ("summary", "Orienteering summary over a window (manager).", orienteering_summary_cmd),
)
