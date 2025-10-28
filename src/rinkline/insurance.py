"""Insurance policies, claims, excess, limits, and settlements.

Rules unique to this slice:
- A claim's payout is computed, never typed: the claimed amount
  capped at the policy limit, minus the excess, floored at
  zero. A claim at or under the excess therefore pays nothing
  and says so in exact cents instead of vanishing.
- A claim must have occurred inside the policy window and be
  reported within thirty days of occurring, both checked
  against explicit operator dates inside the creating
  transaction. A lapsed or cancelled policy takes no new
  claims, however recent the incident.
- Settlements accumulate against the payout and may never pass
  it; the settlement that reaches the payout exactly settles
  the claim in the same transaction. Rejection needs a recorded
  reason and an explicit date, so a refused claim is auditable.
- Policies, claims, and settlements move money and name
  incidents: every register and action needs a manager. The
  catalogue and payout quote are viewer-safe and name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.insurance_domain import CLAIM_SPEC as CLAIM_SPEC
from rinkline.insurance_domain import COVERS as COVERS
from rinkline.insurance_domain import POLICY_SPEC as POLICY_SPEC
from rinkline.insurance_domain import REPORT_WINDOW_DAYS as REPORT_WINDOW_DAYS
from rinkline.insurance_domain import SETTLEMENT_SPEC as SETTLEMENT_SPEC
from rinkline.insurance_domain import SPECS as SPECS
from rinkline.insurance_domain import payout_cents as payout_cents
from rinkline.insurance_services import insurance_summary as insurance_summary
from rinkline.insurance_services import policy_position as policy_position
from rinkline.insurance_services import quote_payout as quote_payout
from rinkline.insurance_services import report_claim as report_claim
from rinkline.insurance_services import settle_claim as settle_claim

# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    covers=COVERS,
    report_window_days=REPORT_WINDOW_DAYS,
)
quote = commands.calculator(
    quote_payout, "claimed_cents:int", "excess_cents:int", "limit_cents:int"
)
list_policies = commands.lister(
    "insurance_policies", order="starts_at", filters=("cover", "status")
)
add_policy = commands.creator(
    "insurance_policies",
    (
        "insurer",
        "cover",
        "policy_number",
        "excess_cents",
        "limit_cents",
        "premium_cents",
        "starts_at",
        "ends_at",
    ),
)
lapse = commands.transitioner("insurance_policies", "lapsed")
report = commands.delegate(
    report_claim,
    "policy_id:int",
    "incident_ref",
    "occurred_at:datestr",
    "reported_at:datestr",
    "claimed_cents:int",
)
list_claims = commands.lister(
    "insurance_claims", order="reported_at", filters=("status",), int_filters=("policy_id",)
)
assess = commands.transitioner("insurance_claims", "assessing")
reject = commands.dated_transitioner(
    "insurance_claims", "rejected", extra_keys=("rejection_reason",)
)
settle = commands.delegate(settle_claim, "claim_id:int", "settled_at:datestr", "amount_cents:int")
list_settlements = commands.lister(
    "claim_settlements", order="settled_at", filters=("status",), int_filters=("claim_id",)
)
position = commands.delegate(policy_position, "policy_id:int")
summary = commands.delegate(insurance_summary, "window")

COMMANDS = commands.registry(
    "insurance",
    ("catalogue", "Covers and report window.", catalogue),
    ("quote", "Payout by claim, excess, limit.", quote),
    ("policies", "Policy register (manager).", list_policies),
    ("policy-add", "Add a policy (manager).", add_policy),
    ("lapse", "Lapse a policy (manager).", lapse),
    ("report", "Report a claim (manager).", report),
    ("claims", "Claim register (manager).", list_claims),
    ("assess", "Move a claim to assessing (manager).", assess),
    ("reject", "Reject a claim with reason (manager).", reject),
    ("settle", "Settle part of a payout (manager).", settle),
    ("settlements", "Settlement register (manager).", list_settlements),
    ("position", "Policy claim position (manager).", position),
    ("summary", "Insurance summary over a window (manager).", summary),
)
