"""Repair cafe: slots, skill matching, parts stock, carbon saved."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from rinkline import repair_cafe as rc
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)


def _session(store: Store, benches: int = 2) -> Record:
    return store.create(
        "cafe_sessions",
        {
            "title": "Saturday repairs",
            "site_label": "Hall",
            "starts_at": "2027-01-16T10:00:00Z",
            "ends_at": "2027-01-16T13:00:00Z",
            "benches": benches,
        },
    )


def _repairer(
    store: Store, skill: str = "electrical", insured: str = "2027-12-31T00:00:00Z"
) -> Record:
    return store.create(
        "cafe_repairers",
        {
            "name": "Fixer Fay",
            "email": f"fay-{skill}@example.org",
            "skill": skill,
            "insured_until": insured,
        },
    )


def _item(store: Store, session_id: int, email: str = "owner@example.org") -> Record:
    return rc.register_item(
        store, session_id, "Owner Ola", email, "electrical", "Toaster trips the fuse", 1_800
    )


def test_slots_donation_carbon_and_wait_exact() -> None:
    starts, ends = "2027-01-16T10:00:00Z", "2027-01-16T13:00:00Z"
    assert rc.session_slots(starts, ends, 2) == 8
    assert rc.suggested_donation_cents(2_000, 40) == 1_200
    assert rc.carbon_saved_grams("electrical", 1_800) == 1_440
    assert rc.carbon_saved_grams("toys", 1_000) == 300
    assert rc.queue_wait_minutes(5, 2) == 135
    assert rc.queue_wait_minutes(0, 2) == 0
    assert rc.success_basis_points(3, 4) == 7_500
    assert rc.grams_from_kg(Decimal("1.8")) == 1_800
    quote = rc.quote_repair("electrical", 1_800, 2_000, 40)
    assert quote["carbon_saved_grams"] == 1_440


def test_queue_capacity_and_owner_limit(store: Store) -> None:
    session = _session(store, benches=1)
    first = _item(store, int(session["id"]))
    assert first["queue_position"] == 1
    _item(store, int(session["id"]))
    with pytest.raises(ConflictError, match="at most two"):
        _item(store, int(session["id"]))
    for index in range(2):
        _item(store, int(session["id"]), email=f"other{index}@example.org")
    with pytest.raises(ConflictError, match="queue is full"):
        _item(store, int(session["id"]), email="late@example.org")


def test_skill_insurance_and_bench_rules(store: Store) -> None:
    session = _session(store)
    item = _item(store, int(session["id"]))
    textile = _repairer(store, skill="textiles")
    with pytest.raises(ConflictError, match="does not cover"):
        rc.start_job(store, int(item["id"]), int(textile["id"]), 1, "2027-01-16T10:05:00Z")
    lapsed = _repairer(store, insured="2027-01-10T00:00:00Z")
    with pytest.raises(ConflictError, match="insurance lapses"):
        rc.start_job(store, int(item["id"]), int(lapsed["id"]), 1, "2027-01-16T10:05:00Z")
    fay = store.create(
        "cafe_repairers",
        {
            "name": "Fixer Fay",
            "email": "fay2@example.org",
            "skill": "electrical",
            "insured_until": "2027-12-31T00:00:00Z",
        },
    )
    job = rc.start_job(store, int(item["id"]), int(fay["id"]), 1, "2027-01-16T10:05:00Z")
    assert store.get("cafe_items", int(item["id"]))["status"] == "in_repair"
    second = _item(store, int(session["id"]), email="bea@example.org")
    with pytest.raises(ConflictError, match="bench 1 is already"):
        rc.start_job(store, int(second["id"]), int(fay["id"]), 1, "2027-01-16T10:10:00Z")
    assert job["bench"] == 1


def test_parts_stock_finish_and_carbon(store: Store) -> None:
    session = _session(store)
    item = _item(store, int(session["id"]))
    fay = _repairer(store)
    job = rc.start_job(store, int(item["id"]), int(fay["id"]), 1, "2027-01-16T10:05:00Z")
    part = store.create(
        "cafe_parts",
        {
            "code": "FUSE-13",
            "name": "13A fuse",
            "stock": 2,
            "unit_cost_cents": 150,
            "weight_grams": 5,
        },
    )
    fitted = rc.use_part(store, int(job["id"]), int(part["id"]), 2)
    assert fitted["total_cents"] == 300
    assert fitted["stock_left"] == 0
    assert store.get("cafe_parts", int(part["id"]))["status"] == "depleted"
    with pytest.raises(ConflictError, match="already fitted"):
        rc.use_part(store, int(job["id"]), int(part["id"]), 1)
    done = rc.finish_job(store, int(job["id"]), "2027-01-16T10:45:00Z", "fixed", 40, 1_200)
    assert done["parts_cents"] == 300
    assert done["carbon_saved_grams"] == 1_440
    assert store.get("cafe_items", int(item["id"]))["status"] == "fixed"
    restocked = rc.restock_part(store, int(part["id"]), 5)
    assert restocked["status"] == "available"
    assert restocked["stock"] == 7


def test_unfixable_position_and_summary(store: Store) -> None:
    session = _session(store)
    item = _item(store, int(session["id"]))
    fay = _repairer(store)
    job = rc.start_job(store, int(item["id"]), int(fay["id"]), 1, "2027-01-16T10:05:00Z")
    done = rc.finish_job(store, int(job["id"]), "2027-01-16T10:40:00Z", "unfixable", 35, 0)
    assert done["carbon_saved_grams"] == 0
    position = rc.session_position(store, int(session["id"]))
    assert position["slots"] == 8
    assert position["jobs_finished"] == 1
    assert position["success_basis_points"] == 0
    summary = rc.repair_summary(store, JAN, FEB)
    assert summary["sessions"] == 1
    assert summary["repairers_active"] == 1


def test_repairers_due_lists_lapsing_insurance(store: Store) -> None:
    _repairer(store, insured="2027-02-01T00:00:00Z")
    due = rc.repairers_due(store, datetime(2027, 1, 20, tzinfo=UTC), 30)
    assert [row["email"] for row in due] == ["fay-electrical@example.org"]
    assert due[0]["days_left"] == 12


def test_permissions_sensitive_manager(ctx_factory: Ctx) -> None:
    require_permission(ctx_factory("viewer").actor, "repaircafe quote")
    require_permission(ctx_factory("operator").actor, "repaircafe job-start")
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "repaircafe items")
    require_permission(ctx_factory("manager").actor, "repaircafe summary")


def test_cli_handlers_wire_through_registry(store: Store, ctx_factory: Ctx) -> None:
    manager = ctx_factory("manager")
    catalogue = rc.repair_catalogue(ctx_factory("viewer"), {})
    assert catalogue["slot_minutes"] == 45
    session = rc.repair_session_add(
        manager,
        {
            "title": "Saturday repairs",
            "site_label": "Hall",
            "starts_at": "2027-01-16T10:00:00Z",
            "ends_at": "2027-01-16T13:00:00Z",
            "benches": "2",
        },
    )
    item = rc.repair_item_add(
        manager,
        {
            "session_id": str(session["id"]),
            "owner_name": "Owner Ola",
            "owner_email": "owner@example.org",
            "category": "bikes",
            "description": "Brake cable snapped",
            "weight_grams": "12000",
        },
    )
    assert item["queue_position"] == 1
    assert item["estimated_wait_minutes"] == 0
