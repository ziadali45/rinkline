"""Money and stock slices that had no tests: card terminals,
chargebacks, wristbands, backups, and radios.

Settlement reconciliation to the cent, dispute fee arithmetic,
shelf-stock refusals, checksum and prune floors, and battery or
licence issue refusals are pinned at their boundaries.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import backups, card_terminals, chargebacks, radios, wristbands
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)


def test_terminal_firmware_floor_and_fee_arithmetic() -> None:
    assert card_terminals.parse_firmware("4.2.0") == (4, 2, 0)
    assert card_terminals.firmware_current("4.2.0") is True
    assert card_terminals.firmware_current("4.1.9") is False
    # Numeric comparison: 4.10.0 is newer than the floor, not older.
    assert card_terminals.firmware_current("4.10.0") is True
    with pytest.raises(ValidationError, match="version triple"):
        card_terminals.parse_firmware("4.2")
    # 145 bps of 100000 cents is 1450 exactly; half cents round up.
    assert card_terminals.acquirer_fee_cents(100_000, 145) == 1450
    assert card_terminals.acquirer_fee_cents(1_000, 145) == 15
    assert card_terminals.expected_net_cents(100_000, 2_000, 145) == 96_550
    with pytest.raises(ValidationError, match="cannot pass gross"):
        card_terminals.expected_net_cents(1_000, 1_001, 145)


def test_terminal_seal_mismatch_quarantines_and_blocks_money(
    ctx_factory: Ctx, store: Store
) -> None:
    with pytest.raises(ConflictError, match="below the floor"):
        card_terminals.register_terminal(store, "TERM-0", "cafe", "4.1.0", "SEAL-1")
    terminal = card_terminals.register_terminal(store, "TERM-1", "front_desk", "4.2.0", "SEAL-1")
    tid = int(terminal["id"])
    bad = card_terminals.inspect_terminal(
        store, tid, "2027-01-10T08:00:00Z", "SEAL-9", "4.2.0", "operator-one"
    )
    assert bad["passed"] == 0
    assert bad["seal_match"] is False
    assert store.get("card_terminals", tid)["status"] == "quarantined"
    with pytest.raises(ConflictError, match="is quarantined"):
        card_terminals.settle_batch(store, tid, "2027-01-10T22:00:00Z", 100_000, 0, 145, 98_550)
    with pytest.raises(ConflictError, match="is quarantined"):
        card_terminals.offline_sale(store, tid, "2027-01-10T12:00:00Z", 1_000, 1)
    good = card_terminals.inspect_terminal(
        store, tid, "2027-01-11T08:00:00Z", "SEAL-1", "4.3.0", "operator-one"
    )
    assert good["passed"] == 1
    assert store.get("card_terminals", tid)["status"] == "in_service"
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "terminals settle")
    require_permission(ctx_factory("operator").actor, "terminals inspect")


def test_terminal_settlement_variance_flags_and_offline_ceilings(store: Store) -> None:
    terminal = card_terminals.register_terminal(store, "TERM-1", "cafe", "4.2.0", "SEAL-1")
    tid = int(terminal["id"])
    clean = card_terminals.settle_batch(
        store, tid, "2027-01-10T22:00:00Z", 100_000, 2_000, 145, 96_550
    )
    assert clean["reconciled"] == 1
    assert clean["status"] == "recorded"
    assert clean["variance_cents"] == 0
    assert clean["fee_cents"] == 1450
    # One cent of drift flags the batch instead of filing it.
    drifted = card_terminals.settle_batch(
        store, tid, "2027-01-11T22:00:00Z", 100_000, 2_000, 145, 96_549
    )
    assert drifted["reconciled"] == 0
    assert drifted["status"] == "flagged"
    assert drifted["variance_cents"] == -1
    with pytest.raises(ConflictError, match="per-transaction ceiling"):
        card_terminals.offline_sale(store, tid, "2027-01-12T10:00:00Z", 5_001, 1)
    with pytest.raises(ConflictError, match="offline store is full"):
        card_terminals.offline_sale(store, tid, "2027-01-12T10:00:00Z", 5_000, 51)
    sale = card_terminals.offline_sale(store, tid, "2027-01-12T10:00:00Z", 5_000, 50)
    assert store.get("card_terminals", tid)["status"] == "offline"
    card_terminals.upload_offline(store, int(sale["id"]), "2027-01-12T12:00:00Z")
    assert store.get("card_terminals", tid)["status"] == "in_service"
    summary = card_terminals.terminal_summary(store, JAN, FEB)
    assert summary["settlements"] == 2
    assert summary["flagged_batches"] == 1
    assert summary["banked_cents"] == 96_550 + 96_549
    assert summary["offline_stored_cents"] == 0


def test_chargeback_fee_and_net_position_arithmetic() -> None:
    # Flat 1500 plus one percent of the disputed amount when lost.
    assert chargebacks.lost_fee_cents(20_000) == 1700
    assert chargebacks.net_position_cents("won", 20_000) == 20_000
    assert chargebacks.net_position_cents("lost", 20_000) == -1700
    assert chargebacks.net_position_cents("accepted", 20_000) == -21_500
    with pytest.raises(ValidationError, match="outcome must be"):
        chargebacks.net_position_cents("ignored", 20_000)


def test_chargeback_evidence_deadline_and_lost_fee_rows(ctx_factory: Ctx, store: Store) -> None:
    with pytest.raises(ValidationError, match="must sit after opened_at"):
        chargebacks.open_dispute(
            store, "TXN-1", "fraud", 20_000, "2027-01-10T09:00:00Z", "2027-01-10T09:00:00Z"
        )
    dispute = chargebacks.open_dispute(
        store, "TXN-1", "fraud", 20_000, "2027-01-10T09:00:00Z", "2027-01-20T09:00:00Z"
    )
    did = int(dispute["id"])
    with pytest.raises(ConflictError, match="not on silence"):
        chargebacks.decide_dispute(store, did, "won", "2027-01-12T09:00:00Z")
    with pytest.raises(ConflictError, match="evidence deadline"):
        chargebacks.send_evidence(store, did, "2027-01-20T09:00:01Z", "receipt", "EV-1")
    # Exactly at the deadline the evidence still counts.
    chargebacks.send_evidence(store, did, "2027-01-20T09:00:00Z", "receipt", "EV-1")
    assert store.get("card_disputes", did)["status"] == "evidence_sent"
    decided = chargebacks.decide_dispute(store, did, "lost", "2027-01-25T09:00:00Z")
    assert decided["net_cents"] == -1700
    position = chargebacks.dispute_position(store, did)
    assert position["evidence_items"] == 1
    assert position["fees_cents"] == 1700
    assert position["net_cents"] == -1700
    fee_kinds = sorted((row["kind"], row["fee_cents"]) for row in store.list("dispute_fees"))
    assert fee_kinds == [("flat", 1500), ("lost_share", 200)]
    accepted = chargebacks.open_dispute(
        store, "TXN-2", "duplicate", 5_000, "2027-01-11T09:00:00Z", "2027-01-21T09:00:00Z"
    )
    outcome = chargebacks.decide_dispute(
        store, int(accepted["id"]), "accepted", "2027-01-12T09:00:00Z"
    )
    assert outcome["net_cents"] == -6500
    summary = chargebacks.dispute_summary(store, JAN, FEB)
    assert summary["opened"] == 2
    assert summary["lost"] == 1
    assert summary["accepted"] == 1
    assert summary["net_cents"] == -1700 - 6500
    assert summary["fees_cents"] == 1700 + 1500
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "chargebacks disputes")
    require_permission(ctx_factory("viewer").actor, "chargebacks catalogue")


def test_wristband_counters_and_spoilage_share() -> None:
    assert wristbands.remaining_bands(1000, 640, 25) == 335
    assert wristbands.spoilage_bps(1000, 25) == 250
    assert wristbands.spoilage_bps(333, 1) == 30
    with pytest.raises(ValidationError, match="cannot be negative"):
        wristbands.remaining_bands(100, -1, 0)


def test_wristband_shelf_refusals_reorder_and_summary(ctx_factory: Ctx, store: Store) -> None:
    line = wristbands.open_stock_line(store, "red", "paper", 200)
    sid = int(line["id"])
    bought = wristbands.buy_bands(store, sid, "2027-01-05T09:00:00Z", 1000, 12_000, "BandCo")
    assert bought["remaining"] == 1000
    assert bought["cost_per_band_cents"] == 12
    issued = wristbands.issue_bands(
        store, sid, "2027-01-10T09:00:00Z", 640, "front desk", "operator-one"
    )
    assert issued["remaining"] == 360
    with pytest.raises(ConflictError, match="issuing 361 bands passes the 360"):
        wristbands.issue_bands(
            store, sid, "2027-01-10T10:00:00Z", 361, "front desk", "operator-one"
        )
    spoiled = wristbands.spoil_bands(
        store, sid, "2027-01-10T11:00:00Z", 160, "torn", "operator-one"
    )
    assert spoiled["remaining"] == 200
    with pytest.raises(ConflictError, match="spoiling 201 bands passes the 200"):
        wristbands.spoil_bands(store, sid, "2027-01-10T12:00:00Z", 201, "wet", "operator-one")
    position = wristbands.stock_position(store)
    assert position["reorder_due"] == 1  # at the reorder point counts
    assert position["lines"][0]["remaining"] == 200
    assert position["lines"][0]["spoilage_bps"] == 1600
    summary = wristbands.band_summary(store, JAN, FEB)
    assert summary["bands_bought"] == 1000
    assert summary["purchase_cost_cents"] == 12_000
    assert summary["bands_issued"] == 640
    assert summary["bands_spoiled"] == 160
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "wristbands buy")
    require_permission(ctx_factory("viewer").actor, "wristbands position")


def test_backup_checksum_shape_and_drill_verdict() -> None:
    assert backups.checksum_valid("a" * 64) is True
    assert backups.checksum_valid("0123456789abcdef" * 4) is True
    assert backups.checksum_valid("A" * 64) is False  # lower-case only
    assert backups.checksum_valid("a" * 63) is False
    assert backups.checksum_valid("g" * 64) is False
    assert backups.drill_passes(120_000, 12) is True
    assert backups.drill_passes(0, 12) is False
    assert backups.drill_passes(120_000, 0) is False


def test_backup_drill_failure_and_prune_keeps_newest_verified(
    ctx_factory: Ctx, store: Store
) -> None:
    with pytest.raises(ValidationError, match="64 lower-case hex"):
        backups.record_backup(
            store, "nightly-1", "nightly", "nas", "2027-01-01T03:00:00Z", 1_000, "XYZ"
        )
    old = backups.record_backup(
        store, "nightly-old", "nightly", "nas", "2027-01-01T03:00:00Z", 1_000, "a" * 64
    )
    newest = backups.record_backup(
        store, "nightly-new", "nightly", "offsite", "2027-01-08T03:00:00Z", 2_000, "b" * 64
    )
    broken = backups.record_backup(
        store, "manual-broken", "manual", "usb", "2027-01-09T03:00:00Z", 500, "c" * 64
    )
    with pytest.raises(ValidationError, match="before taken_at"):
        backups.restore_drill(store, int(old["id"]), "2026-12-31T03:00:00Z", 100, 5, "operator-one")
    verified = backups.restore_drill(
        store, int(newest["id"]), "2027-01-09T04:00:00Z", 120_000, 12, "operator-one"
    )
    assert verified["backup_status"] == "verified"
    failed = backups.restore_drill(
        store, int(broken["id"]), "2027-01-09T05:00:00Z", 0, 3, "operator-one"
    )
    assert failed["backup_status"] == "failed"
    position = backups.backup_position(store)
    assert position["verified"] == 1
    assert position["untested"] == 1
    assert position["failed"] == 1
    assert position["newest_verified_label"] == "nightly-new"
    # A cutoff past everything still keeps the newest verified copy.
    pruned = backups.prune_backups(
        store, "2028-01-01T00:00:00Z", "2027-01-10T09:00:00Z", "admin-one"
    )
    assert pruned["backups_pruned"] == 2
    assert pruned["kept_verified"] == 1
    assert store.get("db_backups", int(newest["id"]))["status"] == "verified"
    assert store.get("db_backups", int(old["id"]))["status"] == "pruned"
    summary = backups.backup_summary(store, JAN, FEB)
    assert summary["backups_taken"] == 3
    assert summary["drills_failed"] == 1
    assert summary["backups_pruned"] == 2
    # Locations are admin-only: even a manager is refused.
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("manager").actor, "backups register")
    require_permission(ctx_factory("admin").actor, "backups register")


def test_radio_battery_boundaries() -> None:
    assert radios.battery_spent(500) is False
    assert radios.battery_spent(501) is True
    assert radios.battery_ok(500, 80) is True
    assert radios.battery_ok(500, 79) is False
    assert radios.battery_ok(501, 100) is False
    with pytest.raises(ValidationError, match="charge_pct must be 0-100"):
        radios.battery_ok(10, 101)


def test_radio_licence_battery_issue_return_and_loss(ctx_factory: Ctx, store: Store) -> None:
    channel = radios.license_channel(store, "matchday", "uhf", 446_000, "2027-06-01T00:00:00Z")
    handset = radios.register_handset(store, "RAD-1", int(channel["id"]), 620, 18_000)
    hid = int(handset["id"])
    with pytest.raises(ConflictError, match="not matchday-issuable"):
        radios.issue_handset(
            store, hid, "Steward Sam", "2027-01-16T18:00:00Z", "2027-01-16T23:00:00Z", 100
        )
    swap = radios.swap_battery(store, hid, "2027-01-16T17:00:00Z", 12, "operator-one")
    assert swap["old_cycles"] == 620
    assert swap["new_cycles"] == 12
    with pytest.raises(ConflictError, match="not matchday-issuable"):
        radios.issue_handset(
            store, hid, "Steward Sam", "2027-01-16T18:00:00Z", "2027-01-16T23:00:00Z", 79
        )
    with pytest.raises(ValidationError, match="due_at must sit after"):
        radios.issue_handset(
            store, hid, "Steward Sam", "2027-01-16T18:00:00Z", "2027-01-16T18:00:00Z", 95
        )
    issue = radios.issue_handset(
        store, hid, "Steward Sam", "2027-01-16T18:00:00Z", "2027-01-16T23:00:00Z", 95
    )
    assert store.get("radio_handsets", hid)["status"] == "issued"
    radios.return_handset(store, int(issue["id"]), "2027-01-16T22:30:00Z")
    assert store.get("radio_handsets", hid)["status"] == "in_store"
    # Past the licence expiry the handset stays in store.
    with pytest.raises(ConflictError, match="licence expired"):
        radios.issue_handset(
            store, hid, "Steward Sam", "2027-06-02T18:00:00Z", "2027-06-02T23:00:00Z", 95
        )
    second = radios.issue_handset(
        store, hid, "Steward Sam", "2027-01-17T18:00:00Z", "2027-01-17T23:00:00Z", 95
    )
    lost = radios.mark_lost(store, int(second["id"]), "2027-01-17T22:00:00Z")
    assert lost["charge_cents"] == 18_000
    assert store.get("radio_handsets", hid)["status"] == "lost"
    summary = radios.radio_summary(store, JAN, FEB)
    assert summary["issues"] == 2
    assert summary["returned"] == 1
    assert summary["lost"] == 1
    assert summary["lost_charge_cents"] == 18_000
    assert summary["battery_swaps"] == 1
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "radios issues")
    require_permission(ctx_factory("viewer").actor, "radios handsets")
