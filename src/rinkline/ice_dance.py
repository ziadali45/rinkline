"""Ice dance: partners, pattern dances, and judged tests.

Rules unique to this slice:
- A pairing is one lead and one follow whose test levels are at
  most one apart; a gold dancer may not be paired with a
  preliminary dancer and call it a test partnership. Height is
  exact centimetres and the pair may differ by at most 30 cm,
  because lifts and holds are choreographed around that gap.
- Pattern dances carry their real tempo in beats per minute and
  the beats in one pattern. The time for a stated number of
  pattern repeats is computed in exact tenths of a second, never
  typed, so a session plan cannot quietly shrink a dance.
- A test is judged in tenths of a mark per judge, sixty tenths
  being a perfect mark. The pass score is basis points of the
  marks available, computed from the totals; 6,000 bps passes.
  A pass at the pair's own level promotes both partners one
  level, capped at gold, in the same transaction as the test.
- Skater names are sensitive: registers, pairings, and positions
  need a manager. The catalogue and duration quote are public.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.ice_dance_services import (
    DANCE_NAMES,
    DANCES,
    LEVELS,
    MAX_HEIGHT_GAP_CM,
    MAX_LEVEL_GAP,
    PAIRING_SPEC,
    PARTNER_SPEC,
    PASS_BPS,
    PERFECT_MARK_TENTHS,
    ROLES,
    SPECS,
    TEST_SPEC,
    dance_seconds_tenths,
    dance_summary,
    level_index,
    pair_partners,
    partner_position,
    pass_bps,
    quote_duration,
    record_test,
    unpaired_partners,
)

__all__ = (
    "COMMANDS",
    "DANCES",
    "DANCE_NAMES",
    "LEVELS",
    "MAX_HEIGHT_GAP_CM",
    "MAX_LEVEL_GAP",
    "PAIRING_SPEC",
    "PARTNER_SPEC",
    "PASS_BPS",
    "PERFECT_MARK_TENTHS",
    "ROLES",
    "SPECS",
    "TEST_SPEC",
    "add_partner",
    "catalogue",
    "dance_seconds_tenths",
    "dance_summary",
    "end_pairing",
    "level_index",
    "list_pairings",
    "list_partners",
    "list_tests",
    "pair",
    "pair_partners",
    "partner_position",
    "pass_bps",
    "position",
    "quote",
    "quote_duration",
    "record_test",
    "summary",
    "test",
    "unpaired",
    "unpaired_partners",
)

# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    levels=LEVELS,
    roles=ROLES,
    dances={name: facts[0] for name, facts in DANCES.items()},
    pass_bps=PASS_BPS,
    max_level_gap=MAX_LEVEL_GAP,
    max_height_gap_cm=MAX_HEIGHT_GAP_CM,
)
quote = commands.calculator(quote_duration, "dance", "repeats:int")
list_partners = commands.lister(
    "dance_partners", order="skater_name", filters=("role", "level", "status")
)
add_partner = commands.creator("dance_partners", ("skater_name", "role", "level", "height_cm"))
pair = commands.delegate(
    pair_partners, "lead_id:int", "follow_id:int", "dance", "paired_at:datestr"
)
list_pairings = commands.lister("dance_pairings", order="paired_at", filters=("dance", "status"))
end_pairing = commands.transitioner("dance_pairings", "ended")
test = commands.delegate(
    record_test,
    "pairing_id:int",
    "dance",
    "tested_at:datestr",
    "judge_count:int",
    "total_marks_tenths:int",
)
list_tests = commands.lister(
    "dance_tests", order="tested_at", filters=("dance", "status"), int_filters=("pairing_id",)
)
position = commands.delegate(partner_position, "skater_name")
unpaired = commands.delegate(unpaired_partners, "role")
summary = commands.delegate(dance_summary, "window")

COMMANDS = commands.registry(
    "icedance",
    ("catalogue", "Levels, dances, and pass mark.", catalogue),
    ("quote", "Pattern duration at tempo.", quote),
    ("partners", "Partner register (manager).", list_partners),
    ("partner-add", "Register a partner (manager).", add_partner),
    ("pair", "Pair a lead and follow (operator).", pair),
    ("pairings", "Pairing register (manager).", list_pairings),
    ("end", "End a pairing (manager).", end_pairing),
    ("test", "Record a judged test (operator).", test),
    ("tests", "Test register (manager).", list_tests),
    ("position", "Skater dance position (manager).", position),
    ("unpaired", "Partners awaiting a pairing (manager).", unpaired),
    ("summary", "Ice dance summary over a window (manager).", summary),
)
