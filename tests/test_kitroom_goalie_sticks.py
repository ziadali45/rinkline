"""Goalie kit and stick room: fit millimetres, flex, warranty days.

Pad coverage, mask certification, drying turnaround, flex after a
cut, and the thirty-day warranty window are asserted at their
boundaries with explicit operator dates throughout.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import goalie_kit, stick_room
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def pads(ctx: Ctx) -> Record:
    row: Record = goalie_kit.add(
        ctx("manager"),
        {
            "code": "PAD-1",
            "piece": "leg_pads",
            "size_label": "senior",
            "pad_length_mm": "600",
        },
    )
    return row


def test_pad_coverage_and_mask_expiry_are_exact() -> None:
    assert goalie_kit.covered_span_mm(470, "senior") == 600
    assert goalie_kit.pad_fits(470, 600, "senior") is True
    assert goalie_kit.pad_fits(470, 599, "senior") is False
    assert goalie_kit.pad_fits(470, 661, "senior") is False
    assert goalie_kit.mask_expires_at("2022-02-28T09:00:00Z") == "2027-02-28T09:00:00Z"
    assert goalie_kit.mask_expires_at("2024-02-29T09:00:00Z") == "2029-02-28T09:00:00Z"
    assert goalie_kit.deposit_for("mask") == 12000
    with pytest.raises(ValidationError, match="piece must be one of"):
        goalie_kit.deposit_for("gloves")


def test_loan_fit_drying_and_damage_against_deposit(ctx_factory: Ctx, store: Store) -> None:
    row = pads(ctx_factory)
    with pytest.raises(ConflictError, match="does not cover"):
        goalie_kit.loan_kit(
            store, int(row["id"]), "Sam", 520, "2027-01-10T18:00:00Z", "2027-01-12T18:00:00Z"
        )
    loan = goalie_kit.loan(
        ctx_factory("operator"),
        {
            "kit_id": str(row["id"]),
            "borrower_name": "Sam",
            "ankle_knee_mm": "470",
            "loaned_at": "2027-01-10T18:00:00Z",
            "due_at": "2027-01-12T18:00:00Z",
        },
    )
    assert loan["covered_span_mm"] == 600
    assert loan["deposit_held_cents"] == 15000
    damage = goalie_kit.record_damage(
        store, int(loan["id"]), "torn_strap", 2500, "2027-01-11T09:00:00Z"
    )
    assert damage["damage_total_cents"] == 2500
    with pytest.raises(ConflictError, match="cannot pass the deposit"):
        goalie_kit.record_damage(
            store, int(loan["id"]), "cracked_shell", 13000, "2027-01-11T10:00:00Z"
        )
    returned = goalie_kit.return_(
        ctx_factory("operator"),
        {"id": str(loan["id"]), "returned_at": "2027-01-12T20:00:00Z"},
    )
    assert returned["deposit_refund_cents"] == 12500
    assert returned["available_from"] == "2027-01-13T20:00:00Z"
    assert returned["late_minutes"] == 120
    with pytest.raises(ConflictError, match="dries until"):
        goalie_kit.release_dried(store, int(row["id"]), "2027-01-13T19:00:00Z")
    released = goalie_kit.release_dried(store, int(row["id"]), "2027-01-13T20:00:00Z")
    assert released["status"] == "available"
    report = goalie_kit.goalie_kit_summary(store, JAN, MAR)
    assert report["loans"] == 1
    assert report["damage_cents"] == 2500
    assert report["damage_by_kind"]["torn_strap"] == 1
    for command in ("goaliekit add", "goaliekit summary"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)
    require_permission(ctx_factory("viewer").actor, "goaliekit kit")
    require_permission(ctx_factory("operator").actor, "goaliekit loan")


def test_expired_mask_is_refused(ctx_factory: Ctx, store: Store) -> None:
    mask = goalie_kit.add_kit(store, "MASK-1", "mask", "senior", 0, "2021-06-01T09:00:00Z")
    assert mask["mask_expires_at"] == "2026-06-01T09:00:00Z"
    with pytest.raises(ConflictError, match="certification has expired"):
        goalie_kit.loan_kit(
            store, int(mask["id"]), "Sam", 470, "2027-01-10T18:00:00Z", "2027-01-12T18:00:00Z"
        )


def test_flex_arithmetic_and_cut_stiffening() -> None:
    assert stick_room.ideal_flex(80_000) == 40
    assert stick_room.ideal_flex(170_000 - 20_000) == 75
    assert stick_room.effective_flex(75, 50) == 81
    assert stick_room.effective_flex(75, 24) == 75
    assert stick_room.flex_verdict(150_000, 75, 0) == "matched"
    # Cut 100 mm: effective 75 + 4*3 = 87 vs ideal 75, gap 12 > 10.
    assert stick_room.flex_verdict(150_000, 75, 100) == "too_stiff"
    assert stick_room.flex_verdict(150_000, 95, 0) == "too_stiff"
    assert stick_room.flex_verdict(150_000, 55, 0) == "too_whippy"
    with pytest.raises(ValidationError, match="weight_grams"):
        stick_room.ideal_flex(10_000)


def test_stick_issue_breakage_warranty_and_summary(ctx_factory: Ctx, store: Store) -> None:
    stock = stick_room.buy(
        ctx_factory("manager"),
        {
            "code": "STK-1",
            "hand": "left",
            "curve": "P92",
            "lie": "6",
            "rated_flex": "75",
            "length_mm": "1575",
            "bought": "12",
            "unit_price_cents": "18900",
        },
    )
    assert stock["batch_cost_cents"] == 226_800
    with pytest.raises(ConflictError, match="too_stiff"):
        stick_room.issue_stick(store, int(stock["id"]), "Jo", 60_000, 0, "2027-01-10T18:00:00Z")
    issue = stick_room.issue(
        ctx_factory("operator"),
        {
            "stock_id": str(stock["id"]),
            "player_name": "Jo",
            "weight_grams": "150000",
            "cut_mm": "25",
            "issued_at": "2027-01-10T18:00:00Z",
        },
    )
    assert issue["effective_flex"] == 78
    assert issue["on_hand_after"] == 11
    broken = stick_room.record_breakage(store, int(issue["id"]), "hosel", "2027-02-05T20:00:00Z")
    assert broken["warranty"] == 1
    assert broken["credit_cents"] == 18900
    assert broken["days_in_play"] == 26
    settled = stick_room.settle(
        ctx_factory("manager"), {"id": str(broken["id"]), "settled_at": "2027-02-10T09:00:00Z"}
    )
    assert settled["status"] == "settled"
    late = stick_room.issue_stick(store, int(stock["id"]), "Jo", 150_000, 0, "2027-01-10T18:00:00Z")
    old = stick_room.record_breakage(store, int(late["id"]), "blade", "2027-03-01T20:00:00Z")
    assert old["warranty"] == 0
    with pytest.raises(ConflictError, match="outside the warranty"):
        stick_room.settle_warranty(store, int(old["id"]), "2027-03-02T09:00:00Z")
    report = stick_room.stick_room_summary(store, JAN, datetime(2027, 4, 1, tzinfo=UTC))
    assert report["issued"] == 2
    assert report["warranty_breaks"] == 1
    assert report["credit_cents"] == 18900
    assert report["on_hand"] == 10
    for command in ("sticks buy", "sticks settle", "sticks summary"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
    require_permission(ctx_factory("viewer").actor, "sticks flex-quote")
