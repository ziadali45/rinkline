"""Calligraphy studio: nib budgets, ink strength, commission fees."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import calligraphy_studio as studio
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)


def test_wear_and_ink_strength_arithmetic() -> None:
    assert studio.wear_bp("pointed", 20_000) == 5_000
    assert studio.wear_bp("ruling", 120_000) == 10_000
    assert studio.ink_strength_bp(45, 1_000) == 10_000
    assert studio.ink_strength_bp(90, 1_000) == 20_000
    assert studio.ink_strength_bp(30, 1_000) == 6_666
    assert studio.dilution_water_ml(90, 1_000) == 1_000
    assert studio.dilution_water_ml(45, 1_000) == 0
    assert studio.dilution_water_ml(30, 1_000) == 0
    with pytest.raises(ValidationError, match="kind must be one of"):
        studio.wear_bp("fountain", 10)
    with pytest.raises(ValidationError, match="water_ml must be positive"):
        studio.ink_strength_bp(45, 0)


def test_commission_fee_derives_from_script_and_sheets() -> None:
    assert studio.commission_fee_cents("copperplate", 100, 2) == 1_180
    assert studio.commission_fee_cents("italic", 10, 1) == 200
    with pytest.raises(ValidationError, match="letters must be at least"):
        studio.commission_fee_cents("gothic", 9, 1)
    quote = studio.quote_calligraphy("uncial", 50, 1, 90, 1_000)
    assert quote["fee_cents"] == 540
    assert quote["dilution_water_ml"] == 1_000
    assert quote["usable"] is True


def test_nib_retires_in_the_transaction_that_crosses_budget(store: Store) -> None:
    nib = studio.add_nib(store, "NB-1", "brush", 30)
    nid = int(nib["id"])
    assert nib["stroke_budget"] == 25_000
    entry = studio.log_strokes(store, nid, 24_999)
    assert entry["status"] == "in_use"
    assert entry["wear_bp"] == 9_999
    entry = studio.log_strokes(store, nid, 1)
    assert entry["status"] == "retired"
    assert entry["wear_bp"] == 10_000
    with pytest.raises(Exception, match="nib"):
        studio.log_strokes(store, nid, 10)
    with pytest.raises(ValidationError, match="width must be"):
        studio.add_nib(store, "NB-2", "pointed", 40)


def test_weak_ink_is_marked_at_mixing(store: Store) -> None:
    strong = studio.mix_ink(store, "INK-1", "iron_gall", 45, 1_000, "2027-01-05T09:00:00Z")
    assert strong["status"] == "usable"
    assert strong["strength_bp"] == 10_000
    weak = studio.mix_ink(store, "INK-2", "walnut", 30, 1_000, "2027-01-06T09:00:00Z")
    assert weak["status"] == "weak"
    assert weak["dilution_water_ml"] == 0
    # A hand-written row cannot claim usable below the floor.
    with pytest.raises(ValidationError, match="usable floor"):
        store.add(
            "calligraphy_ink_batches",
            code="INK-3",
            colour="sepia",
            pigment_grams=30,
            water_ml=1_000,
            strength_bp=6_666,
            mixed_at="2027-01-07T09:00:00Z",
            status="usable",
        )
    # Nor can strength be invented away from the computed value.
    with pytest.raises(ValidationError, match="strength_bp must be the computed"):
        store.add(
            "calligraphy_ink_batches",
            code="INK-4",
            colour="sepia",
            pigment_grams=45,
            water_ml=1_000,
            strength_bp=9_999,
            mixed_at="2027-01-07T09:00:00Z",
        )


def test_commission_lifecycle_and_late_delivery(store: Store) -> None:
    row = studio.add_commission(store, "Pat Moss", "copperplate", 100, 2, "2027-01-20T09:00:00Z")
    cid = int(row["id"])
    assert row["fee_cents"] == 1_180
    assert row["status"] == "quoted"
    with pytest.raises(Exception, match="commission"):
        studio.deliver_commission(store, cid, "2027-01-19T09:00:00Z")
    store.transition("calligraphy_commissions", cid, "accepted")
    delivered = studio.deliver_commission(store, cid, "2027-01-23T09:00:00Z")
    assert delivered["status"] == "delivered"
    assert delivered["days_late"] == 3


def test_summary_and_permissions(ctx_factory: Ctx, store: Store) -> None:
    studio.add_nib(store, "NB-9", "broad", 24)
    studio.mix_ink(store, "INK-9", "indigo", 20, 1_000, "2027-01-05T09:00:00Z")
    studio.add_commission(store, "Rue Ash", "italic", 50, 1, "2027-01-15T09:00:00Z")
    summary = studio.calligraphy_summary(store, JAN, FEB)
    assert summary["weak_batches"] == 1
    assert summary["commissions"] == 1
    assert summary["fee_cents"] == 440
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "calligraphy commissions")
    require_permission(ctx_factory("viewer").actor, "calligraphy quote")
    require_permission(ctx_factory("operator").actor, "calligraphy mix")
    require_permission(ctx_factory("manager").actor, "calligraphy summary")
