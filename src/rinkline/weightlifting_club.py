"""Weightlifting club: attempts, classes, coefficient scoring.

Rules unique to this slice:
- Three snatch attempts then three clean-and-jerk attempts; the
  declared weight never goes down, and rises at least a kilo
  after a good lift.
- A total needs a good lift in both halves: miss every snatch or
  every jerk and the entry bombs out scoring zero.
- Bodyweight classes are ceiling-inclusive and totals score by
  the class coefficient in exact integer arithmetic.
- Lifter names, emails, and bodyweights make the registers
  manager-only, while recording attempts is operator work and
  the catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.weightlifting_club_domain import (
    ATTEMPT_SPEC,
    BAR_KINDS,
    BAR_SPEC,
    CLASS_LABELS,
    ENTRY_SPEC,
    LIFTER_SPEC,
    LIFTS,
    MEET_SPEC,
    MEMBER_KINDS,
    PLATFORM_SPEC,
    SPECS,
    cancellation_refund_cents,
    coefficient_bp,
    entry_fee_cents,
    loaded_tenths_kg,
    next_declared_kg,
    quote_weightlifting,
    score_points,
    weight_class,
)
from rinkline.weightlifting_club_services import (
    add_bar,
    add_lifter,
    add_platform,
    enter_meet,
    finish_meet,
    lifter_position,
    meet_position,
    record_attempt,
    schedule_meet,
    start_meet,
    weightlifting_summary,
    withdraw_entry,
)

__all__ = [
    "ATTEMPT_SPEC",
    "BAR_KINDS",
    "BAR_SPEC",
    "CLASS_LABELS",
    "COMMANDS",
    "ENTRY_SPEC",
    "LIFTER_SPEC",
    "LIFTS",
    "MEET_SPEC",
    "MEMBER_KINDS",
    "PLATFORM_SPEC",
    "SPECS",
    "add_bar",
    "add_lifter",
    "add_platform",
    "cancellation_refund_cents",
    "coefficient_bp",
    "enter_meet",
    "entry_fee_cents",
    "finish_meet",
    "lifter_position",
    "loaded_tenths_kg",
    "meet_position",
    "next_declared_kg",
    "quote_weightlifting",
    "record_attempt",
    "schedule_meet",
    "score_points",
    "start_meet",
    "weight_class",
    "weightlifting_summary",
    "withdraw_entry",
]

catalogue = commands.catalogue_of(lifts=LIFTS, classes=CLASS_LABELS, bar_kinds=BAR_KINDS)
list_platforms = commands.lister("wl_platforms", filters=("status",))
list_lifters = commands.lister("wl_lifters", filters=("weight_class", "status"))
list_bars = commands.lister("wl_bars", filters=("bar_kind", "status"))
list_meets = commands.lister(
    "wl_meets", order="starts_at", filters=("status",), int_filters=("platform_id",)
)
list_entries = commands.lister(
    "wl_entries", filters=("status",), int_filters=("meet_id", "lifter_id")
)
list_attempts = commands.lister(
    "wl_attempts", order="lifted_at", filters=("lift", "status"), int_filters=("entry_id",)
)
platform_add = commands.delegate(add_platform, "code", "name", "boards_count:int")
platform_sideline = commands.transitioner("wl_platforms", "out_of_service")
platform_return = commands.transitioner("wl_platforms", "in_service")
platform_retire = commands.transitioner("wl_platforms", "retired")
lifter_add = commands.delegate(add_lifter, "code", "name", "email", "bodyweight_grams:int")
lifter_suspend = commands.transitioner("wl_lifters", "suspended")
lifter_reinstate = commands.transitioner("wl_lifters", "active")
lifter_retire = commands.transitioner("wl_lifters", "retired")
bar_add = commands.delegate(add_bar, "code", "bar_kind")
bar_sideline = commands.transitioner("wl_bars", "out_of_service")
bar_return = commands.transitioner("wl_bars", "in_service")
bar_retire = commands.transitioner("wl_bars", "retired")
meet_schedule = commands.delegate(schedule_meet, "code", "name", "platform_id:int", "starts_at")
meet_start = commands.delegate(start_meet, "id:int")
meet_finish = commands.delegate(finish_meet, "id:int")
entry_add = commands.delegate(enter_meet, "meet_id:int", "lifter_id:int", "member_kind")
attempt = commands.delegate(
    record_attempt, "entry_id:int", "lift", "weight_kg:int", "succeeded:int", "lifted_at"
)
entry_withdraw = commands.delegate(withdraw_entry, "id:int", "withdrawn_at")
position = commands.delegate(meet_position, "id:int")
lifter = commands.delegate(lifter_position, "id:int")
quote = commands.calculator(
    quote_weightlifting, "bodyweight_grams:int", "member_kind", "total_kg:int"
)
summary = commands.delegate(weightlifting_summary, "window")

COMMANDS = commands.registry(
    "weightlifting",
    ("catalogue", "Lifts, weight classes, and bar kinds.", catalogue),
    ("quote", "Class, coefficient, score, and entry fee.", quote),
    ("platforms", "Platforms and boards (manager).", list_platforms),
    ("lifters", "Lifters with bodyweights (manager).", list_lifters),
    ("bars", "Bars by kind and mass (manager).", list_bars),
    ("meets", "Meets by status (manager).", list_meets),
    ("entries", "Entries with totals (manager).", list_entries),
    ("attempts", "Attempts by lift (manager).", list_attempts),
    ("position", "Meet entries, attempts, fees (manager).", position),
    ("lifter-position", "Lifter totals and bomb-outs (manager).", lifter),
    ("summary", "Weightlifting club summary (manager).", summary),
    ("platform-add", "Register a lifting platform.", platform_add),
    ("platform-sideline", "Sideline a platform.", platform_sideline),
    ("platform-return", "Return a platform to service.", platform_return),
    ("platform-retire", "Retire a platform for good.", platform_retire),
    ("lifter-add", "Register a lifter by bodyweight.", lifter_add),
    ("lifter-suspend", "Suspend a lifter.", lifter_suspend),
    ("lifter-reinstate", "Reinstate a suspended lifter.", lifter_reinstate),
    ("lifter-retire", "Retire a lifter for good.", lifter_retire),
    ("bar-add", "Register a bar by kind.", bar_add),
    ("bar-sideline", "Sideline a bar.", bar_sideline),
    ("bar-return", "Return a bar to service.", bar_return),
    ("bar-retire", "Retire a bar for good.", bar_retire),
    ("meet-schedule", "Schedule a meet on a platform.", meet_schedule),
    ("meet-start", "Start a scheduled meet.", meet_start),
    ("meet-finish", "Finish a meet with no open entries.", meet_finish),
    ("entry-add", "Enter a lifter in a meet.", entry_add),
    ("attempt", "Record one snatch or clean-and-jerk attempt.", attempt),
    ("entry-withdraw", "Withdraw an entry for a ladder refund.", entry_withdraw),
)
