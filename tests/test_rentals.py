"""Rentals slice: half-size sizing, deposits, late/damage fees."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import rentals
from rinkline.commands import Context
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store


def add_pair(
    ctx_factory: Callable[[str], Context],
    label: str = "R-42",
    size: str = "42",
    condition: str = "good",
) -> Record:
    return rentals.add_pair(
        ctx_factory("manager"),
        {"label": label, "size_eu": size, "condition": condition},
    )


def test_size_must_be_half_step_in_range() -> None:
    assert rentals.check_size_eu(42.5) == 42.5
    with pytest.raises(ValidationError, match="half steps"):
        rentals.check_size_eu(42.3)
    with pytest.raises(ValidationError, match="25-48"):
        rentals.check_size_eu(24.5)
    with pytest.raises(ValidationError, match="25-48"):
        rentals.check_size_eu(48.5)


def test_recommend_size_from_foot_length() -> None:
    # (270 + 10) / 6.67 = 41.98 -> next half size up is 42.0
    assert rentals.recommend_size_eu(270) == 42.0
    # (265 + 10) / 6.67 = 41.23 -> 41.5
    assert rentals.recommend_size_eu(265) == 41.5
    with pytest.raises(ValidationError, match="foot_mm"):
        rentals.recommend_size_eu(90)


def test_deposit_scales_with_condition() -> None:
    assert rentals.deposit_for("excellent") == 2000
    assert rentals.deposit_for("good") == 1500
    assert rentals.deposit_for("worn") == 2500


def test_rent_and_return_on_time(ctx_factory: Callable[[str], Context], store: Store) -> None:
    pair = add_pair(ctx_factory)
    rental = rentals.rent(
        ctx_factory("operator"),
        {"pair_id": str(pair["id"]), "customer_name": "Sam", "rented_at": "2026-12-26T10:00:00Z"},
    )
    assert rental["deposit_cents"] == 1500
    assert rental["due_at"] == "2026-12-26T13:00:00Z"  # default 3 hours
    assert store.get("skate_pairs", int(pair["id"]))["status"] == "rented"
    returned = rentals.return_pair(
        ctx_factory("operator"),
        {"id": str(rental["id"]), "returned_at": "2026-12-26T12:30:00Z"},
    )
    assert returned["late_fee_cents"] == 0
    assert store.get("skate_pairs", int(pair["id"]))["status"] == "available"


def test_late_fee_per_started_hour() -> None:
    due = "2026-12-26T13:00:00Z"
    assert rentals.late_fee_cents(due, "2026-12-26T13:00:00Z") == 0
    assert rentals.late_fee_cents(due, "2026-12-26T13:01:00Z") == 150
    assert rentals.late_fee_cents(due, "2026-12-26T15:30:00Z") == 450  # 3 started hours


def test_damaged_pair_never_rented_and_double_rent_blocked(
    ctx_factory: Callable[[str], Context],
) -> None:
    damaged = add_pair(ctx_factory, label="R-bad", condition="damaged")
    with pytest.raises(ConflictError, match="damaged and cannot be rented"):
        rentals.rent(
            ctx_factory("operator"),
            {
                "pair_id": str(damaged["id"]),
                "customer_name": "Sam",
                "rented_at": "2027-01-02T10:00:00Z",
            },
        )
    pair = add_pair(ctx_factory)
    rentals.rent(
        ctx_factory("operator"),
        {"pair_id": str(pair["id"]), "customer_name": "Sam", "rented_at": "2027-01-02T10:00:00Z"},
    )
    with pytest.raises(ConflictError, match="not available"):
        rentals.rent(
            ctx_factory("operator"),
            {
                "pair_id": str(pair["id"]),
                "customer_name": "Jo",
                "rented_at": "2027-01-02T10:05:00Z",
            },
        )


def test_damage_on_return_sends_pair_to_maintenance(
    ctx_factory: Callable[[str], Context], store: Store
) -> None:
    pair = add_pair(ctx_factory)
    rental = rentals.rent(
        ctx_factory("operator"),
        {"pair_id": str(pair["id"]), "customer_name": "Sam", "rented_at": "2027-01-02T10:00:00Z"},
    )
    returned = rentals.return_pair(
        ctx_factory("operator"),
        {"id": str(rental["id"]), "damage_fee_cents": "800", "returned_at": "2027-01-02T12:00:00Z"},
    )
    assert returned["damage_fee_cents"] == 800
    after = store.get("skate_pairs", int(pair["id"]))
    assert after["status"] == "maintenance"
    assert after["condition"] == "damaged"
    with pytest.raises(ConflictError, match="already returned"):
        rentals.return_pair(
            ctx_factory("operator"),
            {"id": str(rental["id"]), "returned_at": "2027-01-02T12:30:00Z"},
        )


def test_recommend_lists_available_pairs(ctx_factory: Callable[[str], Context]) -> None:
    add_pair(ctx_factory, label="R-42a")
    add_pair(ctx_factory, label="R-42b")
    add_pair(ctx_factory, label="R-40", size="40")
    result = rentals.recommend(ctx_factory("viewer"), {"foot_mm": "270"})
    assert result["recommended_size_eu"] == 42.0
    assert [p["label"] for p in result["available"]] == ["R-42a", "R-42b"]


def test_retire_is_final(ctx_factory: Callable[[str], Context]) -> None:
    pair = add_pair(ctx_factory)
    retired = rentals.retire_pair(ctx_factory("manager"), {"id": str(pair["id"])})
    assert retired["status"] == "retired"
    with pytest.raises(ConflictError, match="not available"):
        rentals.rent(
            ctx_factory("operator"),
            {
                "pair_id": str(pair["id"]),
                "customer_name": "Sam",
                "rented_at": "2027-01-02T10:00:00Z",
            },
        )


def test_service_due_and_summary_sql_aggregates(
    ctx_factory: Callable[[str], Context], store: Store
) -> None:
    from datetime import UTC, datetime

    at = datetime(2027, 3, 1, tzinfo=UTC)
    # Empty tables: exact zeroes and no due pairs.
    assert rentals.service_due(store, at) == []
    assert rentals.rental_summary(store) == {
        "pairs": 0,
        "pairs_by_status": {"available": 0, "rented": 0, "maintenance": 0, "retired": 0},
        "damage_reports": 0,
        "damage_assessed_cents": 0,
        "damage_settled_cents": 0,
        "damage_open": 0,
        "service_rows": 0,
        "service_cost_cents": 0,
    }
    never = add_pair(ctx_factory, label="A-never")
    overdue = add_pair(ctx_factory, label="B-overdue")
    fresh = add_pair(ctx_factory, label="C-fresh")
    retired = add_pair(ctx_factory, label="D-retired")
    # Latest service wins: an old overdue sharpen is superseded for
    # C-fresh by a recent inspect, while B-overdue stays overdue.
    rentals.log_pair_service(
        store, int(overdue["id"]), "2027-01-01T09:00:00Z", "sharpen", "Rue", 700
    )
    rentals.log_pair_service(store, int(fresh["id"]), "2026-12-01T09:00:00Z", "sharpen", "Rue", 700)
    rentals.log_pair_service(store, int(fresh["id"]), "2027-02-20T09:00:00Z", "inspect", "Rue", 900)
    rentals.retire_pair(ctx_factory("manager"), {"id": str(retired["id"])})
    due = rentals.service_due(store, at)
    assert [row["label"] for row in due] == ["A-never", "B-overdue"]
    assert due[0]["last_service_at"] is None
    assert due[0]["next_due_at"] is None
    assert "days_overdue" not in due[0]
    assert due[1]["last_service_at"] == "2027-01-01T09:00:00Z"
    assert due[1]["next_due_at"] == "2027-01-31T09:00:00Z"
    assert due[1]["days_overdue"] == 28
    assert int(never["id"]) == due[0]["id"]
    # Damage money aggregates in SQL, settled split from open.
    rental = rentals.rent(
        ctx_factory("operator"),
        {"pair_id": str(never["id"]), "customer_name": "Sam", "rented_at": "2027-02-25T10:00:00Z"},
    )
    first = rentals.report_damage(
        store, int(rental["id"]), "blade", 2, "2027-02-25T12:00:00Z", "desk"
    )
    rentals.report_damage(store, int(rental["id"]), "laces", 1, "2027-02-25T12:05:00Z", "desk")
    rentals.settle_damage(store, int(first["id"]), "2027-02-26T09:00:00Z")
    summary = rentals.rental_summary(store)
    assert summary["pairs"] == 4
    assert summary["pairs_by_status"] == {
        "available": 2,
        "rented": 1,
        "maintenance": 0,
        "retired": 1,
    }
    assert summary["damage_reports"] == 2
    assert summary["damage_assessed_cents"] == 1_900
    assert summary["damage_settled_cents"] == 1_600
    assert summary["damage_open"] == 1
    assert summary["service_rows"] == 3
    assert summary["service_cost_cents"] == 2_300
