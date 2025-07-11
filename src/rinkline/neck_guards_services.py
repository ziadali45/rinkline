"""Service layer for neck_guards: specs, pure rules, and domain logic.

Split from ``neck_guards`` (cut-resistant guards: neck, wrist, and sock protection on loan) so the
declarative and transactional half reads separately from the CLI
wiring; ``neck_guards`` re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import recorded_spec, specs_of

GUARD_KINDS = ("neck", "wrist", "sock", "glove_liner")
GUARD_SIZES = ("youth", "adult_s", "adult_m", "adult_l", "adult_xl")
AGE_GROUPS = ("youth", "adult")
MIN_NECK_LEVEL = 3
MIN_YOUTH_NECK_LEVEL = 4
MIN_LIMB_LEVEL = 2
MAX_ABRASION_PCT = 20
LOST_CHARGE_CENTS = 4_500


def required_level(kind: str, age_group: str) -> int:
    """Minimum cut level a guard of this kind needs for a player."""
    if kind not in GUARD_KINDS:
        raise ValidationError(f"kind must be one of {', '.join(GUARD_KINDS)}: {kind!r}")
    if age_group not in AGE_GROUPS:
        raise ValidationError(f"age_group must be one of {', '.join(AGE_GROUPS)}: {age_group!r}")
    if kind == "neck":
        return MIN_YOUTH_NECK_LEVEL if age_group == "youth" else MIN_NECK_LEVEL
    return MIN_LIMB_LEVEL


def inspection_passes(cut_found: bool, abrasion_pct: int) -> bool:
    """A guard passes only uncut and inside the abrasion ceiling."""
    if not 0 <= abrasion_pct <= 100:
        raise ValidationError(f"abrasion_pct must be 0-100: {abrasion_pct}")
    return not cut_found and abrasion_pct <= MAX_ABRASION_PCT


def overdue_days(due_at: str, at: str) -> int:
    """Whole days an issue is past due at the stated moment."""
    due = parse_ts(due_at, "due_at")
    judged = parse_ts(at, "at")
    if judged <= due:
        return 0
    return (judged - due).days


GUARD_SPEC = spec(
    "neck_guards",
    code=text(max_length=20),
    kind=text(choices=GUARD_KINDS),
    size=text(choices=GUARD_SIZES),
    cut_level=count(minimum=1, maximum=5),
    bought_cents=money(),
    status=status("in_stock", ("in_stock", "issued", "quarantined", "retired")),
    unique=("code",),
    transitions={
        "in_stock": ("issued", "quarantined", "retired"),
        "issued": ("in_stock", "quarantined", "retired"),
        "quarantined": ("in_stock", "retired"),
    },
)

ISSUE_SPEC = spec(
    "neck_guard_issues",
    guard_id=ref(),
    player_name=text(max_length=80),
    team=text(max_length=40),
    age_group=text(choices=AGE_GROUPS),
    issued_at=stamp(),
    due_at=stamp(),
    returned_at=stamp(required=False),
    charge_cents=money(default=0),
    status=status("out", ("out", "returned", "lost")),
    transitions={"out": ("returned", "lost")},
)

INSPECTION_SPEC = recorded_spec(
    "neck_guard_inspections",
    guard_id=ref(),
    inspected_at=stamp(),
    inspector_name=text(max_length=80),
    cut_found=flag(),
    abrasion_pct=count(maximum=100),
    passed=count(maximum=1, default=0),
)

ORDER_SPEC = spec(
    "neck_guard_orders",
    guard_id=ref(),
    ordered_at=stamp(),
    supplier=text(max_length=80),
    cost_cents=money(),
    received_at=stamp(required=False),
    status=status("ordered", ("ordered", "received", "cancelled")),
    transitions={"ordered": ("received", "cancelled")},
)

SPECS = specs_of(GUARD_SPEC, ISSUE_SPEC, INSPECTION_SPEC, ORDER_SPEC)


# -- service layer ---------------------------------------------------
def register_guard(
    store: Store, code: str, kind: str, size: str, cut_level: int, bought_cents: int
) -> Record:
    """Register a guard; a neck guard under level 3 is refused."""
    if kind == "neck" and cut_level < MIN_NECK_LEVEL:
        raise ValidationError(f"neck guards need cut level {MIN_NECK_LEVEL}+, got {cut_level}")
    return store.add(
        "neck_guards",
        code=code,
        kind=kind,
        size=size,
        cut_level=cut_level,
        bought_cents=bought_cents,
    )


def issue_guard(
    store: Store,
    guard_id: int,
    player_name: str,
    team: str,
    age_group: str,
    issued_at: str,
    due_at: str,
) -> Record:
    """Issue one guard, level-checked for the player's age group."""
    issued = parse_ts(issued_at, "issued_at")
    due = parse_ts(due_at, "due_at")
    if due <= issued:
        raise ValidationError("due_at must sit after issued_at")
    with store.transaction():
        guard = store.get_in("neck_guards", guard_id, ("in_stock",), "neck guard")
        needed = required_level(str(guard["kind"]), age_group)
        if int(guard["cut_level"]) < needed:
            raise ConflictError(
                f"{guard['kind']} guard level {guard['cut_level']} is under the "
                f"level {needed} a {age_group} player needs"
            )
        entry = store.add(
            "neck_guard_issues",
            guard_id=guard_id,
            player_name=player_name,
            team=team,
            age_group=age_group,
            issued_at=issued_at,
            due_at=due_at,
        )
        store.transition("neck_guards", guard_id, "issued")
    entry["cut_level"] = guard["cut_level"]
    return entry


def return_guard(store: Store, issue_id: int, returned_at: str) -> Record:
    """Take a guard back; late returns name their overdue days."""
    parse_ts(returned_at, "returned_at")
    with store.transaction():
        issue = store.get_in("neck_guard_issues", issue_id, ("out",), "guard issue")
        entry = store.transition(
            "neck_guard_issues", issue_id, "returned", {"returned_at": returned_at}
        )
        store.transition("neck_guards", int(issue["guard_id"]), "in_stock")
    entry["overdue_days"] = overdue_days(str(issue["due_at"]), returned_at)
    return entry


def mark_lost(store: Store, issue_id: int, at: str) -> Record:
    """Write an issued guard off at the flat lost charge."""
    parse_ts(at, "at")
    with store.transaction():
        issue = store.get_in("neck_guard_issues", issue_id, ("out",), "guard issue")
        entry = store.transition(
            "neck_guard_issues",
            issue_id,
            "lost",
            {"returned_at": at, "charge_cents": LOST_CHARGE_CENTS},
        )
        store.transition("neck_guards", int(issue["guard_id"]), "retired")
    return entry


def inspect_guard(
    store: Store,
    guard_id: int,
    inspected_at: str,
    inspector_name: str,
    cut_found: bool,
    abrasion_pct: int,
) -> Record:
    """Inspect weave and cuts; failure quarantines at once."""
    parse_ts(inspected_at, "inspected_at")
    passed = inspection_passes(cut_found, abrasion_pct)
    with store.transaction():
        guard = store.get_in(
            "neck_guards", guard_id, ("in_stock", "issued", "quarantined"), "neck guard"
        )
        entry = store.add(
            "neck_guard_inspections",
            guard_id=guard_id,
            inspected_at=inspected_at,
            inspector_name=inspector_name,
            cut_found=1 if cut_found else 0,
            abrasion_pct=abrasion_pct,
            passed=1 if passed else 0,
        )
        if not passed and guard["status"] != "quarantined":
            store.transition("neck_guards", guard_id, "quarantined")
        if passed and guard["status"] == "quarantined":
            store.transition("neck_guards", guard_id, "in_stock")
    entry["guard_status"] = store.get("neck_guards", guard_id)["status"]
    return entry


def order_replacement(
    store: Store, guard_id: int, ordered_at: str, supplier: str, cost_cents: int
) -> Record:
    """Order a replacement for a quarantined or retired guard."""
    parse_ts(ordered_at, "ordered_at")
    with store.transaction():
        store.get_in("neck_guards", guard_id, ("quarantined", "retired"), "neck guard")
        return store.add(
            "neck_guard_orders",
            guard_id=guard_id,
            ordered_at=ordered_at,
            supplier=supplier,
            cost_cents=cost_cents,
        )


def receive_replacement(store: Store, order_id: int, received_at: str) -> Record:
    """Receive a replacement; the old guard retires for good."""
    parse_ts(received_at, "received_at")
    with store.transaction():
        order = store.get_in("neck_guard_orders", order_id, ("ordered",), "guard order")
        if parse_ts(received_at, "received_at") < parse_ts(str(order["ordered_at"])):
            raise ValidationError("received_at cannot sit before ordered_at")
        entry = store.transition(
            "neck_guard_orders", order_id, "received", {"received_at": received_at}
        )
        guard = store.get("neck_guards", int(order["guard_id"]))
        if guard["status"] != "retired":
            store.transition("neck_guards", int(order["guard_id"]), "retired")
    return entry


def guard_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Issues, losses, inspection failures, and order money."""
    w = store.window(start, end)
    return {
        "issues": w.count("neck_guard_issues", "issued_at"),
        "returned": w.count("neck_guard_issues", "issued_at", status="returned"),
        "lost": w.count("neck_guard_issues", "issued_at", status="lost"),
        "lost_charge_cents": w.total("neck_guard_issues", "charge_cents", "issued_at"),
        "inspections": w.count("neck_guard_inspections", "inspected_at"),
        "inspections_failed": w.count("neck_guard_inspections", "inspected_at", passed=0),
        "orders": w.count("neck_guard_orders", "ordered_at"),
        "order_cost_cents": w.total("neck_guard_orders", "cost_cents", "ordered_at"),
        "guards_by_kind": w.groups("neck_guards", "kind", GUARD_KINDS),
        "guards_by_status": w.groups(
            "neck_guards", "status", ("in_stock", "issued", "quarantined", "retired")
        ),
    }
