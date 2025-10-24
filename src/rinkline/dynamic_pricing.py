"""Dynamic session pricing: rules, quotes, and price locks.

Rules unique to this slice:
- A pricing rule prices one session kind from a base in exact
  cents. Adjustments apply in a fixed order — peak multiplier,
  then occupancy uplift, then early-bird discount — each step
  rounded half-up to the cent in integer basis points, and the
  result is clamped between the rule's floor and cap. The same
  inputs always quote the same price; there is no typed price.
- Peak means a weekend session or a weekday start from 17:00 to
  21:00 UTC. Occupancy uplift only bites once occupancy reaches
  the rule's threshold; one basis point under it quotes flat.
- Early-bird needs whole days between quote and session at or
  past the rule's window; quoting after the session starts is
  refused outright.
- A price lock freezes a quoted price for a named customer for
  at most 72 hours and never past the session start. Redeeming
  after expiry is refused; expiring is an explicit sweep at an
  operator-supplied stamp, never a background guess.
- Rules retire, never delete, so old quotes stay explainable.
  Customer names and emails on locks are sensitive: the lock
  list and summary need a manager; the rule list is viewer-safe.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.dynamic_pricing_domain import LOCK_SPEC as LOCK_SPEC
from rinkline.dynamic_pricing_domain import LOCK_STATUSES as LOCK_STATUSES
from rinkline.dynamic_pricing_domain import MAX_LOCK_HOURS as MAX_LOCK_HOURS
from rinkline.dynamic_pricing_domain import PEAK_END_HOUR as PEAK_END_HOUR
from rinkline.dynamic_pricing_domain import PEAK_START_HOUR as PEAK_START_HOUR
from rinkline.dynamic_pricing_domain import QUOTE_SPEC as QUOTE_SPEC
from rinkline.dynamic_pricing_domain import RULE_SPEC as RULE_SPEC
from rinkline.dynamic_pricing_domain import SESSION_KINDS as SESSION_KINDS
from rinkline.dynamic_pricing_domain import SPECS as SPECS
from rinkline.dynamic_pricing_domain import is_peak as is_peak
from rinkline.dynamic_pricing_domain import quote_price as quote_price
from rinkline.dynamic_pricing_services import add_rule as add_rule
from rinkline.dynamic_pricing_services import expire_locks as expire_locks
from rinkline.dynamic_pricing_services import lock_price as lock_price
from rinkline.dynamic_pricing_services import pricing_summary as pricing_summary
from rinkline.dynamic_pricing_services import quote_session as quote_session
from rinkline.dynamic_pricing_services import redeem_lock as redeem_lock

# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    session_kinds=SESSION_KINDS,
    peak_start_hour=PEAK_START_HOUR,
    peak_end_hour=PEAK_END_HOUR,
    max_lock_hours=MAX_LOCK_HOURS,
)
list_rules = commands.lister("pricing_rules", order="name", filters=("session_kind", "status"))
add = commands.delegate(
    add_rule,
    "name",
    "session_kind",
    "base_cents:int",
    "cap_cents:int",
    "peak_multiplier_bps:int",
    "occupancy_threshold_bps:int",
    "occupancy_uplift_bps:int",
    "early_bird_discount_bps:int",
    "early_bird_days:int",
    "floor_cents:int",
)
retire = commands.dated_transitioner("pricing_rules", "retired")
quote = commands.delegate(
    quote_session, "rule_id:int", "session_at", "quoted_at", "occupancy_bps:int", "@actor"
)
list_locks = commands.lister("price_locks", order="expires_at", filters=("status",))
lock = commands.delegate(
    lock_price,
    "rule_id:int",
    "customer_name",
    "customer_email",
    "session_at",
    "locked_at",
    "occupancy_bps:int",
)
redeem = commands.delegate(redeem_lock, "lock_id:int", "at")
expire = commands.delegate(expire_locks, "at")
summary = commands.delegate(pricing_summary, "window")

COMMANDS = commands.registry(
    "pricing",
    ("catalogue", "Session kinds and peak hours.", catalogue),
    ("rules", "Pricing rules.", list_rules),
    ("add-rule", "Add a pricing rule (manager).", add),
    ("retire-rule", "Retire a pricing rule (manager).", retire),
    ("quote", "Quote a session price.", quote),
    ("locks", "Price locks (manager).", list_locks),
    ("lock", "Lock a quoted price for a customer.", lock),
    ("redeem", "Redeem a price lock.", redeem),
    ("expire-locks", "Expire lapsed price locks.", expire),
    ("summary", "Pricing summary (manager).", summary),
)
