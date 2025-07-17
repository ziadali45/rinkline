"""Team kit laundry: weighed loads, hygiene wash, lost-item claims.

Rules unique to this slice:
- A load is weighed in whole grams and priced from the contract
  rate per kilogram, rounded up to the cent with a minimum fee,
  so a damp bag of socks never bills as a full team strip and a
  full strip never bills as socks. Detergent is dosed in grams
  from the soil level in basis points of the load weight.
- Hygiene is a temperature, not a promise: a load whose wash
  temperature sits under the contract minimum is refused inside
  the creating transaction, because kit washed cold and returned
  warm-looking is how a dressing room shares one infection.
- The turnaround promise is received-at plus the contract hours.
  Collecting late earns an exact basis-point credit against the
  fee, recorded on the load, so lateness costs the laundry and
  not the team that has a match in the morning.
- A machine runs one load at a time: a cycle that overlaps
  another cycle on the same machine is refused, and its water
  use is recorded in whole litres against the load it washed.
- Lost or damaged items are claimed within fourteen days of
  collection and settled at or under the claimed amount; a
  claim settled in full closes, a part settlement stays open
  with the remainder stated in exact cents.
- Team contacts and claim money are sensitive: contracts,
  claims, positions, and the summary need a manager. Receiving,
  washing, cycling, and collecting are operator work; the
  catalogue and the fee quote are viewer-safe and name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.kit_laundry_services import (
    CLAIM_KINDS,
    CLAIM_SPEC,
    CLAIM_WINDOW_DAYS,
    CONTRACT_SPEC,
    CYCLE_SPEC,
    DOSE_BASIS_POINTS,
    LATE_CREDIT_BASIS_POINTS,
    LOAD_SPEC,
    LOAD_STATUSES,
    MAX_ITEMS_PER_LOAD,
    MAX_LOAD_GRAMS,
    MIN_ITEM_GRAMS,
    MINIMUM_FEE_CENTS,
    SOIL_LEVELS,
    SPECS,
    collect_load,
    contract_position,
    detergent_grams,
    grams_from_kg,
    late_credit_cents,
    laundry_summary,
    load_fee_cents,
    overdue_loads,
    quote_load,
    receive_load,
    run_cycle,
    settle_claim,
    team_load_history,
)

__all__ = (
    "CLAIM_KINDS",
    "CLAIM_SPEC",
    "CLAIM_WINDOW_DAYS",
    "COMMANDS",
    "CONTRACT_SPEC",
    "CYCLE_SPEC",
    "DOSE_BASIS_POINTS",
    "LATE_CREDIT_BASIS_POINTS",
    "LOAD_SPEC",
    "LOAD_STATUSES",
    "MAX_ITEMS_PER_LOAD",
    "MAX_LOAD_GRAMS",
    "MINIMUM_FEE_CENTS",
    "MIN_ITEM_GRAMS",
    "SOIL_LEVELS",
    "SPECS",
    "add_claim",
    "add_contract",
    "catalogue",
    "claim_settle",
    "collect",
    "collect_load",
    "contract_position",
    "cycle",
    "detergent_grams",
    "dry_load",
    "grams_from_kg",
    "history",
    "late_credit_cents",
    "laundry_summary",
    "list_claims",
    "list_contracts",
    "list_loads",
    "load_fee_cents",
    "overdue",
    "overdue_loads",
    "pause_contract",
    "position",
    "quote",
    "quote_load",
    "ready_load",
    "receive",
    "receive_load",
    "run_cycle",
    "settle_claim",
    "summary",
    "team_load_history",
)

# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    soil_levels=SOIL_LEVELS,
    claim_kinds=CLAIM_KINDS,
    max_load_grams=MAX_LOAD_GRAMS,
    claim_window_days=CLAIM_WINDOW_DAYS,
)
quote = commands.calculator(quote_load, "price_per_kg_cents:int", "weight_grams:int", "soil_level")
list_contracts = commands.lister("laundry_contracts", order="team_name", filters=("status",))
add_contract = commands.creator(
    "laundry_contracts",
    (
        "team_name",
        "contact_email",
        "price_per_kg_cents",
        "turnaround_hours",
        "hygiene_temp_c",
        "starts_at",
        "ends_at",
    ),
)
pause_contract = commands.transitioner("laundry_contracts", "paused")
receive = commands.delegate(
    receive_load,
    "contract_id:int",
    "received_at:datestr",
    "weight_grams:int",
    "item_count:int",
    "soil_level",
    "wash_temp_c:int",
)
list_loads = commands.lister(
    "laundry_loads", order="due_at", filters=("status",), int_filters=("contract_id",)
)
dry_load = commands.transitioner("laundry_loads", "dried")
ready_load = commands.transitioner("laundry_loads", "ready")
cycle = commands.delegate(
    run_cycle,
    "load_id:int",
    "machine_label",
    "started_at:datestr",
    "finished_at:datestr",
    "water_litres:int",
)
collect = commands.delegate(collect_load, "id:int", "collected_at:datestr")
add_claim = commands.creator(
    "laundry_claims", ("load_id", "item_label", "kind", "claimed_cents", "reported_at")
)
list_claims = commands.lister(
    "laundry_claims", order="reported_at", filters=("kind", "status"), int_filters=("load_id",)
)
claim_settle = commands.delegate(settle_claim, "id:int", "amount_cents:int")
overdue = commands.delegate(overdue_loads, "at:date")
position = commands.delegate(contract_position, "contract_id:int")
history = commands.delegate(team_load_history, "contract_id:int", "window")
summary = commands.delegate(laundry_summary, "window")

COMMANDS = commands.registry(
    "kitlaundry",
    ("catalogue", "Soil levels, claim kinds, limits.", catalogue),
    ("quote", "Fee and detergent for a weighed load.", quote),
    ("contracts", "Laundry contracts (manager).", list_contracts),
    ("contract-add", "Add a laundry contract (manager).", add_contract),
    ("contract-pause", "Pause a laundry contract (manager).", pause_contract),
    ("load-receive", "Receive a weighed load.", receive),
    ("loads", "Load register (manager).", list_loads),
    ("load-dry", "Mark a washing load dried.", dry_load),
    ("load-ready", "Mark a dried load ready.", ready_load),
    ("cycle", "Record a machine cycle.", cycle),
    ("collect", "Collect a ready load; late credit applies.", collect),
    ("claim-add", "Claim a lost or damaged item (manager).", add_claim),
    ("claims", "Claim register (manager).", list_claims),
    ("claim-settle", "Settle a claim in part or full (manager).", claim_settle),
    ("overdue", "Loads past turnaround at a date (manager).", overdue),
    ("position", "Contract load and claim position (manager).", position),
    ("history", "One contract's loads in a window (manager).", history),
    ("summary", "Laundry summary over a window (manager).", summary),
)
