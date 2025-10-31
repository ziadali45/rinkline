"""Turnstiles: entry counts reconciled against admissions sold.

Rules unique to this slice:
- Counters only move forward. A reading below the previous
  reading for a lane is refused as a counter fault or reset
  without record; resets are explicit events with a reason and
  the authenticated actor stamped by the server, never typed.
- Entries for a period are the counter delta, never a typed
  total. Reconciliation compares that delta with admissions the
  operator supplies for the same window and reports the exact
  variance; variance past the tolerance is flagged, not rounded.
- A lane in free-exit mode counts exits separately, and occupancy
  is entries minus exits, never below zero: a negative computed
  occupancy means a counting fault and is reported as such.
- Tailgating alarms are recorded with the lane and explicit
  time; three alarms in a session window flag the lane for
  staffing review in the summary.
- Lane closures are planned windows with a reason: a counter
  reading inside a closure window for that lane is refused,
  because a closed lane that counts people is either a fault
  or people climbing it, and either way it is not data. Closures
  for one lane may not overlap each other.
- Throughput is exact: counted entries per lane over the window
  divided by whole window hours, so a lane doing twice the work
  of its neighbour is visible before it wears out.
- The service functions take a store and typed values; the CLI
  handlers only parse and delegate. Counter and closure checks
  run inside the creating transaction.
- Lane locations are viewer-safe. Readings need an operator;
  lanes, closures, resets, and reconciliation need a manager.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.turnstiles_domain import ALARM_FLAG_COUNT as ALARM_FLAG_COUNT
from rinkline.turnstiles_domain import ALARM_KINDS as ALARM_KINDS
from rinkline.turnstiles_domain import ALARM_SPEC as ALARM_SPEC
from rinkline.turnstiles_domain import CLOSURE_REASONS as CLOSURE_REASONS
from rinkline.turnstiles_domain import CLOSURE_SPEC as CLOSURE_SPEC
from rinkline.turnstiles_domain import LANE_KINDS as LANE_KINDS
from rinkline.turnstiles_domain import LANE_SPEC as LANE_SPEC
from rinkline.turnstiles_domain import READING_SPEC as READING_SPEC
from rinkline.turnstiles_domain import RESET_SPEC as RESET_SPEC
from rinkline.turnstiles_domain import SPECS as SPECS
from rinkline.turnstiles_domain import VARIANCE_TOLERANCE_PCT as VARIANCE_TOLERANCE_PCT
from rinkline.turnstiles_domain import occupancy as occupancy
from rinkline.turnstiles_domain import throughput_per_hour as throughput_per_hour
from rinkline.turnstiles_domain import variance_pct as variance_pct
from rinkline.turnstiles_services import counter_delta as counter_delta
from rinkline.turnstiles_services import lane_summary as lane_summary
from rinkline.turnstiles_services import reconcile as reconcile
from rinkline.turnstiles_services import reconcile_counts as reconcile_counts
from rinkline.turnstiles_services import record_reset as record_reset
from rinkline.turnstiles_services import reset as reset
from rinkline.turnstiles_services import summary as summary

# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    lane_kinds=LANE_KINDS,
    alarm_kinds=ALARM_KINDS,
    closure_reasons=CLOSURE_REASONS,
    variance_tolerance_pct=VARIANCE_TOLERANCE_PCT,
)
add_lane = commands.creator("turnstile_lanes", ("code", "location", "kind"))
list_lanes = commands.lister("turnstile_lanes", order="code", filters=("status",))
record_reading = commands.creator(
    "turnstile_readings", ("lane_id", "recorded_at", "counter", "direction")
)
record_alarm = commands.creator("turnstile_alarms", ("lane_id", "alarmed_at", "kind"))
add_closure = commands.creator(
    "turnstile_closures", ("lane_id", "starts_at", "ends_at", "reason", "note")
)
list_closures = commands.lister(
    "turnstile_closures", order="starts_at", filters=("status",), int_filters=("lane_id",)
)
cancel_closure = commands.dated_transitioner("turnstile_closures", "cancelled")


COMMANDS = commands.registry(
    "turnstiles",
    ("catalogue", "Lane kinds and tolerance.", catalogue),
    ("lanes", "List lanes.", list_lanes),
    ("lane-add", "Add a lane (manager).", add_lane),
    ("record", "Record a counter reading.", record_reading),
    ("alarm", "Record a lane alarm.", record_alarm),
    ("closure-add", "Plan a lane closure (manager).", add_closure),
    ("closures", "List lane closures (manager).", list_closures),
    ("closure-cancel", "Cancel a lane closure (manager).", cancel_closure),
    ("reset", "Record a counter reset (manager).", reset),
    ("reconcile", "Reconcile counts (manager).", reconcile),
    ("summary", "Turnstile summary (manager).", summary),
)
