"""Fencing club: fencers, pistes, competitions, bouts, kit checks.

Rules unique to this slice:
- The winner word is computed from hits and bout kind; a level
  elimination bout is refused, a level pool bout is drawn, and
  both fencers reaching the target cannot be recorded.
- Kit passes on weapon weight, blade length, and mask punch
  grams together; the stored pass flag must match the computed
  bar, so a failed mask cannot be filed as a pass.
- Only checked-in entrants fence, entries respect capacity and
  the fencer's own weapon, and fees follow weapons entered.
- Fencer names, emails, licences, and fees are sensitive:
  registers, standings, positions, and the summary need a
  manager. Recording bouts and kit checks is operator work;
  catalogue and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.fencing_club_domain import (
    BOUT_KINDS,
    BOUT_SPEC,
    COMPETITION_SPEC,
    ENTRY_SPEC,
    FENCER_SPEC,
    PISTE_SPEC,
    SPECS,
    TARGET_HITS,
    WEAPONS,
    basis_points,
    bout_winner,
    card_penalty_hits,
    entry_fee_cents,
    grams_from_kg,
    indicator,
    kit_passes,
    ranking_points,
    victory_basis_points,
)
from rinkline.fencing_club_services import (
    check_kit,
    competition_position,
    enter_competition,
    fencing_summary,
    licences_due,
    pool_standings,
    quote_fencing,
    record_bout,
)

__all__ = [
    "BOUT_KINDS",
    "BOUT_SPEC",
    "COMPETITION_SPEC",
    "ENTRY_SPEC",
    "FENCER_SPEC",
    "PISTE_SPEC",
    "SPECS",
    "TARGET_HITS",
    "WEAPONS",
    "basis_points",
    "bout_winner",
    "card_penalty_hits",
    "check_kit",
    "competition_position",
    "enter_competition",
    "entry_fee_cents",
    "fencing_summary",
    "grams_from_kg",
    "indicator",
    "kit_passes",
    "licences_due",
    "pool_standings",
    "quote_fencing",
    "ranking_points",
    "record_bout",
    "victory_basis_points",
]

# -- CLI layer -------------------------------------------------------
fencing_catalogue = commands.catalogue_of(weapons=WEAPONS, bout_kinds=BOUT_KINDS)
fencing_quote = commands.calculator(
    quote_fencing, "base_cents:int", "weapons_entered:int", "victories:int", "bouts:int"
)
fencing_fencers = commands.lister("fencing_fencers", order="name", filters=("weapon", "status"))
fencing_fencer_add = commands.creator(
    "fencing_fencers", ("name", "email", "weapon", "licence_until")
)
fencing_pistes = commands.lister("fencing_pistes", order="code", filters=("status",))
fencing_piste_add = commands.creator("fencing_pistes", ("code", "length_m", "conductive"))
fencing_competitions = commands.lister(
    "fencing_competitions", order="starts_at", filters=("weapon", "status")
)
fencing_competition_add = commands.creator(
    "fencing_competitions",
    ("title", "weapon", "starts_at", "ends_at", "capacity", "base_fee_cents"),
)
fencing_competition_start = commands.transitioner("fencing_competitions", "running")
fencing_enter = commands.delegate(
    enter_competition, "competition_id:int", "fencer_id:int", "weapons_entered:int"
)
fencing_entries = commands.lister(
    "fencing_entries", order="id", filters=("weapon", "status"), int_filters=("competition_id",)
)
fencing_entry_check_in = commands.transitioner("fencing_entries", "checked_in")
fencing_bout_record = commands.delegate(
    record_bout,
    "competition_id:int",
    "piste_id:int",
    "left_id:int",
    "right_id:int",
    "kind",
    "left_hits:int",
    "right_hits:int",
    "yellow_cards:int",
    "red_cards:int",
    "fenced_at:datestr",
)
fencing_bouts = commands.lister(
    "fencing_bouts", order="fenced_at", filters=("kind", "winner"), int_filters=("competition_id",)
)
fencing_kit_check = commands.delegate(
    check_kit,
    "fencer_id:int",
    "checked_at:datestr",
    "checker_name",
    "weight_grams:int",
    "blade_cm:int",
    "mask_punch_grams:int",
)
fencing_standings = commands.delegate(pool_standings, "competition_id:int")
fencing_licences_due = commands.delegate(licences_due, "at:date", "within_days:int=30")
fencing_position = commands.delegate(competition_position, "competition_id:int")
fencing_summary_cmd = commands.delegate(fencing_summary, "window")

COMMANDS = commands.registry(
    "fencing",
    ("catalogue", "Weapons and bout kinds.", fencing_catalogue),
    ("quote", "Entry fee and victory share.", fencing_quote),
    ("fencers", "Fencer register (manager).", fencing_fencers),
    ("fencer-add", "Register a fencer (manager).", fencing_fencer_add),
    ("pistes", "Piste register (manager).", fencing_pistes),
    ("piste-add", "Register a piste (manager).", fencing_piste_add),
    ("competitions", "Competition register (manager).", fencing_competitions),
    ("competition-add", "Schedule a competition (manager).", fencing_competition_add),
    ("competition-start", "Start a competition.", fencing_competition_start),
    ("enter", "Enter a competition (manager).", fencing_enter),
    ("entries", "Entry register (manager).", fencing_entries),
    ("entry-check-in", "Check in an entrant.", fencing_entry_check_in),
    ("bout-record", "Record a bout.", fencing_bout_record),
    ("bouts", "Bout register (manager).", fencing_bouts),
    ("kit-check", "Check a fencer's kit.", fencing_kit_check),
    ("standings", "Pool standings (manager).", fencing_standings),
    ("licences-due", "Licences lapsing soon (manager).", fencing_licences_due),
    ("position", "One competition's entries and fees (manager).", fencing_position),
    ("summary", "Fencing summary over a window (manager).", fencing_summary_cmd),
)
