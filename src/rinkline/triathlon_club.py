"""Triathlon club: class races, seeded waves, splits, penalties.

Rules unique to this slice:
- A distance class fixes the leg metres, the base fee, and the
  believable pace floor per leg; an entry derives its age
  group from explicit years, its wave from predicted swim
  pace, and its fee from the age group's basis-point share.
- Wave capacity is counted in SQL inside the entry
  transaction, splits land only in swim-to-run order at a
  believable pace, and a finish needs all five legs before
  the total settles as splits plus standing penalties.
- The wetsuit verdict follows water temperature in tenths:
  mandatory in cold water, forbidden in warm, optional
  between the lines the domain states once.
- Athlete and official names make the registers manager-only;
  entries, splits, and penalties are operator work; catalogue
  and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.triathlon_club_domain import (
    AGE_GROUPS,
    DISTANCE_CLASSES,
    ENTRY_SPEC,
    LEGS,
    PENALTY_KINDS,
    PENALTY_SPEC,
    RACE_SPEC,
    SPECS,
    SPLIT_SPEC,
    age_group,
    cutoff_seconds,
    entry_fee_cents,
    finish_clock,
    pace_seconds_per_km,
    penalty_seconds,
    quote_triathlon,
    split_believable,
    wave_for_swim,
    wetsuit_verdict,
    withdrawal_refund_cents,
    within_cutoff,
)
from rinkline.triathlon_club_services import (
    add_race,
    enter_race,
    entry_position,
    finish_entry,
    issue_penalty,
    race_position,
    race_results,
    record_split,
    triathlon_summary,
    withdraw_entry,
)

__all__ = [
    "AGE_GROUPS",
    "COMMANDS",
    "DISTANCE_CLASSES",
    "ENTRY_SPEC",
    "LEGS",
    "PENALTY_KINDS",
    "PENALTY_SPEC",
    "RACE_SPEC",
    "SPECS",
    "SPLIT_SPEC",
    "add_race",
    "age_group",
    "cutoff_seconds",
    "enter_race",
    "entry_fee_cents",
    "entry_position",
    "finish_clock",
    "finish_entry",
    "issue_penalty",
    "pace_seconds_per_km",
    "penalty_seconds",
    "quote_triathlon",
    "race_position",
    "race_results",
    "record_split",
    "split_believable",
    "triathlon_summary",
    "wave_for_swim",
    "wetsuit_verdict",
    "withdraw_entry",
    "withdrawal_refund_cents",
    "within_cutoff",
]

catalogue = commands.catalogue_of(
    distance_classes=DISTANCE_CLASSES, legs=LEGS, penalty_kinds=PENALTY_KINDS
)
list_races = commands.lister(
    "triathlon_races", order="starts_at", filters=("distance_class", "status")
)
list_entries = commands.lister(
    "triathlon_entries", filters=("age_group", "status"), int_filters=("race_id", "wave")
)
race_add = commands.delegate(
    add_race,
    "code",
    "name",
    "distance_class",
    "starts_at",
    "wave_capacity:int",
    "water_temp_tenths_c:int",
)
race_open = commands.transitioner("triathlon_races", "open")
race_close = commands.transitioner("triathlon_races", "closed")
race_complete = commands.transitioner("triathlon_races", "completed")
race_cancel = commands.transitioner("triathlon_races", "cancelled")
enter = commands.delegate(
    enter_race, "race_id:int", "athlete_name", "birth_year:int", "predicted_swim_seconds:int"
)
withdraw = commands.delegate(withdraw_entry, "id:int", "withdrawn_at")
split = commands.delegate(record_split, "entry_id:int", "leg", "seconds:int", "recorded_at")
penalty = commands.delegate(issue_penalty, "entry_id:int", "kind", "official_name", "issued_at")
penalty_serve = commands.transitioner("triathlon_penalties", "served")
penalty_overturn = commands.transitioner("triathlon_penalties", "overturned")
finish = commands.delegate(finish_entry, "id:int")
dnf = commands.transitioner("triathlon_entries", "dnf")
dns = commands.transitioner("triathlon_entries", "dns")
results = commands.delegate(race_results, "id:int")
position = commands.delegate(race_position, "id:int")
quote = commands.calculator(quote_triathlon, "distance_class", "birth_year:int", "race_year:int")
entry = commands.delegate(entry_position, "id:int")
summary = commands.delegate(triathlon_summary, "window")

COMMANDS = commands.registry(
    "triathlon",
    ("catalogue", "Distance classes, legs, and penalty kinds.", catalogue),
    ("quote", "Exact entry fee and age group.", quote),
    ("races", "Races with classes and water temperature (manager).", list_races),
    ("entries", "Entries with athlete names (manager).", list_entries),
    ("results", "Finishers fastest first (manager).", results),
    ("position", "Race standing and fees (manager).", position),
    ("entry-position", "Entry splits and clock (manager).", entry),
    ("summary", "Triathlon summary (manager).", summary),
    ("race-add", "Plan a class race.", race_add),
    ("race-open", "Open a race for entries.", race_open),
    ("race-close", "Close entries on race morning.", race_close),
    ("race-complete", "Complete a closed race.", race_complete),
    ("race-cancel", "Cancel a race.", race_cancel),
    ("enter", "Enter an athlete into a seeded wave.", enter),
    ("withdraw", "Withdraw an entry for a ladder refund.", withdraw),
    ("split", "Record one leg split in race order.", split),
    ("penalty", "Issue a penalty by kind.", penalty),
    ("penalty-serve", "Mark a penalty served.", penalty_serve),
    ("penalty-overturn", "Overturn a penalty on appeal.", penalty_overturn),
    ("finish", "Finish an entry with all five legs.", finish),
    ("dnf", "Mark an entry did-not-finish.", dnf),
    ("dns", "Mark an entry did-not-start.", dns),
)
