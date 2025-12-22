"""Per-slice tests for towel_service, split from the grouped file."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import towel_service
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)


def test_towel_dry_weight_shortfall_and_loss_charge() -> None:
    assert towel_service.expected_dry_grams("gym", 100) == 18_000
    assert towel_service.expected_dry_grams("shower", 10) == 4200
    # Three percent tolerance on 18000 g is 540 g: 17460 g still passes.
    assert towel_service.weight_shortfall_towels("gym", 100, 17_460) == 0
    # 17000 g is 460 g under the tolerated floor: two whole towels.
    assert towel_service.weight_shortfall_towels("gym", 100, 17_000) == 2
    assert towel_service.loss_charge_cents("gym", 3) == 1350
    assert towel_service.loss_charge_cents("shower", 2) == 1800
    with pytest.raises(ValidationError, match="kind must be one of"):
        towel_service.expected_dry_grams("beach", 1)


def test_towel_issue_return_loss_and_wash_temperature(ctx_factory: Ctx, store: Store) -> None:
    batch = towel_service.buy_batch(store, "TW-GYM-1", "gym", 100)
    bid = int(batch["id"])
    assert batch["dry_grams_each"] == 180
    with pytest.raises(ConflictError, match="holds 100"):
        towel_service.issue_towels(store, bid, "Team Alpha", 101, "2027-01-10T09:00:00Z")
    issue = towel_service.issue_towels(store, bid, "Team Alpha", 40, "2027-01-10T09:00:00Z")
    assert issue["on_hand_after"] == 60
    with pytest.raises(ValidationError, match="more towels returned"):
        towel_service.return_towels(store, int(issue["id"]), 41, "2027-01-10T12:00:00Z")
    returned = towel_service.return_towels(store, int(issue["id"]), 37, "2027-01-10T12:00:00Z")
    assert returned["missing"] == 3
    assert returned["loss_cents"] == 1350
    assert store.get("towel_batches", bid)["on_hand"] == 97
    assert store.get("towel_batches", bid)["status"] == "laundry"
    cool = towel_service.wash_load(store, bid, "2027-01-10T13:00:00Z", 37, 6660, 590)
    assert cool["passed"] == 0
    assert cool["status"] == "rerun"
    assert cool["washes_after"] == 0  # a failed wash does not age the batch
    hot = towel_service.wash_load(store, bid, "2027-01-10T14:00:00Z", 37, 6000, 600)
    assert hot["passed"] == 1
    assert hot["shortfall_towels"] == 2
    assert hot["washes_after"] == 1
    assert store.get("towel_batches", bid)["status"] == "in_service"
    summary = towel_service.towel_summary(store, JAN, FEB)
    assert summary["issued"] == 40
    assert summary["returned"] == 37
    assert summary["loss_cents"] == 1350
    assert summary["failed_washes"] == 1
    assert summary["on_hand"] == 97
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "towels buy")
    require_permission(ctx_factory("viewer").actor, "towels batches")
