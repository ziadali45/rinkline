"""Service layer for card_terminals: transactional domain logic.

Constants, pure rules, validators, and specs live in
``card_terminals_domain``; this module keeps the functions that read
and write through the store, and ``card_terminals`` re-exports them
beside the CLI registry for existing callers.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.card_terminals_domain import (
    FIRMWARE_FLOOR,
    LOCATIONS,
    OFFLINE_CEILING_CENTS,
    OFFLINE_MAX_STORED,
    acquirer_fee_cents,
    expected_net_cents,
    firmware_current,
)
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError
from rinkline.store import Record, Store


def register_terminal(
    store: Store, serial: str, location: str, firmware: str, seal_number: str
) -> Record:
    """Register a terminal; stale firmware cannot enter service."""
    if not firmware_current(firmware):
        raise ConflictError(f"firmware {firmware} is below the floor {FIRMWARE_FLOOR}")
    return store.add(
        "card_terminals",
        serial=serial,
        location=location,
        firmware=firmware,
        seal_number=seal_number,
    )


def inspect_terminal(
    store: Store,
    terminal_id: int,
    inspected_at: str,
    seal_seen: str,
    firmware_seen: str,
    inspector_name: str,
) -> Record:
    """Daily tamper and firmware inspection; failure quarantines."""
    parse_ts(inspected_at, "inspected_at")
    with store.transaction():
        terminal = store.get("card_terminals", terminal_id)
        if terminal["status"] == "retired":
            raise ConflictError(f"terminal {terminal['serial']} is retired")
        passed = seal_seen == terminal["seal_number"] and firmware_current(firmware_seen)
        entry = store.add(
            "terminal_inspections",
            terminal_id=terminal_id,
            inspected_at=inspected_at,
            seal_seen=seal_seen,
            firmware_seen=firmware_seen,
            passed=1 if passed else 0,
            inspector_name=inspector_name,
        )
        if not passed:
            store.patch("card_terminals", terminal_id, status="quarantined")
        elif terminal["status"] == "quarantined":
            store.patch("card_terminals", terminal_id, status="in_service")
    entry["seal_match"] = seal_seen == terminal["seal_number"]
    entry["firmware_current"] = firmware_current(firmware_seen)
    return entry


def settle_batch(
    store: Store,
    terminal_id: int,
    settled_at: str,
    gross_cents: int,
    refunds_cents: int,
    fee_bps: int,
    banked_cents: int,
) -> Record:
    """Settle a batch; a cent of drift flags it for review."""
    parse_ts(settled_at, "settled_at")
    expected = expected_net_cents(gross_cents, refunds_cents, fee_bps)
    with store.transaction():
        terminal = store.get("card_terminals", terminal_id)
        if terminal["status"] == "quarantined":
            raise ConflictError(f"terminal {terminal['serial']} is quarantined")
        entry = store.add(
            "terminal_settlements",
            terminal_id=terminal_id,
            settled_at=settled_at,
            gross_cents=gross_cents,
            refunds_cents=refunds_cents,
            fee_bps=fee_bps,
            banked_cents=banked_cents,
            reconciled=1 if banked_cents == expected else 0,
            status="recorded" if banked_cents == expected else "flagged",
        )
    entry["expected_net_cents"] = expected
    entry["variance_cents"] = banked_cents - expected
    entry["fee_cents"] = acquirer_fee_cents(gross_cents, fee_bps)
    return entry


def offline_sale(
    store: Store, terminal_id: int, sold_at: str, amount_cents: int, stored_count: int
) -> Record:
    """Store an offline sale inside the stated ceilings."""
    parse_ts(sold_at, "sold_at")
    if amount_cents > OFFLINE_CEILING_CENTS:
        raise ConflictError("offline sale passes the per-transaction ceiling")
    if stored_count > OFFLINE_MAX_STORED:
        raise ConflictError("offline store is full; upload before selling more")
    with store.transaction():
        terminal = store.get("card_terminals", terminal_id)
        if terminal["status"] == "quarantined":
            raise ConflictError(f"terminal {terminal['serial']} is quarantined")
        entry = store.add(
            "terminal_offline_sales",
            terminal_id=terminal_id,
            sold_at=sold_at,
            amount_cents=amount_cents,
            stored_count=stored_count,
        )
        if terminal["status"] == "in_service":
            store.patch("card_terminals", terminal_id, status="offline")
    entry["ceiling_cents"] = OFFLINE_CEILING_CENTS
    return entry


def upload_offline(store: Store, sale_id: int, uploaded_at: str) -> Record:
    """Upload a stored offline sale when the link returns."""
    parse_ts(uploaded_at, "uploaded_at")
    with store.transaction():
        sale = store.get("terminal_offline_sales", sale_id)
        entry = store.transition("terminal_offline_sales", sale_id, "uploaded")
        terminal = store.get("card_terminals", int(sale["terminal_id"]))
        if terminal["status"] == "offline":
            store.patch("card_terminals", int(terminal["id"]), status="in_service")
    return entry


def terminal_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Inspections, settlements, and offline risk over a window."""
    w = store.window(start, end)
    return {
        "inspections": w.count("terminal_inspections", "inspected_at"),
        "inspection_failures": w.count("terminal_inspections", "inspected_at", passed=0),
        "settlements": w.count("terminal_settlements", "settled_at"),
        "gross_cents": w.total("terminal_settlements", "gross_cents", "settled_at"),
        "banked_cents": w.total("terminal_settlements", "banked_cents", "settled_at"),
        "flagged_batches": store.count("terminal_settlements", {"status": "flagged"}),
        "offline_stored_cents": store.sum_field(
            "terminal_offline_sales", "amount_cents", {"status": "stored"}
        ),
        "terminals_by_location": w.groups("card_terminals", "location", LOCATIONS),
    }
