"""Service layer for pucks: transactional logic.

Constants, pure rules, validators, and specs live in
``pucks_domain``; this module keeps the functions that read
and write through the store.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError
from rinkline.pucks_domain import (
    CULL_REASONS,
    FREEZER_MAX_TENTHS_C,
    FREEZER_MIN_TENTHS_C,
    MAX_REFREEZE_CYCLES,
    PUCK_KINDS,
    freeze_ready_at,
    freezer_ok,
    shortfall_cents,
)
from rinkline.store import Record, Store


# -- service layer ---------------------------------------------------
def buy_batch(
    store: Store,
    code: str,
    kind: str,
    bought: int,
    unit_price_cents: int,
    frozen_at: str,
) -> Record:
    """Buy a batch into the freezer; on hand starts at bought."""
    parse_ts(frozen_at, "frozen_at")
    entry = store.add(
        "puck_batches",
        code=code,
        kind=kind,
        bought=bought,
        on_hand=bought,
        unit_price_cents=unit_price_cents,
        frozen_at=frozen_at,
    )
    entry["ready_at"] = freeze_ready_at(frozen_at)
    entry["batch_cost_cents"] = bought * unit_price_cents
    return entry


def record_freezer_check(
    store: Store, checked_at: str, temp_tenths_c: int, checker_name: str
) -> Record:
    """Check the freezer; the verdict derives from the band."""
    parse_ts(checked_at, "checked_at")
    entry = store.add(
        "puck_freezer_checks",
        checked_at=checked_at,
        temp_tenths_c=temp_tenths_c,
        passed=1 if freezer_ok(temp_tenths_c) else 0,
        checker_name=checker_name,
    )
    entry["band_tenths_c"] = [FREEZER_MIN_TENTHS_C, FREEZER_MAX_TENTHS_C]
    return entry


def freezer_clearance(store: Store, at: datetime) -> Record:
    """Whether the latest check at or before ``at`` clears a game."""
    checks = [
        row
        for row in store.list(
            "puck_freezer_checks", where={"status": "recorded"}, order="checked_at"
        )
        if parse_ts(str(row["checked_at"])) <= at
    ]
    latest = checks[-1] if checks else None
    if latest is None:
        reason = "no freezer check recorded"
    elif not int(latest["passed"]):
        reason = f"freezer at {latest['temp_tenths_c']} tenths C is outside the band"
    elif at - parse_ts(str(latest["checked_at"])) > timedelta(hours=24):
        reason = f"freezer check from {latest['checked_at']} is stale"
    else:
        reason = "freezer inside the band"
    return {
        "cleared": reason == "freezer inside the band",
        "reason": reason,
        "latest_temp_tenths_c": int(latest["temp_tenths_c"]) if latest else None,
        "latest_checked_at": latest["checked_at"] if latest else None,
    }


def issue_pucks(
    store: Store, batch_id: int, game_label: str, issued: int, issued_at: str
) -> Record:
    """Issue counted pucks to a game from a ready frozen batch."""
    issued_dt = parse_ts(issued_at, "issued_at")
    with store.transaction():
        batch = store.get("puck_batches", batch_id)
        if batch["status"] not in ("frozen", "in_use"):
            raise ConflictError(f"batch {batch['code']} is {batch['status']}")
        if issued_dt < parse_ts(freeze_ready_at(str(batch["frozen_at"]))):
            raise ConflictError(f"batch {batch['code']} is not frozen through yet")
        if issued > int(batch["on_hand"]):
            raise ConflictError(
                f"batch {batch['code']} holds {batch['on_hand']}; cannot issue {issued}"
            )
        entry = store.add(
            "puck_issues",
            batch_id=batch_id,
            game_label=game_label,
            issued=issued,
            issued_at=issued_at,
        )
        store.patch(
            "puck_batches",
            batch_id,
            on_hand=int(batch["on_hand"]) - issued,
            status="in_use",
        )
    entry["on_hand_after"] = int(batch["on_hand"]) - issued
    return entry


def return_pucks(store: Store, issue_id: int, returned: int, returned_at: str) -> Record:
    """Return counted pucks; the shortfall is charged at unit price."""
    parse_ts(returned_at, "returned_at")
    with store.transaction():
        issue = store.get("puck_issues", issue_id)
        if issue["status"] != "out":
            raise ConflictError(f"issue #{issue_id} is {issue['status']}")
        batch = store.get("puck_batches", int(issue["batch_id"]))
        charge = shortfall_cents(int(issue["issued"]), returned, int(batch["unit_price_cents"]))
        entry = store.transition(
            "puck_issues",
            issue_id,
            "returned",
            {"returned": returned, "returned_at": returned_at, "shortfall_cents": charge},
        )
        cycles = int(batch["refreeze_cycles"]) + 1
        on_hand = int(batch["on_hand"]) + returned
        exhausted = on_hand == 0
        practice = batch["kind"] == "game" and cycles > MAX_REFREEZE_CYCLES
        store.patch(
            "puck_batches",
            int(batch["id"]),
            on_hand=on_hand,
            refreeze_cycles=cycles,
            frozen_at=returned_at,
            status="exhausted" if exhausted else "practice_only" if practice else "frozen",
        )
    entry["missing"] = int(issue["issued"]) - returned
    entry["batch_status"] = store.get("puck_batches", int(batch["id"]))["status"]
    return entry


def cull_pucks(store: Store, batch_id: int, culled: int, reason: str, culled_at: str) -> Record:
    """Cull damaged pucks; the batch count falls in the same write."""
    parse_ts(culled_at, "culled_at")
    with store.transaction():
        batch = store.get("puck_batches", batch_id)
        if culled > int(batch["on_hand"]):
            raise ConflictError(f"batch {batch['code']} holds {batch['on_hand']}")
        entry = store.add(
            "puck_culls",
            batch_id=batch_id,
            culled=culled,
            reason=reason,
            culled_at=culled_at,
        )
        on_hand = int(batch["on_hand"]) - culled
        store.patch(
            "puck_batches",
            batch_id,
            on_hand=on_hand,
            status="exhausted" if on_hand == 0 else batch["status"],
        )
    entry["on_hand_after"] = on_hand
    return entry


def pucks_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Issues, shortfalls, culls, and freezer checks over a window."""
    w = store.window(start, end)
    return {
        "issues": w.count("puck_issues", "issued_at"),
        "issued": w.total("puck_issues", "issued", "issued_at"),
        "returned": w.total("puck_issues", "returned", "issued_at"),
        "shortfall_cents": w.total("puck_issues", "shortfall_cents", "issued_at"),
        "culled": w.total("puck_culls", "culled", "culled_at"),
        "culls_by_reason": w.totals_by("puck_culls", "reason", "culled", CULL_REASONS, "culled_at"),
        "freezer_checks": w.count("puck_freezer_checks", "checked_at"),
        "freezer_checks_failed": w.count("puck_freezer_checks", "checked_at", passed=0),
        "on_hand": store.sum_field("puck_batches", "on_hand"),
        "batches_by_kind": w.groups("puck_batches", "kind", PUCK_KINDS),
    }
