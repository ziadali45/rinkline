"""Angling club: waters, permits, peg matches, and weigh-ins.

Rules unique to this slice:
- A catch scores by species rate per kilogram and makes the
  specimen book at a species threshold; both are derived from
  the weighed grams, never typed. Bag limits cap pike, eel,
  and trout per entry, and the keepnet holds 25 kg at most.
- Pegs are drawn once per match and bounded by the water's
  peg count; catches land only inside the match window from
  a checked-in entry, so a fish cannot be weighed twice.
- Permit fees follow the member category day rate capped at
  a season, and one member cannot hold overlapping permits
  on the same water. Failed water chemistry closes a water.
- Member names and emails are sensitive: registers, positions,
  standings, and the summary need a manager. Permits, entries,
  catches, stocking, and inspecting are operator work;
  catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.angling_club_domain import (
    CATEGORIES,
    SPECIES,
    SPECS,
    WATER_KINDS,
    average_fish_grams,
    catch_points,
    is_specimen,
    permit_days,
    permit_fee_cents,
    water_chemistry_ok,
)
from rinkline.angling_club_services import (
    angling_summary,
    cancel_match,
    check_in_entry,
    complete_match,
    enter_match,
    expire_permits,
    inspect_water,
    issue_permit,
    match_standings,
    matches_due,
    member_position,
    permits_expiring,
    quote_angling,
    record_catch,
    revoke_permit,
    schedule_match,
    start_match,
    stock_water,
    water_position,
    withdraw_entry,
)

__all__ = [
    "CATEGORIES",
    "SPECIES",
    "SPECS",
    "WATER_KINDS",
    "angling_summary",
    "average_fish_grams",
    "cancel_match",
    "catch_points",
    "check_in_entry",
    "complete_match",
    "enter_match",
    "expire_permits",
    "inspect_water",
    "is_specimen",
    "issue_permit",
    "match_standings",
    "matches_due",
    "member_position",
    "permit_days",
    "permit_fee_cents",
    "permits_expiring",
    "quote_angling",
    "record_catch",
    "revoke_permit",
    "schedule_match",
    "start_match",
    "stock_water",
    "water_chemistry_ok",
    "water_position",
    "withdraw_entry",
]

# -- CLI layer -------------------------------------------------------
angling_catalogue = commands.catalogue_of(
    water_kinds=WATER_KINDS, categories=CATEGORIES, species=SPECIES
)
angling_quote = commands.calculator(
    quote_angling, "category", "starts_at:datestr", "ends_at:datestr", "species"
)
angling_waters = commands.lister("angling_waters", order="code", filters=("kind", "status"))
angling_water_add = commands.creator("angling_waters", ("code", "name", "kind", "pegs_count"))
angling_members = commands.lister("angling_members", order="name", filters=("category", "status"))
angling_member_add = commands.creator("angling_members", ("name", "email", "category", "joined_at"))
angling_permits = commands.lister(
    "angling_permits", order="starts_at", filters=("status",), int_filters=("water_id",)
)
angling_permit_issue = commands.delegate(
    issue_permit, "member_id:int", "water_id:int", "starts_at:datestr", "ends_at:datestr"
)
angling_permit_revoke = commands.delegate(revoke_permit, "permit_id:int")
angling_permits_expire = commands.delegate(expire_permits, "at:date")
angling_matches = commands.lister(
    "angling_matches", order="starts_at", filters=("status",), int_filters=("water_id",)
)
angling_match_schedule = commands.delegate(
    schedule_match,
    "water_id:int",
    "title",
    "starts_at:datestr",
    "ends_at:datestr",
    "entry_fee_cents:int",
)
angling_enter = commands.delegate(enter_match, "match_id:int", "member_id:int", "peg_number:int")
angling_entry_checkin = commands.delegate(check_in_entry, "entry_id:int")
angling_entry_withdraw = commands.delegate(withdraw_entry, "entry_id:int")
angling_match_start = commands.delegate(start_match, "match_id:int")
angling_match_complete = commands.delegate(complete_match, "match_id:int", "at:date")
angling_match_cancel = commands.delegate(cancel_match, "match_id:int")
angling_catch = commands.delegate(
    record_catch,
    "entry_id:int",
    "species",
    "weight_grams:int",
    "length_mm:int",
    "caught_at:datestr",
    "returned:flag",
)
angling_stock = commands.delegate(
    stock_water,
    "water_id:int",
    "species",
    "fish_count:int",
    "total_grams:int",
    "supplier_name",
    "stocked_at:datestr",
    "cost_cents:int",
)
angling_inspect = commands.delegate(
    inspect_water,
    "water_id:int",
    "checked_at:datestr",
    "checker_name",
    "oxygen_x10:int",
    "ph_x10:int",
)
angling_matches_due = commands.delegate(matches_due, "at:date", "within_days:int=90")
angling_permits_expiring = commands.delegate(permits_expiring, "at:date", "within_days:int=90")
angling_standings = commands.delegate(match_standings, "match_id:int")
angling_member_position = commands.delegate(member_position, "member_id:int")
angling_water_position = commands.delegate(water_position, "water_id:int")
angling_summary_cmd = commands.delegate(angling_summary, "window")

COMMANDS = commands.registry(
    "angling",
    ("catalogue", "Water kinds, categories, and species.", angling_catalogue),
    ("quote", "Permit fee and specimen line.", angling_quote),
    ("waters", "Water register (manager).", angling_waters),
    ("water-add", "Add a water (manager).", angling_water_add),
    ("members", "Member register (manager).", angling_members),
    ("member-add", "Register a member (manager).", angling_member_add),
    ("permits", "Permit register (manager).", angling_permits),
    ("permit-issue", "Issue a fishing permit.", angling_permit_issue),
    ("permit-revoke", "Revoke a permit (manager).", angling_permit_revoke),
    ("permits-expire", "Expire permits past their end.", angling_permits_expire),
    ("matches", "Match register (manager).", angling_matches),
    ("match-schedule", "Schedule a match.", angling_match_schedule),
    ("enter", "Enter a member at a peg.", angling_enter),
    ("entry-checkin", "Check an entry in.", angling_entry_checkin),
    ("entry-withdraw", "Withdraw an entry.", angling_entry_withdraw),
    ("match-start", "Start a match.", angling_match_start),
    ("match-complete", "Complete a match after its end.", angling_match_complete),
    ("match-cancel", "Cancel a match.", angling_match_cancel),
    ("catch", "Weigh a fish in.", angling_catch),
    ("stock", "Stock a water with fish.", angling_stock),
    ("inspect", "Check water chemistry.", angling_inspect),
    ("matches-due", "Matches starting soon (manager).", angling_matches_due),
    ("permits-expiring", "Permits ending soon (manager).", angling_permits_expiring),
    ("standings", "Match weigh-in ranking (manager).", angling_standings),
    ("member-position", "One member's record (manager).", angling_member_position),
    ("water-position", "One water's position (manager).", angling_water_position),
    ("summary", "Angling summary over a window (manager).", angling_summary_cmd),
)
