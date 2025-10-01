"""Farmers market: frontage fees, licences, hygiene, waste diversion."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from rinkline import farmers_market as fm
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)


def _day(store: Store, frontage: int = 2_000) -> Record:
    return store.create(
        "market_days",
        {
            "title": "Saturday market",
            "site_label": "Car park",
            "starts_at": "2027-01-16T08:00:00Z",
            "ends_at": "2027-01-16T14:00:00Z",
            "metre_cents": 600,
            "site_frontage_cm": frontage,
        },
    )


def _trader(
    store: Store,
    email: str = "tess@example.org",
    licence: str = "2027-12-31T00:00:00Z",
    insurance: int = 200_000,
) -> Record:
    return store.create(
        "market_traders",
        {
            "name": "Trader Tess",
            "email": email,
            "kind": "produce",
            "licence_expires_at": licence,
            "insurance_cents": insurance,
        },
    )


def test_pitch_fee_hygiene_and_shares_exact() -> None:
    assert fm.pitch_fee_cents(350, 600) == 2_400
    assert fm.pitch_fee_cents(300, 600) == 1_800
    assert fm.hygiene_passes(7_000) is True
    assert fm.hygiene_passes(6_999) is False
    assert fm.waste_diversion_basis_points(750, 1_000) == 7_500
    assert fm.card_share_basis_points(300, 1_000) == 3_000
    assert fm.grams_from_kg(Decimal("12.5")) == 12_500
    quote = fm.quote_pitch(350, 600)
    assert quote["started_metres"] == 4
    assert quote["fee_cents"] == 2_400


def test_frontage_label_and_trader_stand_once(store: Store) -> None:
    day = _day(store, frontage=600)
    first = _trader(store)
    second = _trader(store, email="uma@example.org")
    pitch = fm.book_pitch(store, int(day["id"]), int(first["id"]), "A1", 350)
    assert pitch["fee_cents"] == 2_400
    with pytest.raises(ConflictError, match="already taken"):
        fm.book_pitch(store, int(day["id"]), int(second["id"]), "a1", 200)
    with pytest.raises(ConflictError, match="already holds"):
        fm.book_pitch(store, int(day["id"]), int(first["id"]), "A2", 200)
    with pytest.raises(ConflictError, match="site frontage"):
        fm.book_pitch(store, int(day["id"]), int(second["id"]), "A2", 300)


def test_licence_and_insurance_gate_the_pitch(store: Store) -> None:
    day = _day(store)
    lapsed = _trader(store, licence="2027-01-10T00:00:00Z")
    with pytest.raises(ConflictError, match="licence lapses"):
        fm.book_pitch(store, int(day["id"]), int(lapsed["id"]), "A1", 300)
    thin = _trader(store, email="thin@example.org", insurance=50_000)
    with pytest.raises(ConflictError, match="insurance sits under"):
        fm.book_pitch(store, int(day["id"]), int(thin["id"]), "A1", 300)


def test_hygiene_failure_suspends_pitch(store: Store) -> None:
    day = _day(store)
    trader = _trader(store)
    pitch = fm.book_pitch(store, int(day["id"]), int(trader["id"]), "A1", 300)
    fm.check_in_pitch(store, int(pitch["id"]), "2027-01-16T08:15:00Z")
    failed = fm.record_inspection(
        store, int(pitch["id"]), "2027-01-16T09:00:00Z", "operator-one", 5_500
    )
    assert failed["passed"] == 0
    assert failed["pitch_suspended"] is True
    assert store.get("market_pitches", int(pitch["id"]))["status"] == "suspended"
    passed = fm.record_inspection(
        store, int(pitch["id"]), "2027-01-16T10:00:00Z", "operator-one", 8_200
    )
    assert passed["passed"] == 1
    back = fm.check_in_pitch(store, int(pitch["id"]), "2027-01-16T10:05:00Z")
    assert back["status"] == "checked_in"


def test_sales_waste_position_and_summary(store: Store) -> None:
    day = _day(store)
    trader = _trader(store)
    pitch = fm.book_pitch(store, int(day["id"]), int(trader["id"]), "A1", 300)
    sales = fm.record_sales(store, int(pitch["id"]), "2027-01-16T14:30:00Z", 45_000, 27_000)
    assert sales["card_share_basis_points"] == 6_000
    assert sales["cash_cents"] == 18_000
    with pytest.raises(ValidationError, match="must not pass takings"):
        fm.record_sales(store, int(pitch["id"]), "2027-01-16T14:35:00Z", 1_000, 2_000)
    fm.record_waste(store, int(day["id"]), "2027-01-16T14:10:00Z", "compost", 7_500)
    fm.record_waste(store, int(day["id"]), "2027-01-16T14:12:00Z", "landfill", 2_500)
    position = fm.day_position(store, int(day["id"]))
    assert position["frontage_used_cm"] == 300
    assert position["takings_cents"] == 45_000
    assert position["waste_diversion_basis_points"] == 7_500
    summary = fm.market_summary(store, JAN, FEB)
    assert summary["days"] == 1
    assert summary["takings_cents"] == 45_000
    assert summary["waste_grams"] == 10_000


def test_cancel_refund_and_traders_due(store: Store) -> None:
    day = _day(store)
    trader = _trader(store, licence="2027-02-01T00:00:00Z")
    pitch = fm.book_pitch(store, int(day["id"]), int(trader["id"]), "A1", 300)
    store.patch("market_pitches", int(pitch["id"]), paid_cents=int(pitch["fee_cents"]))
    row = fm.cancel_pitch(store, int(pitch["id"]), "2027-01-13T08:00:00Z")
    assert row["refunded_cents"] == 900
    assert row["kept_cents"] == 900
    due = fm.traders_due(store, datetime(2027, 1, 20, tzinfo=UTC), 30)
    assert [item["email"] for item in due] == ["tess@example.org"]
    assert due[0]["days_left"] == 12


def test_permissions_sensitive_manager(ctx_factory: Ctx) -> None:
    require_permission(ctx_factory("viewer").actor, "farmersmarket quote")
    require_permission(ctx_factory("operator").actor, "farmersmarket inspection")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "farmersmarket sales")
    require_permission(ctx_factory("manager").actor, "farmersmarket position")


def test_cli_handlers_wire_through_registry(store: Store, ctx_factory: Ctx) -> None:
    manager = ctx_factory("manager")
    catalogue = fm.market_catalogue(ctx_factory("viewer"), {})
    assert catalogue["hygiene_pass_basis_points"] == 7_000
    day = fm.market_day_add(
        manager,
        {
            "title": "Saturday market",
            "site_label": "Car park",
            "starts_at": "2027-01-16T08:00:00Z",
            "ends_at": "2027-01-16T14:00:00Z",
            "metre_cents": "600",
            "site_frontage_cm": "2000",
        },
    )
    trader = fm.market_trader_add(
        manager,
        {
            "name": "Trader Tess",
            "email": "tess@example.org",
            "kind": "produce",
            "licence_expires_at": "2027-12-31T00:00:00Z",
            "insurance_cents": "200000",
        },
    )
    pitch = fm.market_book(
        manager,
        {
            "day_id": str(day["id"]),
            "trader_id": str(trader["id"]),
            "pitch_label": "A1",
            "frontage_cm": "300",
        },
    )
    assert pitch["fee_cents"] == 1_800
    waste = fm.market_waste_record(
        ctx_factory("operator"),
        {
            "day_id": str(day["id"]),
            "weighed_at": "2027-01-16T14:10:00Z",
            "category": "recycling",
            "weight_grams": "4000",
        },
    )
    assert waste["diverted"] == 1
