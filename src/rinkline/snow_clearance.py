"""Snow clearance contracts: keeping the car park passable.

Rules unique to this slice:
- A contract covers named zones (car park, access road, fire
  lane, footpaths) for a season window at a per-visit rate in
  exact cents, with a trigger depth in whole millimetres: the
  contractor attends when measured snow reaches the trigger,
  not when somebody feels nervous looking out of the window.
- Each visit is logged with the measured depth before clearing,
  the zones actually cleared, and start and finish stamps. A
  visit under the trigger depth is recorded as a precautionary
  attendance and paid at half rate, floored, so calling the
  contractor out early is a priced decision, not a free one.
- The fire lane is never optional: a visit that leaves the fire
  lane uncleared is flagged incomplete and paid nothing until a
  follow-up visit clears it, because a blocked fire lane is the
  one failure this contract exists to prevent.
- Salt and grit spread are logged in whole kilograms per visit
  against a season allowance in the contract; spreading past
  the allowance needs a manager-approved top-up row first, so
  the salt bill cannot quietly double in a hard February.
- Response time is measured from the call stamp to arrival:
  inside the contracted minutes is on time, past it earns a
  service credit of ten percent of the visit rate, floored,
  deducted in the position rather than argued on the invoice.
- Season invoicing totals visits by kind, credits, and salt
  against allowance. The contract closes only after its season
  window, with no incomplete visit outstanding.
- Contractor contacts and money are sensitive: contracts,
  visits with costs, top-ups, and the summary need a manager;
  the zone catalogue stays viewer-safe.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.snow_clearance_services import (
    CONTRACT_SPEC,
    CONTRACT_STATUSES,
    LATE_CREDIT_BASIS_POINTS,
    MANDATORY_ZONE,
    MAX_DEPTH_MM,
    MAX_RESPONSE_MINUTES,
    MAX_TRIGGER_MM,
    MIN_TRIGGER_MM,
    PAYMENT_SPEC,
    PRECAUTIONARY_BASIS_POINTS,
    SPECS,
    TOPUP_SPEC,
    VISIT_KINDS,
    VISIT_SPEC,
    ZONES,
    approve_salt_topup,
    close_contract,
    complete_visit,
    contract_position,
    late_credit_cents,
    log_visit,
    parse_zones,
    pay_contract,
    response_minutes,
    salt_allowance_kg,
    salt_used_kg,
    snow_summary,
    visit_payable_cents,
    visit_rate_cents,
)

__all__ = (
    "COMMANDS",
    "CONTRACT_SPEC",
    "CONTRACT_STATUSES",
    "LATE_CREDIT_BASIS_POINTS",
    "MANDATORY_ZONE",
    "MAX_DEPTH_MM",
    "MAX_RESPONSE_MINUTES",
    "MAX_TRIGGER_MM",
    "MIN_TRIGGER_MM",
    "PAYMENT_SPEC",
    "PRECAUTIONARY_BASIS_POINTS",
    "SPECS",
    "TOPUP_SPEC",
    "VISIT_KINDS",
    "VISIT_SPEC",
    "ZONES",
    "approve_salt_topup",
    "cancel",
    "catalogue",
    "close",
    "close_contract",
    "complete",
    "complete_visit",
    "contract_position",
    "create",
    "late_credit_cents",
    "list_contracts",
    "list_visits",
    "log_visit",
    "parse_zones",
    "pay",
    "pay_contract",
    "position",
    "response_minutes",
    "salt_allowance_kg",
    "salt_used_kg",
    "snow_summary",
    "summary",
    "topup",
    "visit",
    "visit_payable_cents",
    "visit_rate_cents",
)

# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    zones=ZONES,
    mandatory_zone=MANDATORY_ZONE,
    trigger_mm_range=(MIN_TRIGGER_MM, MAX_TRIGGER_MM),
    precautionary_basis_points=PRECAUTIONARY_BASIS_POINTS,
    late_credit_basis_points=LATE_CREDIT_BASIS_POINTS,
)
list_contracts = commands.lister("snow_contracts", order="season_starts_at", filters=("status",))
create = commands.creator(
    "snow_contracts",
    (
        "contractor_name",
        "contractor_email",
        "zones",
        "season_starts_at",
        "season_ends_at",
        "trigger_mm",
        "visit_rate_cents",
        "response_minutes",
        "salt_allowance_kg",
    ),
)
visit = commands.delegate(
    log_visit,
    "contract_id:int",
    "called_at",
    "arrived_at",
    "finished_at",
    "depth_mm:int",
    "zones_cleared",
    "salt_kg:int",
)
list_visits = commands.lister(
    "snow_visits", order="called_at", filters=("kind", "status"), int_filters=("contract_id",)
)
complete = commands.delegate(complete_visit, "id:int", "zones_cleared")
topup = commands.delegate(
    approve_salt_topup, "contract_id:int", "extra_kg:int", "approved_at", "@actor"
)
position = commands.delegate(contract_position, "id:int")
pay = commands.delegate(pay_contract, "id:int", "amount_cents:int", "paid_at", "@actor")
close = commands.delegate(close_contract, "id:int", "at")
cancel = commands.transitioner("snow_contracts", "cancelled")
summary = commands.delegate(snow_summary, "window")

COMMANDS = commands.registry(
    "snow",
    ("catalogue", "Snow clearance zones and trigger rules.", catalogue),
    ("contracts", "Clearance contracts (manager).", list_contracts),
    ("create", "Sign a clearance contract (manager).", create),
    ("visit", "Log a clearance visit (manager).", visit),
    ("visits", "Clearance visits (manager).", list_visits),
    ("complete-visit", "Complete a visit; fire lane cleared (manager).", complete),
    ("salt-topup", "Approve extra salt allowance (manager).", topup),
    ("position", "One contract's position (manager).", position),
    ("pay", "Pay the contractor (manager).", pay),
    ("close", "Close a finished season (manager).", close),
    ("cancel", "Cancel a contract (manager).", cancel),
    ("summary", "Snow clearance summary (manager).", summary),
)
