"""Falconry: flying-weight band, fresh weigh-ins, daily minutes."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import falconry
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)


def make_bird(store: Store) -> int:
    bird = falconry.add_bird(store, "HH-1", "harris_hawk", "Rue Keeper", 800)
    return int(bird["id"])


def test_deviation_arithmetic_truncates_toward_zero() -> None:
    assert falconry.deviation_bp(800, 800) == 0
    assert falconry.deviation_bp(840, 800) == 500
    assert falconry.deviation_bp(760, 800) == -500
    assert falconry.deviation_bp(841, 800) == 512
    assert falconry.fit_to_fly(840, 800)
    assert not falconry.fit_to_fly(841, 800)
    assert not falconry.fit_to_fly(759, 800)
    with pytest.raises(ValidationError, match="target_grams"):
        falconry.deviation_bp(800, 0)
    quote = falconry.quote_falconry(840, 800)
    assert quote == {"deviation_bp": 500, "fit_to_fly": True, "max_deviation_bp": 500}


def test_flight_needs_fresh_in_band_weigh_in(store: Store) -> None:
    bird_id = make_bird(store)
    with pytest.raises(ConflictError, match="no weigh-in"):
        falconry.log_flight(store, bird_id, "2027-01-10T09:00:00Z", 60, "rabbit", "caught")
    heavy = falconry.weigh_bird(store, bird_id, "2027-01-09T09:00:00Z", 900)
    assert heavy["fit_to_fly"] is False
    with pytest.raises(ConflictError, match="outside its flying-weight band"):
        falconry.log_flight(store, bird_id, "2027-01-10T09:00:00Z", 60, "rabbit", "caught")
    falconry.weigh_bird(store, bird_id, "2027-01-10T08:00:00Z", 810)
    flight = falconry.log_flight(store, bird_id, "2027-01-10T09:00:00Z", 60, "rabbit", "caught")
    assert flight["minutes_today"] == 60
    with pytest.raises(ConflictError, match="stale"):
        falconry.log_flight(store, bird_id, "2027-01-20T09:00:00Z", 60, "pigeon", "missed")
    with pytest.raises(ValidationError, match="needs a quarry"):
        falconry.log_flight(store, bird_id, "2027-01-10T11:00:00Z", 30, "none", "caught")


def test_daily_minutes_cap_and_summary(store: Store) -> None:
    bird_id = make_bird(store)
    falconry.weigh_bird(store, bird_id, "2027-01-10T08:00:00Z", 800)
    falconry.log_flight(store, bird_id, "2027-01-10T09:00:00Z", 120, "rabbit", "caught")
    falconry.log_flight(store, bird_id, "2027-01-10T13:00:00Z", 60, "pigeon", "missed")
    with pytest.raises(ConflictError, match="would fly 181 minutes"):
        falconry.log_flight(store, bird_id, "2027-01-10T16:00:00Z", 1, "none", "no_quarry")
    # Next day the cap resets; the weigh-in is still fresh.
    falconry.log_flight(store, bird_id, "2027-01-11T09:00:00Z", 45, "corvid", "caught")
    summary = falconry.falconry_summary(store, JAN, FEB)
    assert summary["active_birds"] == 1
    assert summary["flights"] == 3
    assert summary["flight_minutes"] == 225
    assert summary["catches"] == 2
    assert summary["flights_by_quarry"]["rabbit"] == 1
    assert summary["flights_by_quarry"]["pheasant"] == 0
    assert summary["weigh_ins"] == 1
    empty = falconry.falconry_summary(store, FEB, datetime(2027, 3, 1, tzinfo=UTC))
    assert empty["flights"] == 0
    assert empty["flight_minutes"] == 0


def test_resting_and_retired_birds_do_not_fly(ctx_factory: Ctx, store: Store) -> None:
    bird_id = make_bird(store)
    falconry.weigh_bird(store, bird_id, "2027-01-10T08:00:00Z", 800)
    falconry.bird_rest(ctx_factory("manager"), {"id": str(bird_id)})
    with pytest.raises(ConflictError, match="is resting"):
        falconry.log_flight(store, bird_id, "2027-01-10T09:00:00Z", 30, "rabbit", "missed")
    falconry.bird_retire(ctx_factory("manager"), {"id": str(bird_id)})
    with pytest.raises(ConflictError, match="is retired"):
        falconry.weigh_bird(store, bird_id, "2027-01-11T08:00:00Z", 800)
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "falconry birds")
    require_permission(ctx_factory("operator").actor, "falconry flight")
    require_permission(ctx_factory("viewer").actor, "falconry quote")
