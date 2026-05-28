"""Athletics club: events, wind legality, false starts, points.

Rules unique to this slice:
- Track marks are centiseconds and lower wins; field marks are
  millimetres and higher wins, and points come from each event's
  stated reference mark in exact integer arithmetic.
- A following wind over 2.0 m/s makes a sprint or jump mark
  wind-assisted, and a reaction under a tenth of a second is a
  false start that disqualifies the entry immediately.
- Field entries take three attempts and close on the third,
  keeping only the best mark in the direction the event rewards.
- Athlete names, emails, and categories make the registers
  manager-only, while recording results is operator work and
  the catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.athletics_club_domain import (
    ATHLETE_SPEC,
    CATEGORIES,
    ENTRY_SPEC,
    EVENTS,
    MEET_SPEC,
    MEMBER_KINDS,
    RESULT_SPEC,
    SPECS,
    START_SPEC,
    SURFACES,
    TRACK_SPEC,
    attempts_allowed,
    better_mark,
    cancellation_refund_cents,
    entry_fee_cents,
    event_points,
    has_qualified,
    is_false_start,
    qualifying_points,
    quote_athletics,
    wind_legal,
)
from rinkline.athletics_club_services import (
    add_athlete,
    add_track,
    athlete_position,
    athletics_summary,
    enter_event,
    event_position,
    finish_meet,
    meet_position,
    qualifying_position,
    record_result,
    record_start,
    schedule_meet,
    start_meet,
    track_position,
    withdraw_entry,
)

__all__ = [
    "ATHLETE_SPEC",
    "CATEGORIES",
    "COMMANDS",
    "ENTRY_SPEC",
    "EVENTS",
    "MEET_SPEC",
    "MEMBER_KINDS",
    "RESULT_SPEC",
    "SPECS",
    "START_SPEC",
    "SURFACES",
    "TRACK_SPEC",
    "add_athlete",
    "add_track",
    "athlete_position",
    "athletics_summary",
    "attempts_allowed",
    "better_mark",
    "cancellation_refund_cents",
    "enter_event",
    "entry_fee_cents",
    "event_points",
    "event_position",
    "finish_meet",
    "has_qualified",
    "is_false_start",
    "meet_position",
    "qualifying_points",
    "qualifying_position",
    "quote_athletics",
    "record_result",
    "record_start",
    "schedule_meet",
    "start_meet",
    "track_position",
    "wind_legal",
    "withdraw_entry",
]

catalogue = commands.catalogue_of(events=EVENTS, categories=CATEGORIES, surfaces=SURFACES)
list_tracks = commands.lister("ath_tracks", filters=("surface", "status"))
list_athletes = commands.lister("ath_athletes", filters=("category", "status"))
list_meets = commands.lister(
    "ath_meets", order="starts_at", filters=("status",), int_filters=("track_id",)
)
list_entries = commands.lister(
    "ath_entries", filters=("event_kind", "status"), int_filters=("meet_id", "athlete_id")
)
list_results = commands.lister(
    "ath_results", order="recorded_at", filters=("status",), int_filters=("entry_id",)
)
list_starts = commands.lister(
    "ath_starts", order="started_at", filters=("status",), int_filters=("entry_id",)
)
track_add = commands.delegate(add_track, "code", "name", "lanes:int", "surface")
track_sideline = commands.transitioner("ath_tracks", "out_of_service")
track_return = commands.transitioner("ath_tracks", "in_service")
track_retire = commands.transitioner("ath_tracks", "retired")
athlete_add = commands.delegate(add_athlete, "code", "name", "email", "category")
athlete_suspend = commands.transitioner("ath_athletes", "suspended")
athlete_reinstate = commands.transitioner("ath_athletes", "active")
athlete_retire = commands.transitioner("ath_athletes", "retired")
meet_schedule = commands.delegate(schedule_meet, "code", "name", "track_id:int", "starts_at")
meet_start = commands.delegate(start_meet, "id:int")
meet_finish = commands.delegate(finish_meet, "id:int")
entry_add = commands.delegate(
    enter_event, "meet_id:int", "athlete_id:int", "event_kind", "member_kind"
)
result = commands.delegate(
    record_result, "entry_id:int", "mark:int", "wind_tenths:int", "recorded_at"
)
start = commands.delegate(record_start, "entry_id:int", "reaction_ms:int", "started_at")
entry_withdraw = commands.delegate(withdraw_entry, "id:int", "withdrawn_at")
position = commands.delegate(meet_position, "id:int")
athlete = commands.delegate(athlete_position, "id:int")
quote = commands.calculator(
    quote_athletics, "event_kind", "member_kind", "mark:int", "wind_tenths:int"
)
summary = commands.delegate(athletics_summary, "window")
qualifying = commands.delegate(qualifying_position, "meet_id:int", "category")
track_pos = commands.delegate(track_position, "id:int")
event_pos = commands.delegate(event_position, "event_kind")

COMMANDS = commands.registry(
    "athletics",
    ("catalogue", "Events, categories, and surfaces.", catalogue),
    ("quote", "Points, wind legality, attempts, and fee.", quote),
    ("tracks", "Tracks by surface (manager).", list_tracks),
    ("athletes", "Athletes with categories (manager).", list_athletes),
    ("meets", "Meets by status (manager).", list_meets),
    ("entries", "Entries by event (manager).", list_entries),
    ("results", "Recorded marks and wind (manager).", list_results),
    ("starts", "Reaction times (manager).", list_starts),
    ("position", "Meet entries, points, fees (manager).", position),
    ("athlete-position", "Athlete points and records (manager).", athlete),
    ("summary", "Athletics club summary (manager).", summary),
    ("qualifying-position", "Meet qualifiers by category (manager).", qualifying),
    ("track-position", "Track meets and points (manager).", track_pos),
    ("event-position", "Event entries and best mark (manager).", event_pos),
    ("track-add", "Register a track by lanes and surface.", track_add),
    ("track-sideline", "Sideline a track.", track_sideline),
    ("track-return", "Return a track to service.", track_return),
    ("track-retire", "Retire a track for good.", track_retire),
    ("athlete-add", "Register an athlete in a category.", athlete_add),
    ("athlete-suspend", "Suspend an athlete.", athlete_suspend),
    ("athlete-reinstate", "Reinstate a suspended athlete.", athlete_reinstate),
    ("athlete-retire", "Retire an athlete for good.", athlete_retire),
    ("meet-schedule", "Schedule a meet on a track.", meet_schedule),
    ("meet-start", "Start a scheduled meet.", meet_start),
    ("meet-finish", "Finish a meet with no open entries.", meet_finish),
    ("entry-add", "Enter an athlete in one event.", entry_add),
    ("result", "Record a mark with its wind reading.", result),
    ("start", "Record a reaction time at the gun.", start),
    ("entry-withdraw", "Withdraw an entry for a ladder refund.", entry_withdraw),
)
