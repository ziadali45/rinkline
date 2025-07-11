"""Cut-resistant guards: neck, wrist, and sock protection on loan.

Rules unique to this slice:
- A guard is rated by cut level 1-5. Neck guards below level 3
  never go on the ice, and a youth player (under-16 squads) needs
  level 4 or better on the neck; wrists and socks need level 2.
  The check runs inside the issuing transaction, not at the desk.
- Any inspection that finds a cut, or abrasion over 20 percent of
  the weave, quarantines the guard in the same transaction. Only
  a clean re-inspection returns it to stock; a quarantined guard
  cannot be issued, however short the bench is.
- Issues name the player, so the issue register is manager-only;
  the catalogue and guard stock list are viewer-safe. Replacement
  orders carry exact cents and stay manager work.
- Dates are explicit operator stamps throughout; overdue is
  judged against a stated ``--at``, never the wall clock.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.neck_guards_services import (
    AGE_GROUPS,
    GUARD_KINDS,
    GUARD_SIZES,
    GUARD_SPEC,
    INSPECTION_SPEC,
    ISSUE_SPEC,
    LOST_CHARGE_CENTS,
    MAX_ABRASION_PCT,
    MIN_LIMB_LEVEL,
    MIN_NECK_LEVEL,
    MIN_YOUTH_NECK_LEVEL,
    ORDER_SPEC,
    SPECS,
    guard_summary,
    inspect_guard,
    inspection_passes,
    issue_guard,
    mark_lost,
    order_replacement,
    overdue_days,
    receive_replacement,
    register_guard,
    required_level,
    return_guard,
)

__all__ = (
    "AGE_GROUPS",
    "COMMANDS",
    "GUARD_KINDS",
    "GUARD_SIZES",
    "GUARD_SPEC",
    "INSPECTION_SPEC",
    "ISSUE_SPEC",
    "LOST_CHARGE_CENTS",
    "MAX_ABRASION_PCT",
    "MIN_LIMB_LEVEL",
    "MIN_NECK_LEVEL",
    "MIN_YOUTH_NECK_LEVEL",
    "ORDER_SPEC",
    "SPECS",
    "catalogue",
    "guard_summary",
    "inspect",
    "inspect_guard",
    "inspection_passes",
    "issue",
    "issue_guard",
    "list_guards",
    "list_issues",
    "lost",
    "mark_lost",
    "order",
    "order_replacement",
    "overdue_days",
    "receive",
    "receive_replacement",
    "register",
    "register_guard",
    "required_level",
    "retire",
    "return_cmd",
    "return_guard",
    "summary",
)

# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    guard_kinds=GUARD_KINDS,
    guard_sizes=GUARD_SIZES,
    age_groups=AGE_GROUPS,
    min_neck_level=MIN_NECK_LEVEL,
    min_youth_neck_level=MIN_YOUTH_NECK_LEVEL,
    max_abrasion_pct=MAX_ABRASION_PCT,
    lost_charge_cents=LOST_CHARGE_CENTS,
)
list_guards = commands.lister("neck_guards", order="code", filters=("kind", "status"))
list_issues = commands.lister(
    "neck_guard_issues", order="issued_at", filters=("status", "team"), int_filters=("guard_id",)
)
register = commands.delegate(
    register_guard, "code", "kind", "size", "cut_level:int", "bought_cents:int"
)
issue = commands.delegate(
    issue_guard, "guard_id:int", "player_name", "team", "age_group", "issued_at", "due_at"
)
return_cmd = commands.delegate(return_guard, "id:int", "returned_at")
lost = commands.delegate(mark_lost, "id:int", "at")
inspect = commands.delegate(
    inspect_guard,
    "guard_id:int",
    "inspected_at",
    "inspector_name",
    "cut_found:flag",
    "abrasion_pct:int",
)
order = commands.delegate(
    order_replacement, "guard_id:int", "ordered_at", "supplier", "cost_cents:int"
)
receive = commands.delegate(receive_replacement, "id:int", "received_at")
retire = commands.dated_transitioner("neck_guards", "retired")
summary = commands.delegate(guard_summary, "window")

COMMANDS = commands.registry(
    "neckguards",
    ("catalogue", "Guard kinds, sizes, and cut levels.", catalogue),
    ("guards", "Cut-resistant guard stock.", list_guards),
    ("register", "Register a guard (manager).", register),
    ("issue", "Issue a guard to a player.", issue),
    ("issues", "Guard issue register (names, manager).", list_issues),
    ("return", "Take an issued guard back.", return_cmd),
    ("lost", "Write an issued guard off (manager).", lost),
    ("inspect", "Inspect a guard's weave and cuts.", inspect),
    ("order", "Order a replacement guard (manager).", order),
    ("receive", "Receive a replacement guard.", receive),
    ("retire", "Retire a guard (manager).", retire),
    ("summary", "Neck guard summary (manager).", summary),
)
