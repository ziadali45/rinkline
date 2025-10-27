"""Goalie kit loans: pads, masks, blockers, and chest protectors.

Rules unique to this slice:
- Leg pads are sized by the goalie's ankle-to-knee measurement in
  exact millimetres, not by height folklore. A pad whose thigh rise
  leaves the five-hole open on the butterfly is a goal against, so
  the fit check computes the covered span and refuses a short pad.
- A mask is certified for five years from manufacture and is never
  loaned past that date, however clean the cage looks. The expiry
  is derived from the manufacture stamp the manager recorded.
- Kit comes back sweaty. A returned set is quarantined for a full
  day of drying and sanitising before it can go out again; the
  turnaround clock starts at the explicit return stamp.
- Deposits are exact cents by piece, and damage found on return
  (torn strap, cracked shell, cut palm) is charged against the
  deposit in the same transaction, never as a later surprise.
- The catalogue and the available list are viewer-safe. Loans and
  returns need an operator; adding kit, waiving damage, and the
  summary (which names borrowers) need a manager.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.goalie_kit_domain import DAMAGE_KINDS as DAMAGE_KINDS
from rinkline.goalie_kit_domain import DAMAGE_SPEC as DAMAGE_SPEC
from rinkline.goalie_kit_domain import DEPOSIT_CENTS as DEPOSIT_CENTS
from rinkline.goalie_kit_domain import DRYING_HOURS as DRYING_HOURS
from rinkline.goalie_kit_domain import KIT_SPEC as KIT_SPEC
from rinkline.goalie_kit_domain import LOAN_SPEC as LOAN_SPEC
from rinkline.goalie_kit_domain import MASK_CERT_YEARS as MASK_CERT_YEARS
from rinkline.goalie_kit_domain import PIECES as PIECES
from rinkline.goalie_kit_domain import SPECS as SPECS
from rinkline.goalie_kit_domain import THIGH_RISE_MM as THIGH_RISE_MM
from rinkline.goalie_kit_domain import covered_span_mm as covered_span_mm
from rinkline.goalie_kit_domain import deposit_for as deposit_for
from rinkline.goalie_kit_domain import mask_expires_at as mask_expires_at
from rinkline.goalie_kit_domain import pad_fits as pad_fits
from rinkline.goalie_kit_services import add_kit as add_kit
from rinkline.goalie_kit_services import goalie_kit_summary as goalie_kit_summary
from rinkline.goalie_kit_services import loan_kit as loan_kit
from rinkline.goalie_kit_services import record_damage as record_damage
from rinkline.goalie_kit_services import release_dried as release_dried
from rinkline.goalie_kit_services import return_kit as return_kit

# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    pieces=PIECES,
    damage_kinds=DAMAGE_KINDS,
    deposit_cents=DEPOSIT_CENTS,
    thigh_rise_mm=THIGH_RISE_MM,
    mask_cert_years=MASK_CERT_YEARS,
    drying_hours=DRYING_HOURS,
)
list_kit = commands.lister("goalie_kit_items", order="code", filters=("piece", "status"))
add = commands.delegate(
    add_kit, "code", "piece", "size_label", "pad_length_mm:int=0", "manufactured_at:datestr?"
)
loan = commands.delegate(
    loan_kit, "kit_id:int", "borrower_name", "ankle_knee_mm:int", "loaned_at", "due_at"
)
return_ = commands.delegate(return_kit, "id:int", "returned_at")
damage = commands.delegate(record_damage, "loan_id:int", "kind", "charge_cents:int", "found_at")
release = commands.delegate(release_dried, "id:int", "at")
summary = commands.delegate(goalie_kit_summary, "window")

COMMANDS = commands.registry(
    "goaliekit",
    ("catalogue", "Pieces, deposits, thigh rise, mask life.", catalogue),
    ("kit", "Goalie kit pieces.", list_kit),
    ("add", "Add a piece of goalie kit (manager).", add),
    ("loan", "Loan a fitted piece to a goalie.", loan),
    ("return", "Return a loan; kit dries for a day.", return_),
    ("damage", "Record damage against a loan.", damage),
    ("release", "Release dried kit back to available.", release),
    ("summary", "Goalie kit summary (manager).", summary),
)
