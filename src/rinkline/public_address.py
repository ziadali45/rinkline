"""Public address: zones, announcements, and emergency override.

Rules unique to this slice:
- The building speaks by zones, each with a maximum level in
  decibels. An announcement louder than its zone allows is
  refused, because a concourse at concert level stops being
  information and starts being the incident.
- Emergency announcements override everything: recording one
  mutes every live scheduled announcement in the same zone in
  the same transaction, and the muted rows say why, so nobody
  later asks why the raffle draw vanished from the speakers.
- A scheduled announcement cannot overlap another live one in
  its zone; two voices at once is noise with a timetable. The
  same message in two zones at once is fine and common.
- Voice-alarm tests are measured, not asserted: a test records
  the intelligibility score in basis points at the furthest
  seat, and a zone scoring under the floor is taken out of
  service for announcements until a passing retest, because a
  zone nobody can understand is decoration.
- Sponsor messages are capped per hour per zone in exact
  seconds, so the building does not become a radio station
  that occasionally hosts hockey.
- Operator names on emergency messages are sensitive: zones,
  announcements, tests, and the summary need a manager.
  Scheduling and playing routine messages is operator work;
  the catalogue and the level quote are viewer-safe.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.public_address_services import (
    ANNOUNCEMENT_SPEC,
    ANNOUNCEMENT_STATUSES,
    FAULT_SPEC,
    INTELLIGIBILITY_FLOOR_BASIS_POINTS,
    MAX_MESSAGE_SECONDS,
    MESSAGE_KINDS,
    SPECS,
    SPONSOR_SECONDS_PER_HOUR,
    TEST_SPEC,
    ZONE_KINDS,
    ZONE_SPEC,
    ZONE_STATUSES,
    emergency_log,
    intelligibility_passes,
    kind_position,
    level_headroom_db,
    pa_summary,
    quote_level,
    record_test,
    report_fault,
    schedule_announcement,
    sponsor_seconds_left,
    zone_position,
)

__all__ = (
    "ANNOUNCEMENT_SPEC",
    "ANNOUNCEMENT_STATUSES",
    "COMMANDS",
    "FAULT_SPEC",
    "INTELLIGIBILITY_FLOOR_BASIS_POINTS",
    "MAX_MESSAGE_SECONDS",
    "MESSAGE_KINDS",
    "SPECS",
    "SPONSOR_SECONDS_PER_HOUR",
    "TEST_SPEC",
    "ZONE_KINDS",
    "ZONE_SPEC",
    "ZONE_STATUSES",
    "add_zone",
    "cancel",
    "catalogue",
    "emergencies",
    "emergency_log",
    "fault",
    "intelligibility_passes",
    "kind_position",
    "kind_position_cmd",
    "level_headroom_db",
    "list_announcements",
    "list_faults",
    "list_zones",
    "pa_summary",
    "play",
    "position",
    "quote",
    "quote_level",
    "record_test",
    "repair",
    "report_fault",
    "retire_zone",
    "schedule",
    "schedule_announcement",
    "sponsor_seconds_left",
    "summary",
    "test",
    "zone_position",
)

catalogue = commands.catalogue_of(
    zone_kinds=ZONE_KINDS,
    message_kinds=MESSAGE_KINDS,
    intelligibility_floor_basis_points=INTELLIGIBILITY_FLOOR_BASIS_POINTS,
    sponsor_seconds_per_hour=SPONSOR_SECONDS_PER_HOUR,
)
quote = commands.calculator(quote_level, "zone_max_db:int", "message_db:int")
list_zones = commands.lister("pa_zones", order="label", filters=("kind", "status"))
add_zone = commands.creator(
    "pa_zones", ("label", "kind", "max_level_db", "speaker_count", "installed_at")
)
retire_zone = commands.transitioner("pa_zones", "retired")
schedule = commands.delegate(
    schedule_announcement,
    "zone_id:int",
    "kind",
    "message_label",
    "starts_at:datestr",
    "ends_at:datestr",
    "level_db:int",
    "@actor",
)
list_announcements = commands.lister(
    "pa_announcements", order="starts_at", filters=("kind", "status"), int_filters=("zone_id",)
)
play = commands.transitioner("pa_announcements", "played")
cancel = commands.transitioner("pa_announcements", "cancelled")
test = commands.delegate(
    record_test, "zone_id:int", "tested_at:datestr", "score_basis_points:int", "@actor"
)
fault = commands.delegate(
    report_fault, "zone_id:int", "reported_at:datestr", "description", "speakers_affected:int"
)
list_faults = commands.lister(
    "pa_faults", order="reported_at", filters=("status",), int_filters=("zone_id",)
)
repair = commands.transitioner("pa_faults", "repaired")
emergencies = commands.delegate(emergency_log, "window")
position = commands.delegate(zone_position, "zone_id:int", "window")
kind_position_cmd = commands.delegate(kind_position, "kind", "window")
summary = commands.delegate(pa_summary, "window")

COMMANDS = commands.registry(
    "pasystem",
    ("catalogue", "Zone and message kinds, floors, caps.", catalogue),
    ("quote", "Level headroom by zone cap and message.", quote),
    ("zones", "PA zone register (manager).", list_zones),
    ("zone-add", "Register a PA zone (manager).", add_zone),
    ("zone-retire", "Retire a PA zone (manager).", retire_zone),
    ("schedule", "Schedule an announcement.", schedule),
    ("announcements", "Announcement register (manager).", list_announcements),
    ("play", "Mark an announcement played.", play),
    ("cancel", "Cancel an announcement.", cancel),
    ("test", "Record an intelligibility test (manager).", test),
    ("fault", "Report dead speakers.", fault),
    ("faults", "Fault register (manager).", list_faults),
    ("repair", "Mark a fault repaired.", repair),
    ("emergencies", "Emergency messages in a window (manager).", emergencies),
    ("position", "One zone's messages and tests (manager).", position),
    ("kind-position", "Zones of one kind in a window (manager).", kind_position_cmd),
    ("summary", "PA summary over a window (manager).", summary),
)
