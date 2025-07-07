"""Figure skating costumes: hire, alteration, and cleaning.

Rules unique to this slice:
- A costume hires for an exact nightly rate in cents with a
  deposit of twice the replacement share: deposit is the
  replacement cost capped at 20,000 cents, computed at hire.
- Alterations are priced per centimetre of seam taken in or let
  out (120 cents/cm) plus a flat 800-cent fitting fee; letting
  out beyond the seam allowance recorded on the costume is
  refused, because there is no fabric where there is no fabric.
- A costume returned marked goes to cleaning before it can hire
  again; cleaning is logged with method and cost, and delicate
  beading is hand-wash only.
- Sizes are recorded as chest/waist centimetres, not dress-size
  labels, so a hire can be matched to a skater honestly.
- Skater names and deposits are manager-only; the price list is
  public.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.costumes_services import (
    ALTERATION_SPEC,
    CLEANING_METHODS,
    CLEANING_SPEC,
    CONDITIONS,
    COSTUME_SPEC,
    DEPOSIT_CAP_CENTS,
    FITTING_FEE_CENTS,
    HIRE_SPEC,
    SEAM_CENTS_PER_CM,
    SPECS,
    alteration_cents,
    clean_costume,
    costumes_summary,
    deposit_cents,
    hire_cents,
    hire_costume,
    return_costume,
)
from rinkline.store import Record

__all__ = (
    "ALTERATION_SPEC",
    "CLEANING_METHODS",
    "CLEANING_SPEC",
    "COMMANDS",
    "CONDITIONS",
    "COSTUME_SPEC",
    "DEPOSIT_CAP_CENTS",
    "FITTING_FEE_CENTS",
    "HIRE_SPEC",
    "SEAM_CENTS_PER_CM",
    "SPECS",
    "add_costume",
    "alter",
    "alteration_cents",
    "catalogue",
    "clean",
    "clean_costume",
    "costumes_summary",
    "deposit_cents",
    "hire",
    "hire_cents",
    "hire_costume",
    "list_alterations",
    "list_cleanings",
    "list_costumes",
    "list_hires",
    "quote",
    "return_cmd",
    "return_costume",
    "summary",
)

# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    cleaning_methods=CLEANING_METHODS,
    conditions=CONDITIONS,
    seam_cents_per_cm=SEAM_CENTS_PER_CM,
    fitting_fee_cents=FITTING_FEE_CENTS,
    deposit_cap_cents=DEPOSIT_CAP_CENTS,
)
list_costumes = commands.lister("costumes", order="name", filters=("status",))
add_costume = commands.creator(
    "costumes",
    (
        "name",
        "chest_cm",
        "waist_cm",
        "seam_allowance_cm",
        "beaded",
        "nightly_cents",
        "replacement_cents",
    ),
)
list_hires = commands.lister(
    "costume_hires",
    order="starts_at",
    filters=("skater_name", "status"),
    int_filters=("costume_id",),
)
alter = commands.creator(
    "costume_alterations",
    ("costume_id", "altered_at", "direction", "seam_cm", "cost_cents", "tailor_name"),
)
list_alterations = commands.lister(
    "costume_alterations", order="altered_at", int_filters=("costume_id",)
)
list_cleanings = commands.lister(
    "costume_cleanings",
    order="cleaned_at",
    filters=("method",),
    int_filters=("costume_id",),
)


hire = commands.delegate(
    hire_costume,
    "costume_id:int",
    "skater_name",
    "starts_at",
    "ends_at",
    "condition_out",
)


return_cmd = commands.delegate(return_costume, "hire_id:int", "returned_at", "condition_in")


clean = commands.delegate(
    clean_costume,
    "costume_id:int",
    "cleaned_at",
    "method",
    "cost_cents:int=0",
)


@commands.options("seam_cm")
def quote(_ctx: commands.Context, args: commands.Args) -> Record:
    seam = commands.require_int(args, "seam_cm")
    return {"seam_cm": seam, "alteration_cents": alteration_cents(seam)}


summary = commands.delegate(costumes_summary, "window")


COMMANDS = commands.registry(
    "costumes",
    ("catalogue", "Cleaning methods and alteration prices.", catalogue),
    ("quote", "Alteration price for seam centimetres.", quote),
    ("list", "Costume register (manager).", list_costumes),
    ("add", "Register a costume (manager).", add_costume),
    ("hire", "Hire a costume (manager).", hire),
    ("hires", "Hire register (manager).", list_hires),
    ("return", "Return a costume (manager).", return_cmd),
    ("alter", "Record an alteration (manager).", alter),
    ("alterations", "Alteration register (manager).", list_alterations),
    ("clean", "Clean a costume (manager).", clean),
    ("cleanings", "Cleaning register (manager).", list_cleanings),
    ("summary", "Costume summary over a window (manager).", summary),
)
