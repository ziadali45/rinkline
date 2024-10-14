"""Signage: legibility ratio, inspection clocks, quotes."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import signage
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import PermissionDeniedError
from rinkline.store import Record

Ctx = Callable[[str], Context]


def sign(ctx: Ctx) -> Record:
    return signage.add_sign(
        ctx("manager"),
        {
            "code": "EXIT-1",
            "kind": "fire_exit",
            "location": "east door",
            "material": "aluminium",
            "cap_height_mm": "5",
            "viewing_distance_m": "40",
            "area_m2_tenths": "8",
        },
    )


def test_legibility_and_quote_arithmetic() -> None:
    assert signage.required_cap_height_mm(40) == 10
    assert signage.is_legible(10, 40) is True
    assert signage.is_legible(9, 40) is False
    assert signage.replacement_cents(8, "aluminium") == 14400


def test_inspection_flags_illegible_critical(ctx_factory: Ctx) -> None:
    row = sign(ctx_factory)
    entry = signage.inspect(
        ctx_factory("operator"),
        {"sign_id": str(row["id"]), "inspected_at": "2027-04-01T09:00:00Z", "condition": "damaged"},
    )
    assert entry["legible"] is False
    assert entry["critical"] is True
    quote = signage.quote(ctx_factory("viewer"), {"sign_id": str(row["id"])})
    assert quote["required_cap_height_mm"] == 10
    assert quote["replacement_cents"] == 14400
    restored = signage.restore(
        ctx_factory("manager"), {"id": str(row["id"]), "at": "2027-04-03T09:00:00Z"}
    )
    assert restored["status"] == "in_place"


def test_overdue_and_permissions(ctx_factory: Ctx) -> None:
    sign(ctx_factory)
    overdue = signage.overdue(ctx_factory("viewer"), {"at": "2027-04-01T00:00:00Z"})
    assert overdue[0]["code"] == "EXIT-1"
    report = signage.summary(
        ctx_factory("manager"), {"from": "2027-01-01T00:00:00Z", "to": "2027-12-31T00:00:00Z"}
    )
    assert report["illegible"] == 1
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "signage add")
