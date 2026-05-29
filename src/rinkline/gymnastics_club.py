"""Gymnastics club: apparatus, difficulty caps, all-around totals.

Rules unique to this slice:
- Four apparatus make an all-around entry, each recorded once;
  the fourth routine closes the entry with its exact total.
- Declared difficulty is capped by the gymnast's registered
  level, execution scores down from ten, and neutral penalties
  come off in whole tenths, all in hundredths of a point.
- A meet is only scheduled when every apparatus is in service,
  and a team total counts its best three finished entries.
- Gymnast names, emails, and levels make the registers
  manager-only, while recording routines is operator work and
  the catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.gymnastics_club_domain import (
    APPARATUS,
    APPARATUS_SPEC,
    ENTRY_SPEC,
    GYMNAST_SPEC,
    LEVELS,
    MEET_SPEC,
    MEMBER_KINDS,
    ROUTINE_SPEC,
    SPECS,
    TEAM_SPEC,
    all_around_hundredths,
    cancellation_refund_cents,
    difficulty_cap_hundredths,
    entry_fee_cents,
    medal_band,
    quote_gymnastics,
    routine_score_hundredths,
    team_total_hundredths,
)
from rinkline.gymnastics_club_services import (
    add_apparatus,
    add_gymnast,
    add_team,
    apparatus_position,
    enter_meet,
    entry_position,
    finish_meet,
    gymnast_position,
    gymnastics_summary,
    medal_table,
    meet_position,
    record_routine,
    schedule_meet,
    start_meet,
    team_position,
    withdraw_entry,
)

__all__ = [
    "APPARATUS",
    "APPARATUS_SPEC",
    "COMMANDS",
    "ENTRY_SPEC",
    "GYMNAST_SPEC",
    "LEVELS",
    "MEET_SPEC",
    "MEMBER_KINDS",
    "ROUTINE_SPEC",
    "SPECS",
    "TEAM_SPEC",
    "add_apparatus",
    "add_gymnast",
    "add_team",
    "all_around_hundredths",
    "apparatus_position",
    "cancellation_refund_cents",
    "difficulty_cap_hundredths",
    "enter_meet",
    "entry_fee_cents",
    "entry_position",
    "finish_meet",
    "gymnast_position",
    "gymnastics_summary",
    "medal_band",
    "medal_table",
    "meet_position",
    "quote_gymnastics",
    "record_routine",
    "routine_score_hundredths",
    "schedule_meet",
    "start_meet",
    "team_position",
    "team_total_hundredths",
    "withdraw_entry",
]

catalogue = commands.catalogue_of(apparatus=APPARATUS, levels=LEVELS)
list_apparatus = commands.lister("gym_apparatus", filters=("apparatus_kind", "status"))
list_gymnasts = commands.lister("gym_gymnasts", filters=("level", "status"))
list_teams = commands.lister("gym_teams", filters=("level", "status"))
list_meets = commands.lister("gym_meets", order="starts_at", filters=("status",))
list_entries = commands.lister(
    "gym_entries", filters=("status",), int_filters=("meet_id", "gymnast_id", "team_id")
)
list_routines = commands.lister(
    "gym_routines", order="performed_at", filters=("apparatus", "status"), int_filters=("entry_id",)
)
apparatus_add = commands.delegate(
    add_apparatus, "code", "name", "apparatus_kind", "mat_thickness_mm:int"
)
apparatus_sideline = commands.transitioner("gym_apparatus", "out_of_service")
apparatus_return = commands.transitioner("gym_apparatus", "in_service")
apparatus_retire = commands.transitioner("gym_apparatus", "retired")
gymnast_add = commands.delegate(add_gymnast, "code", "name", "email", "level")
gymnast_suspend = commands.transitioner("gym_gymnasts", "suspended")
gymnast_reinstate = commands.transitioner("gym_gymnasts", "active")
gymnast_retire = commands.transitioner("gym_gymnasts", "retired")
team_add = commands.delegate(add_team, "code", "name", "level")
team_suspend = commands.transitioner("gym_teams", "suspended")
team_reinstate = commands.transitioner("gym_teams", "active")
team_retire = commands.transitioner("gym_teams", "retired")
meet_schedule = commands.delegate(schedule_meet, "code", "name", "starts_at")
meet_start = commands.delegate(start_meet, "id:int")
meet_finish = commands.delegate(finish_meet, "id:int")
entry_add = commands.delegate(
    enter_meet, "meet_id:int", "gymnast_id:int", "team_id:int", "member_kind"
)
routine = commands.delegate(
    record_routine,
    "entry_id:int",
    "apparatus",
    "difficulty_hundredths:int",
    "execution_hundredths:int",
    "penalty_hundredths:int",
    "performed_at",
)
entry_withdraw = commands.delegate(withdraw_entry, "id:int", "withdrawn_at")
position = commands.delegate(meet_position, "id:int")
gymnast = commands.delegate(gymnast_position, "id:int")
team = commands.delegate(team_position, "meet_id:int", "team_id:int")
quote = commands.calculator(
    quote_gymnastics,
    "level",
    "member_kind",
    "difficulty_hundredths:int",
    "execution_hundredths:int",
    "penalty_hundredths:int",
)
summary = commands.delegate(gymnastics_summary, "window")
apparatus_pos = commands.delegate(apparatus_position, "apparatus")
medals = commands.delegate(medal_table, "id:int")
entry_pos = commands.delegate(entry_position, "id:int")

COMMANDS = commands.registry(
    "gymnastics",
    ("catalogue", "Apparatus and levels.", catalogue),
    ("quote", "Difficulty cap, routine score, and entry fee.", quote),
    ("apparatus", "Apparatus and mats (manager).", list_apparatus),
    ("gymnasts", "Gymnasts with levels (manager).", list_gymnasts),
    ("teams", "Teams by level (manager).", list_teams),
    ("meets", "Meets by status (manager).", list_meets),
    ("entries", "Entries with totals (manager).", list_entries),
    ("routines", "Routines by apparatus (manager).", list_routines),
    ("position", "Meet entries, routines, fees (manager).", position),
    ("gymnast-position", "Gymnast totals and routines (manager).", gymnast),
    ("team-position", "Team counting total (manager).", team),
    ("summary", "Gymnastics club summary (manager).", summary),
    ("apparatus-position", "Apparatus routines and best (manager).", apparatus_pos),
    ("medal-table", "Meet medal table by level (manager).", medals),
    ("entry-position", "Entry apparatus remaining (manager).", entry_pos),
    ("apparatus-add", "Register a piece of apparatus.", apparatus_add),
    ("apparatus-sideline", "Sideline a piece of apparatus.", apparatus_sideline),
    ("apparatus-return", "Return apparatus to service.", apparatus_return),
    ("apparatus-retire", "Retire apparatus for good.", apparatus_retire),
    ("gymnast-add", "Register a gymnast at a level.", gymnast_add),
    ("gymnast-suspend", "Suspend a gymnast.", gymnast_suspend),
    ("gymnast-reinstate", "Reinstate a suspended gymnast.", gymnast_reinstate),
    ("gymnast-retire", "Retire a gymnast for good.", gymnast_retire),
    ("team-add", "Register a team at a level.", team_add),
    ("team-suspend", "Suspend a team.", team_suspend),
    ("team-reinstate", "Reinstate a suspended team.", team_reinstate),
    ("team-retire", "Retire a team for good.", team_retire),
    ("meet-schedule", "Schedule a meet with full apparatus.", meet_schedule),
    ("meet-start", "Start a scheduled meet.", meet_start),
    ("meet-finish", "Finish a meet with no open entries.", meet_finish),
    ("entry-add", "Enter a gymnast for a team.", entry_add),
    ("routine", "Record one apparatus routine.", routine),
    ("entry-withdraw", "Withdraw an entry for a ladder refund.", entry_withdraw),
)
