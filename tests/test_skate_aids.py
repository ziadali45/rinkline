"""Skate aids: handle sizing, cleaning gate, and repairs.
Skate-aid tests, split verbatim from the grouped exchange file."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import skate_aids
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]


def aid(ctx: Ctx, code: str = "AID-1", handle: str = "70") -> Record:
    return skate_aids.add_aid(
        ctx("manager"),
        {"code": code, "kind": "penguin", "handle_height_cm": handle, "max_skater_kg": "40"},
    )


def allocate(store: Store, aid_id: int, starts: str, ends: str, height: int = 120) -> Record:
    return skate_aids.allocate_aid(store, aid_id, "Learn to skate", height, starts, ends)


def test_handle_band_is_exact_centimetres() -> None:
    assert skate_aids.handle_band_cm(120) == (66, 84)
    assert skate_aids.handle_band_cm(100) == (55, 70)
    assert skate_aids.aid_fits(66, 120) is True
    assert skate_aids.aid_fits(85, 120) is False
    with pytest.raises(ValidationError, match="skater_height_cm must be 60-220"):
        skate_aids.handle_band_cm(50)


def test_allocation_sizing_overlap_and_cleaning_gate(ctx_factory: Ctx, store: Store) -> None:
    row = aid(ctx_factory)
    with pytest.raises(ValidationError, match="outside the 88-112 cm band"):
        allocate(store, int(row["id"]), "2027-01-10T10:00:00Z", "2027-01-10T11:00:00Z", height=160)
    first = allocate(store, int(row["id"]), "2027-01-10T10:00:00Z", "2027-01-10T11:00:00Z")
    assert first["handle_band_cm"] == [66, 84]
    with pytest.raises(ConflictError, match="already allocated then"):
        allocate(store, int(row["id"]), "2027-01-10T10:30:00Z", "2027-01-10T11:30:00Z")
    skate_aids.return_(
        ctx_factory("operator"), {"id": str(first["id"]), "returned_at": "2027-01-10T11:00:00Z"}
    )
    with pytest.raises(ConflictError, match="needs a clean before reallocation"):
        allocate(store, int(row["id"]), "2027-01-10T12:00:00Z", "2027-01-10T13:00:00Z")
    skate_aids.record_cleaning(
        ctx_factory("operator"),
        {
            "aid_id": str(row["id"]),
            "cleaned_at": "2027-01-10T11:15:00Z",
            "method": "disinfect",
            "cleaner_name": "operator-one",
        },
    )
    second = allocate(store, int(row["id"]), "2027-01-10T12:00:00Z", "2027-01-10T13:00:00Z")
    assert second["status"] == "allocated"


def test_damage_repair_round_trip_and_summary(ctx_factory: Ctx, store: Store) -> None:
    row = aid(ctx_factory)
    damage = skate_aids.damage(
        ctx_factory("manager"),
        {
            "aid_id": str(row["id"]),
            "reported_at": "2027-01-12T09:00:00Z",
            "fault": "cracked runner",
        },
    )
    assert damage["aid_status"] == "damaged"
    with pytest.raises(ConflictError, match="is damaged"):
        allocate(store, int(row["id"]), "2027-01-12T10:00:00Z", "2027-01-12T11:00:00Z")
    with pytest.raises(ValidationError, match="must name the fix"):
        skate_aids.complete_repair(store, int(damage["id"]), " ", 1200, "2027-01-13T09:00:00Z")
    done = skate_aids.repair_done(
        ctx_factory("manager"),
        {
            "id": str(damage["id"]),
            "fix": "runner replaced",
            "cost_cents": "1200",
            "completed_at": "2027-01-13T09:00:00Z",
        },
    )
    assert done["aid_status"] == "available"
    report = skate_aids.aids_summary(
        store, datetime(2027, 1, 1, tzinfo=UTC), datetime(2027, 3, 1, tzinfo=UTC)
    )
    assert report["repairs_opened"] == 1
    assert report["repair_cost_cents"] == 1200
    assert report["aids_available"] == 1
    assert report["aids_by_kind"]["penguin"] == 1
    for command in ("skateaids aid-add", "skateaids damage", "skateaids summary"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)
    require_permission(ctx_factory("viewer").actor, "skateaids aids")
    require_permission(ctx_factory("operator").actor, "skateaids allocate")
