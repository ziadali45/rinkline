"""Swimming club: seeding, splits, place points, qualifying.

Rules unique to this slice:
- Heats seed from entry times with the fastest heat last and
  lanes fanning out from the middle; no-time entries seed
  behind the whole timed field.
- A result's total is the exact sum of its splits in
  centiseconds, and its points follow the place table; a
  disqualification scores nothing and must carry its reason.
- Qualifying standards scale from the 100 m column with a
  fatigue allowance, in exact integer arithmetic.
- Swimmer names and emails make the registers manager-only,
  while recording results is operator work and the catalogue
  and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.swimming_club_domain import (
    DISTANCES_M,
    ENTRY_SPEC,
    GALA_SPEC,
    MEMBER_KINDS,
    POOL_SPEC,
    RESULT_SPEC,
    SPECS,
    STROKES,
    SWIMMER_SPEC,
    cancellation_refund_cents,
    entry_fee_cents,
    lane_order,
    lengths_for,
    place_points,
    qualifying_cs,
    quote_swimming,
    seed_lane,
    splits_total_cs,
)
from rinkline.swimming_club_services import (
    add_pool,
    add_swimmer,
    enter_event,
    finish_gala,
    gala_position,
    record_result,
    schedule_gala,
    seed_event,
    start_gala,
    swimmer_position,
    swimming_summary,
    withdraw_entry,
)

__all__ = [
    "COMMANDS",
    "DISTANCES_M",
    "ENTRY_SPEC",
    "GALA_SPEC",
    "MEMBER_KINDS",
    "POOL_SPEC",
    "RESULT_SPEC",
    "SPECS",
    "STROKES",
    "SWIMMER_SPEC",
    "add_pool",
    "add_swimmer",
    "cancellation_refund_cents",
    "enter_event",
    "entry_fee_cents",
    "finish_gala",
    "gala_position",
    "lane_order",
    "lengths_for",
    "place_points",
    "qualifying_cs",
    "quote_swimming",
    "record_result",
    "schedule_gala",
    "seed_event",
    "seed_lane",
    "splits_total_cs",
    "start_gala",
    "swimmer_position",
    "swimming_summary",
    "withdraw_entry",
]

catalogue = commands.catalogue_of(strokes=STROKES, distances_m=DISTANCES_M)
list_pools = commands.lister("swim_pools", filters=("status",), int_filters=("length_m",))
list_swimmers = commands.lister("swim_swimmers", filters=("squad", "status"))
list_galas = commands.lister(
    "swim_galas", order="starts_at", filters=("status",), int_filters=("pool_id",)
)
list_entries = commands.lister(
    "swim_entries",
    filters=("stroke", "status"),
    int_filters=("gala_id", "swimmer_id", "distance_m"),
)
list_results = commands.lister(
    "swim_results", order="raced_at", filters=("status",), int_filters=("entry_id", "place")
)
pool_add = commands.delegate(add_pool, "code", "name", "length_m:int", "lanes:int")
pool_sideline = commands.transitioner("swim_pools", "out_of_service")
pool_return = commands.transitioner("swim_pools", "in_service")
pool_retire = commands.transitioner("swim_pools", "retired")
swimmer_add = commands.delegate(add_swimmer, "code", "name", "email", "squad")
swimmer_suspend = commands.transitioner("swim_swimmers", "suspended")
swimmer_reinstate = commands.transitioner("swim_swimmers", "active")
swimmer_retire = commands.transitioner("swim_swimmers", "retired")
gala_schedule = commands.delegate(schedule_gala, "code", "name", "pool_id:int", "starts_at")
gala_start = commands.delegate(start_gala, "id:int")
gala_finish = commands.delegate(finish_gala, "id:int")
entry_add = commands.delegate(
    enter_event,
    "gala_id:int",
    "swimmer_id:int",
    "stroke",
    "distance_m:int",
    "member_kind",
    "entry_time_cs:int",
)
seed = commands.delegate(seed_event, "gala_id:int", "stroke", "distance_m:int")
result = commands.delegate(
    record_result,
    "entry_id:int",
    "place:int",
    "splits_cs",
    "disqualified:int",
    "dq_reason",
    "raced_at",
)
entry_withdraw = commands.delegate(withdraw_entry, "id:int", "withdrawn_at")
position = commands.delegate(gala_position, "id:int")
swimmer = commands.delegate(swimmer_position, "id:int")
quote = commands.calculator(quote_swimming, "stroke", "distance_m:int", "member_kind", "lanes:int")
summary = commands.delegate(swimming_summary, "window")

COMMANDS = commands.registry(
    "swimming",
    ("catalogue", "Strokes and distances.", catalogue),
    ("quote", "Entry fee, qualifying standard, fastest lane.", quote),
    ("pools", "Pools by length and lanes (manager).", list_pools),
    ("swimmers", "Swimmers with emails (manager).", list_swimmers),
    ("galas", "Galas by status (manager).", list_galas),
    ("entries", "Entries with seed times (manager).", list_entries),
    ("results", "Results with splits (manager).", list_results),
    ("position", "Gala entries, results, fees (manager).", position),
    ("swimmer-position", "Swimmer points and wins (manager).", swimmer),
    ("summary", "Swimming club summary (manager).", summary),
    ("pool-add", "Register a pool by length and lanes.", pool_add),
    ("pool-sideline", "Sideline a pool.", pool_sideline),
    ("pool-return", "Return a pool to service.", pool_return),
    ("pool-retire", "Retire a pool for good.", pool_retire),
    ("swimmer-add", "Register a swimmer in a squad.", swimmer_add),
    ("swimmer-suspend", "Suspend a swimmer.", swimmer_suspend),
    ("swimmer-reinstate", "Reinstate a suspended swimmer.", swimmer_reinstate),
    ("swimmer-retire", "Retire a swimmer for good.", swimmer_retire),
    ("gala-schedule", "Schedule a gala at a pool.", gala_schedule),
    ("gala-start", "Start a scheduled gala.", gala_start),
    ("gala-finish", "Finish a gala with no open entries.", gala_finish),
    ("entry-add", "Enter a swimmer in an event.", entry_add),
    ("seed", "Seed an event's heats from entry times.", seed),
    ("result", "Record a result from its splits.", result),
    ("entry-withdraw", "Withdraw an entry for a ladder refund.", entry_withdraw),
)
