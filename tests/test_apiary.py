"""Apiary: mite thresholds, winter stores, harvests, honey sales."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from rinkline import apiary as ap
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
DEC = datetime(2027, 12, 1, tzinfo=UTC)


def _hive(store: Store, label: str = "Roof-1") -> Record:
    return store.create(
        "apiary_hives",
        {
            "label": label,
            "kind": "national",
            "location_label": "South roof",
            "supers": 3,
            "installed_at": "2027-03-01T09:00:00Z",
        },
    )


def _inspect(
    store: Store,
    hive_id: int,
    mites: int = 1,
    stores: int = 20_000,
    queen: str = "laying",
    at: str = "2027-04-01T09:00:00Z",
) -> Record:
    return ap.record_inspection(store, hive_id, at, "Keeper Kate", queen, 10, stores, 300, mites)


def test_varroa_basis_points_and_threshold() -> None:
    assert ap.varroa_basis_points(0, 300) == 0
    assert ap.varroa_basis_points(3, 300) == 100
    assert ap.varroa_basis_points(9, 300) == 300
    assert ap.treatment_due(8, 300) is False
    assert ap.treatment_due(9, 300) is True
    with pytest.raises(ValidationError, match="inside the sample"):
        ap.varroa_basis_points(301, 300)


def test_honey_money_and_price_floor() -> None:
    assert ap.honey_value_cents(1_000, 1_200) == 1_200
    assert ap.honey_value_cents(500, 1_200) == 600
    assert ap.honey_value_cents(333, 1_200) == 399
    with pytest.raises(ValidationError, match="giveaway"):
        ap.honey_value_cents(1_000, 700)
    assert ap.grams_from_kg(Decimal("1.5")) == 1_500
    with pytest.raises(ValidationError, match="whole number of grams"):
        ap.grams_from_kg(Decimal("0.0005"))


def test_winter_ready_needs_stores_and_queen() -> None:
    assert ap.winter_ready(18_000, "laying") is True
    assert ap.winter_ready(17_999, "laying") is False
    assert ap.winter_ready(25_000, "missing") is False
    assert ap.inspection_due_at("2027-04-01T09:00:00Z") == "2027-04-15T09:00:00Z"


def test_inspection_verdict_computed(store: Store) -> None:
    hive = _hive(store)
    calm = _inspect(store, int(hive["id"]), mites=3)
    assert calm["treatment_due"] == 0
    assert calm["varroa_basis_points"] == 100
    assert calm["winter_ready"] is True
    hot = _inspect(store, int(hive["id"]), mites=12, at="2027-04-15T09:00:00Z")
    assert hot["treatment_due"] == 1
    assert hot["varroa_basis_points"] == 400


def test_treatment_follows_threshold_count(store: Store) -> None:
    hive = _hive(store)
    _inspect(store, int(hive["id"]), mites=1)
    with pytest.raises(ConflictError, match="over the threshold"):
        store.create(
            "apiary_treatments",
            {
                "hive_id": hive["id"],
                "kind": "thymol",
                "treated_at": "2027-04-02T09:00:00Z",
                "dose_grams": 50,
                "cost_cents": 900,
                "treated_by": "Keeper Kate",
            },
        )
    _inspect(store, int(hive["id"]), mites=15, at="2027-04-15T09:00:00Z")
    treatment = store.create(
        "apiary_treatments",
        {
            "hive_id": hive["id"],
            "kind": "oxalic_acid",
            "treated_at": "2027-04-16T09:00:00Z",
            "dose_grams": 35,
            "cost_cents": 700,
            "treated_by": "Keeper Kate",
        },
    )
    assert treatment["status"] == "recorded"


def test_harvest_leaves_winter_stores(store: Store) -> None:
    hive = _hive(store)
    with pytest.raises(ValidationError, match="colony keeps 18000"):
        ap.harvest_honey(store, int(hive["id"]), "2027-08-01T09:00:00Z", 2, 20_000, 10_000, 1_200)
    with pytest.raises(ValidationError, match="one super holds at most"):
        ap.harvest_honey(store, int(hive["id"]), "2027-08-01T09:00:00Z", 1, 13_000, 20_000, 1_200)
    harvest = ap.harvest_honey(
        store, int(hive["id"]), "2027-08-01T09:00:00Z", 2, 20_000, 19_000, 1_200
    )
    assert harvest["value_cents"] == 24_000


def test_sales_draw_down_harvested_stock(store: Store) -> None:
    hive = _hive(store)
    ap.harvest_honey(store, int(hive["id"]), "2027-08-01T09:00:00Z", 1, 10_000, 19_000, 1_200)
    sale = ap.sell_honey(
        store, "Buyer Bea", "bea@example.org", 4_000, 1_500, "2027-08-05T09:00:00Z"
    )
    assert sale["total_cents"] == 6_000
    assert sale["stock_left_grams"] == 6_000
    with pytest.raises(ConflictError, match="remain to sell"):
        ap.sell_honey(store, "Buyer Bea", "bea@example.org", 7_000, 1_500, "2027-08-06T09:00:00Z")


def test_inspection_due_list(store: Store) -> None:
    hive = _hive(store)
    _inspect(store, int(hive["id"]), at="2027-04-01T09:00:00Z")
    _hive(store, label="Roof-2")
    due = ap.inspection_due_list(store, datetime(2027, 4, 20, tzinfo=UTC))
    labels = [row["label"] for row in due]
    assert labels == ["Roof-1", "Roof-2"]
    assert due[0]["days_overdue"] == 4


def test_position_and_summary_exact(store: Store) -> None:
    hive = _hive(store)
    _inspect(store, int(hive["id"]), mites=12)
    ap.harvest_honey(store, int(hive["id"]), "2027-08-01T09:00:00Z", 1, 10_000, 19_000, 1_200)
    ap.sell_honey(store, "Buyer Bea", "bea@example.org", 2_000, 1_500, "2027-08-05T09:00:00Z")
    position = ap.hive_position(store, int(hive["id"]))
    assert position["treatment_due"] is True
    assert position["winter_ready"] is True
    assert position["honey_grams"] == 10_000
    summary = ap.apiary_summary(store, JAN, DEC)
    assert summary["inspections"] == 1
    assert summary["treatments_due"] == 1
    assert summary["sales_cents"] == 3_000
    assert summary["stock_left_grams"] == 8_000


def test_quote_shape() -> None:
    quote = ap.quote_honey(1_000, 1_200, 9, 300)
    assert quote["value_cents"] == 1_200
    assert quote["treatment_due"] is True


def test_permissions_sensitive_manager(ctx_factory: Ctx) -> None:
    require_permission(ctx_factory("viewer").actor, "apiary quote")
    require_permission(ctx_factory("operator").actor, "apiary inspect")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "apiary hives")
    require_permission(ctx_factory("manager").actor, "apiary summary")


def test_cli_handlers_wire_through_registry(store: Store, ctx_factory: Ctx) -> None:
    manager = ctx_factory("manager")
    catalogue = ap.catalogue(ctx_factory("viewer"), {})
    assert catalogue["inspection_days"] == 14
    hive = ap.hive_add(
        manager,
        {
            "label": "Roof-1",
            "kind": "national",
            "location_label": "South roof",
            "supers": "3",
            "installed_at": "2027-03-01T09:00:00Z",
        },
    )
    inspection = ap.inspect(
        ctx_factory("operator"),
        {
            "hive_id": str(hive["id"]),
            "inspected_at": "2027-04-01T09:00:00Z",
            "queen_state": "laying",
            "frames_of_bees": "10",
            "stores_grams": "20000",
            "bees_sampled": "300",
            "mites": "3",
        },
    )
    assert inspection["inspector_name"] == "operator-one"
    assert inspection["treatment_due"] == 0
    harvest = ap.harvest(
        manager,
        {
            "hive_id": str(hive["id"]),
            "harvested_at": "2027-08-01T09:00:00Z",
            "supers_taken": "1",
            "honey_grams": "10000",
            "stores_left_grams": "19000",
            "price_cents_per_kg": "1200",
        },
    )
    assert harvest["value_cents"] == 12_000
    sale = ap.sale(
        manager,
        {
            "buyer_name": "Buyer Bea",
            "buyer_email": "bea@example.org",
            "grams": "500",
            "price_cents_per_kg": "1500",
            "sold_at": "2027-08-05T09:00:00Z",
        },
    )
    assert sale["total_cents"] == 750
    hives = ap.hives(manager, {"status": "active"})
    assert [row["label"] for row in hives] == ["Roof-1"]


def test_dead_hive_refuses_inspection_and_harvest(store: Store) -> None:
    hive = _hive(store)
    store.transition("apiary_hives", int(hive["id"]), "dead")
    with pytest.raises(ConflictError, match="is dead"):
        _inspect(store, int(hive["id"]))
    with pytest.raises(ConflictError, match="is dead"):
        ap.harvest_honey(store, int(hive["id"]), "2027-08-01T09:00:00Z", 1, 5_000, 19_000, 1_200)


def test_inspection_before_installation_refused(store: Store) -> None:
    hive = _hive(store)
    with pytest.raises(ValidationError, match="cannot precede installation"):
        _inspect(store, int(hive["id"]), at="2027-02-01T09:00:00Z")
    assert store.count("apiary_inspections") == 0


def test_harvest_value_must_be_computed(store: Store) -> None:
    hive = _hive(store)
    with pytest.raises(ValidationError, match="value_cents must be the computed 12000"):
        store.create(
            "apiary_harvests",
            {
                "hive_id": hive["id"],
                "harvested_at": "2027-08-01T09:00:00Z",
                "supers_taken": 1,
                "honey_grams": 10_000,
                "stores_left_grams": 19_000,
                "price_cents_per_kg": 1_200,
                "value_cents": 99_999,
            },
        )
