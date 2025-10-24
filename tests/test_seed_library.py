"""Seed library: viability decay, borrow limits, returns, sowing."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from rinkline import seed_library as seed
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)


def _variety(store: Store, family: str = "solanum") -> Record:
    return store.create(
        "seed_varieties",
        {
            "code": "TOM-1",
            "name": "Gardener's Delight",
            "family": family,
            "sow_from_month": 2,
            "sow_to_month": 4,
            "packet_grams": 5,
        },
    )


def _packet(store: Store, variety_id: int, packets: int = 10) -> Record:
    return store.create(
        "seed_packets",
        {
            "variety_id": variety_id,
            "packed_year": 2025,
            "packets": packets,
            "fresh_viability_bp": 9_000,
            "donor_name": "Donor Dee",
        },
    )


def _member(store: Store, tier: str = "borrower") -> Record:
    return store.create(
        "seed_members",
        {
            "name": "Member Mia",
            "email": "mia@example.org",
            "tier": tier,
            "joined_at": "2026-01-01T09:00:00Z",
        },
    )


def test_viability_germination_sowing_credit_and_packets_exact() -> None:
    assert seed.viability_bp("allium", 9_000, 2) == 5_400
    assert seed.viability_bp("brassica", 9_000, 2) == 8_200
    assert seed.viability_bp("allium", 9_000, 10) == 0
    assert seed.germination_bp(17, 20) == 8_500
    assert seed.sow_window_open(1, 10, 2) is True
    assert seed.sow_window_open(6, 10, 2) is False
    assert seed.sow_window_open(3, 3, 5) is True
    assert seed.borrow_limit("borrower") == 5
    assert seed.borrow_limit("seed_saver") == 25
    assert seed.return_credit_grams(500, 8_000) == 400
    assert seed.packets_from_harvest(47, 5) == 9
    assert seed.grams_from_kg(Decimal("0.5")) == 500
    quote = seed.quote_seed("brassica", 9_000, 2, 47)
    assert quote["viability_bp"] == 8_200
    assert quote["packets_from_harvest"] == 9
    with pytest.raises(ValidationError, match="month"):
        seed.sow_window_open(13, 1, 2)


def test_borrow_limits_stock_and_return_credit(store: Store) -> None:
    variety = _variety(store)
    packet = _packet(store, int(variety["id"]))
    member = _member(store)
    loan = seed.borrow_packets(
        store,
        int(packet["id"]),
        int(member["id"]),
        5,
        "2027-01-10T09:00:00Z",
        "2027-10-01T09:00:00Z",
    )
    assert loan["packets_left"] == 5
    with pytest.raises(ConflictError, match="at most 5"):
        seed.borrow_packets(
            store,
            int(packet["id"]),
            int(member["id"]),
            1,
            "2027-01-11T09:00:00Z",
            "2027-10-01T09:00:00Z",
        )
    viability = seed.packet_viability(store, int(packet["id"]), 2027)
    assert viability["years_stored"] == 2
    assert viability["viability_bp"] == 7_400
    assert viability["viable"] == 1
    returned = seed.return_seed(store, int(loan["id"]), "2027-09-01T09:00:00Z", 500, 2027)
    assert returned["credit_grams"] == 370
    assert store.get("seed_loans", int(loan["id"]))["status"] == "returned"


def test_germination_test_sowable_position_and_summary(store: Store) -> None:
    variety = _variety(store)
    packet = _packet(store, int(variety["id"]))
    test = seed.test_germination(
        store, int(packet["id"]), "2027-01-12T09:00:00Z", "tester-one", 20, 17
    )
    assert test["germination_bp"] == 8_500
    assert test["viable"] == 1
    sowable = seed.sowable_now(store, 3)
    assert [row["code"] for row in sowable] == ["TOM-1"]
    assert seed.sowable_now(store, 8) == []
    position = seed.variety_position(store, int(variety["id"]), 2027)
    assert position["packets_total"] == 10
    assert position["viable_packet_rows"] == 1
    summary = seed.seed_summary(store, JAN, FEB)
    assert summary["germination_tests"] == 1
    assert summary["varieties_available"] == 1


def test_restock_and_loans_due(store: Store) -> None:
    variety = _variety(store)
    packet = _packet(store, int(variety["id"]), packets=2)
    member = _member(store, tier="grower")
    seed.borrow_packets(
        store,
        int(packet["id"]),
        int(member["id"]),
        2,
        "2027-01-10T09:00:00Z",
        "2027-10-01T09:00:00Z",
    )
    assert store.get("seed_packets", int(packet["id"]))["status"] == "depleted"
    restocked = seed.restock_packet(store, int(packet["id"]), 8)
    assert restocked["status"] == "available"
    assert restocked["packets"] == 10
    due = seed.loans_due(store, datetime(2027, 9, 1, tzinfo=UTC), 60)
    assert len(due) == 1
    assert due[0]["days_left"] == 30
    assert due[0]["member_name"] == "Member Mia"


def test_permissions_sensitive_manager(ctx_factory: Ctx) -> None:
    require_permission(ctx_factory("viewer").actor, "seedlibrary sowable")
    require_permission(ctx_factory("operator").actor, "seedlibrary borrow")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "seedlibrary members")
    require_permission(ctx_factory("manager").actor, "seedlibrary summary")


def test_cli_handlers_wire_through_registry(store: Store, ctx_factory: Ctx) -> None:
    manager = ctx_factory("manager")
    catalogue = seed.seed_catalogue(ctx_factory("viewer"), {})
    assert "solanum" in catalogue["families"]
    variety = seed.seed_variety_add(
        manager,
        {
            "code": "PEA-1",
            "name": "Kelvedon Wonder",
            "family": "legume",
            "sow_from_month": "3",
            "sow_to_month": "6",
            "packet_grams": "20",
        },
    )
    assert variety["family"] == "legume"


def test_cli_full_surface(store: Store, ctx_factory: Ctx) -> None:
    manager = ctx_factory("manager")
    operator = ctx_factory("operator")
    variety = seed.seed_variety_add(
        manager,
        {
            "code": "TOM-2",
            "name": "Gardener's Delight",
            "family": "solanum",
            "sow_from_month": "2",
            "sow_to_month": "4",
            "packet_grams": "5",
        },
    )
    packet = seed.seed_packet_add(
        manager,
        {
            "variety_id": str(variety["id"]),
            "packed_year": "2025",
            "packets": "10",
            "fresh_viability_bp": "9000",
            "donor_name": "Donor Dee",
        },
    )
    member = seed.seed_member_add(
        manager,
        {
            "name": "Member Mia",
            "email": "mia@example.org",
            "tier": "borrower",
            "joined_at": "2026-01-01T09:00:00Z",
        },
    )
    loan = seed.seed_borrow(
        operator,
        {
            "packet_id": str(packet["id"]),
            "member_id": str(member["id"]),
            "packets": "5",
            "borrowed_at": "2027-01-10T09:00:00Z",
            "due_at": "2027-10-01T09:00:00Z",
        },
    )
    assert loan["packets_left"] == 5
    returned = seed.seed_return(
        operator,
        {
            "loan_id": str(loan["id"]),
            "returned_at": "2027-09-01T09:00:00Z",
            "returned_grams": "500",
            "at_year": "2027",
        },
    )
    assert returned["credit_grams"] == 370
    test = seed.seed_germination_test(
        operator,
        {
            "packet_id": str(packet["id"]),
            "tested_at": "2027-01-12T09:00:00Z",
            "tester_name": "tester-one",
            "sown": "20",
            "sprouted": "17",
        },
    )
    assert test["germination_bp"] == 8_500
    restocked = seed.seed_packet_restock(manager, {"packet_id": str(packet["id"]), "packets": "5"})
    assert restocked["packets"] == 15
    assert len(seed.seed_varieties(manager, {"family": "solanum"})) == 1
    assert len(seed.seed_packets(manager, {"variety_id": str(variety["id"])})) == 1
    assert len(seed.seed_members(manager, {"tier": "borrower"})) == 1
    assert len(seed.seed_loans(manager, {"status": "returned"})) == 1
    viability = seed.seed_viability(manager, {"packet_id": str(packet["id"]), "at_year": "2027"})
    assert viability["viability_bp"] == 7_400
    sowable = seed.seed_sowable(ctx_factory("viewer"), {"month": "3"})
    assert len(sowable) == 1
    position = seed.seed_position(manager, {"variety_id": str(variety["id"]), "at_year": "2027"})
    assert position["packets_total"] == 15
    summary = seed.seed_summary_cmd(
        manager, {"from": "2027-01-01T00:00:00Z", "to": "2027-02-01T00:00:00Z"}
    )
    assert summary["loans"] == 1
    quote = seed.seed_quote(
        ctx_factory("viewer"),
        {"family": "brassica", "fresh_bp": "9000", "years_stored": "2", "harvest_grams": "47"},
    )
    assert quote["viability_bp"] == 8_200


def test_viability_and_sowing_edges(store: Store) -> None:
    assert seed.viability_bp("solanum", 10_000, 0) == 10_000
    assert seed.viability_bp("legume", 9_000, 5) == 6_000
    assert seed.viability_bp("cucurbit", 9_000, 5) == 6_500
    assert seed.viability_bp("root", 9_000, 5) == 4_500
    assert seed.viability_bp("leaf", 9_000, 5) == 3_500
    assert seed.viability_bp("herb", 9_000, 5) == 4_000
    assert seed.germination_bp(0, 20) == 0
    assert seed.germination_bp(20, 20) == 10_000
    assert seed.sow_window_open(10, 10, 2) is True
    assert seed.sow_window_open(2, 10, 2) is True
    assert seed.sow_window_open(9, 10, 2) is False
    assert seed.sow_window_open(12, 12, 12) is True
    assert seed.return_credit_grams(0, 10_000) == 0
    assert seed.packets_from_harvest(4, 5) == 0
    with pytest.raises(ValidationError, match="family must be"):
        seed.viability_bp("fungus", 9_000, 1)
    with pytest.raises(ValidationError, match="tier must be"):
        seed.borrow_limit("patron")
    variety = _variety(store)
    packet = _packet(store, int(variety["id"]))
    with pytest.raises(ValidationError, match="before the packet"):
        seed.packet_viability(store, int(packet["id"]), 2024)
    old = seed.packet_viability(store, int(packet["id"]), 2035)
    assert old["viability_bp"] == 1_000
    assert old["viable"] == 0
