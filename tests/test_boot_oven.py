"""Per-slice tests for boot_oven, split from the grouped file."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import boot_oven
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)


def test_boot_oven_recipes_cooldown_and_punch_limit() -> None:
    assert boot_oven.bake_recipe("carbon") == (800, 6)
    assert boot_oven.bake_recipe("leather") == (700, 12)
    with pytest.raises(ValidationError, match="material must be one of"):
        boot_oven.bake_recipe("plastic")
    assert boot_oven.ready_at("2027-01-10T10:00:00Z") == "2027-01-10T10:15:00Z"
    assert boot_oven.punch_ok("ankle_bone", 5) is True
    assert boot_oven.punch_ok("ankle_bone", 6) is False
    with pytest.raises(ValidationError, match="spot must be one of"):
        boot_oven.punch_ok("shin", 3)


def test_boot_bake_limit_oven_ceiling_and_fit_after_cooldown(
    ctx_factory: Ctx, store: Store
) -> None:
    oven = boot_oven.add_oven(store, "OVEN-1", 850)
    oid = int(oven["id"])
    with pytest.raises(ConflictError, match="cannot reach 900"):
        boot_oven.bake_boots(store, oid, "Cal Customer", "thermoplastic", 1, "2027-01-10T10:00:00Z")
    with pytest.raises(ConflictError, match="passes the 3-bake"):
        boot_oven.bake_boots(store, oid, "Cal Customer", "carbon", 4, "2027-01-10T10:00:00Z")
    bake = boot_oven.bake_boots(store, oid, "Cal Customer", "carbon", 3, "2027-01-10T10:00:00Z")
    assert bake["temp_tenths_c"] == 800
    assert bake["minutes"] == 6
    assert bake["fee_cents"] == 2500
    assert bake["ready_at"] == "2027-01-10T10:15:00Z"
    assert bake["bakes_remaining"] == 0
    with pytest.raises(ConflictError, match="boots cool until"):
        boot_oven.fit_boots(store, int(bake["id"]), "2027-01-10T10:14:00Z")
    fitted = boot_oven.fit_boots(store, int(bake["id"]), "2027-01-10T10:15:00Z")
    assert fitted["status"] == "fitted"
    with pytest.raises(ConflictError, match="passes the 5 mm"):
        boot_oven.punch_boot(store, "Cal Customer", "forefoot", 6, "2027-01-10T11:00:00Z")
    punch = boot_oven.punch_boot(store, "Cal Customer", "forefoot", 5, "2027-01-10T11:00:00Z")
    assert punch["fee_cents"] == 1200
    summary = boot_oven.oven_summary(store, JAN, FEB)
    assert summary["bakes"] == 1
    assert summary["bake_fees_cents"] == 2500
    assert summary["punches"] == 1
    assert summary["punch_fees_cents"] == 1200
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "bootoven summary")
    require_permission(ctx_factory("viewer").actor, "bootoven ovens")
