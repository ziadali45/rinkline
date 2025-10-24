"""Billets: host families for junior players living away from home.

Rules unique to this slice:
- A host family is approved only with a safeguarding check dated
  within three years and a spare bedroom count that caps how many
  players the house may take; one player per spare bedroom, never
  a sofa counted as a bed.
- A placement runs for explicit dates inside one season (at most
  300 nights) and cannot start before the family's check date or
  run past its expiry, because a lapsed check mid-placement is
  exactly the gap safeguarding exists to close.
- The stipend is exact cents per night, paid monthly in arrears:
  a 31-night month at 1,800 cents is 55,800 cents, and a part
  month is nights actually stayed, not a rounded fraction.
- A player may hold one active placement at a time; moving house
  ends the old placement first, with the reason recorded.
- Family addresses, player names, and stipends are sensitive:
  every register here is manager-only.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.billets_domain import CHECK_VALID_DAYS as CHECK_VALID_DAYS
from rinkline.billets_domain import FAMILY_SPEC as FAMILY_SPEC
from rinkline.billets_domain import MAX_PLACEMENT_NIGHTS as MAX_PLACEMENT_NIGHTS
from rinkline.billets_domain import MEAL_PLANS as MEAL_PLANS
from rinkline.billets_domain import PAYMENT_SPEC as PAYMENT_SPEC
from rinkline.billets_domain import PLACEMENT_SPEC as PLACEMENT_SPEC
from rinkline.billets_domain import SPECS as SPECS
from rinkline.billets_domain import STIPEND_MAX_CENTS as STIPEND_MAX_CENTS
from rinkline.billets_domain import STIPEND_MIN_CENTS as STIPEND_MIN_CENTS
from rinkline.billets_domain import check_expiry as check_expiry
from rinkline.billets_domain import placement_nights as placement_nights
from rinkline.billets_domain import stipend_cents as stipend_cents
from rinkline.billets_services import billets_summary as billets_summary
from rinkline.billets_services import end as end
from rinkline.billets_services import end_placement as end_placement
from rinkline.billets_services import family_position as family_position
from rinkline.billets_services import family_show as family_show
from rinkline.billets_services import quote as quote
from rinkline.billets_services import summary as summary

# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    meal_plans=MEAL_PLANS,
    check_valid_days=CHECK_VALID_DAYS,
    max_placement_nights=MAX_PLACEMENT_NIGHTS,
    stipend_min_cents=STIPEND_MIN_CENTS,
    stipend_max_cents=STIPEND_MAX_CENTS,
)
list_families = commands.lister("billet_families", order="family_name", filters=("status",))
add_family = commands.creator(
    "billet_families",
    (
        "family_name",
        "contact_email",
        "address",
        "spare_bedrooms",
        "checked_at",
        "check_reference",
        "meal_plan",
    ),
)
approve_family = commands.dated_transitioner("billet_families", "approved")
list_placements = commands.lister(
    "billet_placements", order="starts_at", filters=("status",), int_filters=("family_id",)
)
place = commands.creator(
    "billet_placements",
    ("family_id", "player_name", "player_age", "starts_at", "ends_at", "nightly_cents"),
)
list_payments = commands.lister("billet_payments", order="paid_at", int_filters=("placement_id",))
pay = commands.creator(
    "billet_payments", ("placement_id", "paid_at", "nights", "amount_cents", "method")
)


COMMANDS = commands.registry(
    "billets",
    ("catalogue", "Meal plans, check validity, stipend band.", catalogue),
    ("quote", "Stipend for nights at a nightly rate.", quote),
    ("family-add", "Register a host family (manager).", add_family),
    ("families", "Host family register (manager).", list_families),
    ("family-approve", "Approve a checked family (manager).", approve_family),
    ("family", "Family position at a date (manager).", family_show),
    ("place", "Place a player with a family (manager).", place),
    ("placements", "Placement register (manager).", list_placements),
    ("end", "End or move a placement (manager).", end),
    ("pay", "Pay a month of stipend (manager).", pay),
    ("payments", "Stipend payment register (manager).", list_payments),
    ("summary", "Billet summary over a window (manager).", summary),
)
