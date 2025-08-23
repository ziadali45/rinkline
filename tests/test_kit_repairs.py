"""Kit repairs: deposit floor, parts, balance, warranty."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from rinkline import kit_repairs as repairs
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def _job(store: Store, quoted: int = 20_000, deposit: int = 5_000) -> Record:
    return repairs.open_job(
        store,
        "Customer Cara",
        "cara@example.org",
        "skates",
        "Replace both blade holders.",
        "2027-02-01T09:00:00Z",
        "2027-02-08T09:00:00Z",
        quoted,
        deposit,
    )


def test_grams_from_kg_refuses_fractions() -> None:
    assert repairs.grams_from_kg(Decimal("0.250")) == 250
    assert repairs.grams_from_kg(Decimal("1.2")) == 1_200
    with pytest.raises(ValidationError, match="whole number of grams"):
        repairs.grams_from_kg(Decimal("0.0005"))
    with pytest.raises(ValidationError, match="must be positive"):
        repairs.grams_from_kg(Decimal("0"))


def test_minimum_deposit_basis_points_rounded_up() -> None:
    assert repairs.minimum_deposit_cents(20_000) == 5_000
    assert repairs.minimum_deposit_cents(10_001) == 2_501
    assert repairs.minimum_deposit_cents(4) == 1
    with pytest.raises(ValidationError, match="must be positive"):
        repairs.minimum_deposit_cents(0)


def test_labour_pay_exact_minutes() -> None:
    assert repairs.labour_pay_cents(3_000, 60) == 3_000
    assert repairs.labour_pay_cents(3_000, 45) == 2_250
    assert repairs.labour_pay_cents(3_000, 1) == 50
    assert repairs.labour_pay_cents(3_100, 1) == 52
    with pytest.raises(ValidationError, match="minutes must be positive"):
        repairs.labour_pay_cents(3_000, 0)


def test_warranty_until_exact_days() -> None:
    assert repairs.warranty_until("2027-02-10T09:00:00Z") == "2027-05-11T09:00:00Z"


def test_quote_job_shape() -> None:
    quote = repairs.quote_job(20_000)
    assert quote["minimum_deposit_cents"] == 5_000
    assert quote["balance_after_deposit_cents"] == 15_000
    assert quote["warranty_days"] == 90


def test_open_job_balance_after_deposit(store: Store) -> None:
    job = _job(store)
    assert job["status"] == "received"
    assert job["balance_cents"] == 15_000
    assert job["minimum_deposit_cents"] == 5_000


def test_deposit_floor_enforced_at_intake(store: Store) -> None:
    with pytest.raises(ValidationError, match="computed floor 5000"):
        _job(store, deposit=4_999)
    with pytest.raises(ValidationError, match="cannot exceed the quote"):
        _job(store, deposit=20_001)


def test_promise_window_bounded(store: Store) -> None:
    with pytest.raises(ValidationError, match="after received_at"):
        repairs.open_job(
            store,
            "Customer Cara",
            "cara@example.org",
            "skates",
            "Replace both blade holders.",
            "2027-02-08T09:00:00Z",
            "2027-02-01T09:00:00Z",
            20_000,
            5_000,
        )
    with pytest.raises(ValidationError, match="inside 30 days"):
        repairs.open_job(
            store,
            "Customer Cara",
            "cara@example.org",
            "skates",
            "Replace both blade holders.",
            "2027-02-01T09:00:00Z",
            "2027-03-15T09:00:00Z",
            20_000,
            5_000,
        )


def test_parts_land_on_balance(store: Store) -> None:
    job = _job(store)
    part = repairs.fit_part(
        store, int(job["id"]), "Blade holder", 2, 1_500, 180, "2027-02-03T10:00:00Z"
    )
    assert part["line_cents"] == 3_000
    assert part["balance_cents"] == 18_000


def test_parts_only_while_on_bench(store: Store) -> None:
    job = _job(store)
    store.transition("repair_jobs", int(job["id"]), "in_progress")
    store.transition("repair_jobs", int(job["id"]), "ready")
    with pytest.raises(ConflictError, match="parts fit before it is ready"):
        repairs.fit_part(store, int(job["id"]), "Laces", 1, 500, 40, "2027-02-05T10:00:00Z")


def test_part_cannot_predate_receipt(store: Store) -> None:
    job = _job(store)
    with pytest.raises(ValidationError, match="before the job was received"):
        repairs.fit_part(store, int(job["id"]), "Laces", 1, 500, 40, "2027-01-20T10:00:00Z")


def test_labour_pay_computed_and_closed_after_collection(store: Store) -> None:
    job = _job(store)
    labour = repairs.record_labour(
        store, int(job["id"]), "Bench Ben", 45, 3_000, "2027-02-03T11:00:00Z"
    )
    assert labour["pay_cents"] == 2_250
    with pytest.raises(ValidationError, match="pay_cents must be the computed 2250"):
        store.create(
            "repair_labour",
            {
                "job_id": job["id"],
                "worker_name": "Bench Ben",
                "minutes": 45,
                "rate_cents": 3_000,
                "pay_cents": 2_000,
                "worked_at": "2027-02-03T12:00:00Z",
            },
        )


def test_payments_never_exceed_balance(store: Store) -> None:
    job = _job(store)
    with pytest.raises(ValidationError, match="exceeds the balance 15000"):
        repairs.take_payment(store, int(job["id"]), "2027-02-05T09:00:00Z", 15_001, "card")
    payment = repairs.take_payment(store, int(job["id"]), "2027-02-05T09:00:00Z", 10_000, "card")
    assert payment["balance_cents"] == 5_000
    with pytest.raises(ValidationError, match="exceeds the balance 5000"):
        repairs.take_payment(store, int(job["id"]), "2027-02-06T09:00:00Z", 5_001, "cash")


def test_collect_only_at_zero_balance(store: Store) -> None:
    job = _job(store)
    store.transition("repair_jobs", int(job["id"]), "in_progress")
    store.transition("repair_jobs", int(job["id"]), "ready")
    with pytest.raises(ConflictError, match="still owes 15000 cents"):
        repairs.collect_job(store, int(job["id"]), "2027-02-08T10:00:00Z")
    repairs.take_payment(store, int(job["id"]), "2027-02-08T09:30:00Z", 15_000, "card")
    collected = repairs.collect_job(store, int(job["id"]), "2027-02-08T10:00:00Z")
    assert collected["status"] == "collected"
    assert collected["collected_at"] == "2027-02-08T10:00:00Z"
    assert collected["warranty_until"] == "2027-05-09T10:00:00Z"


def _collected_job(store: Store) -> Record:
    job = _job(store)
    store.transition("repair_jobs", int(job["id"]), "in_progress")
    store.transition("repair_jobs", int(job["id"]), "ready")
    repairs.take_payment(store, int(job["id"]), "2027-02-08T09:30:00Z", 15_000, "card")
    return repairs.collect_job(store, int(job["id"]), "2027-02-08T10:00:00Z")


def test_warranty_claim_inside_window(store: Store) -> None:
    job = _collected_job(store)
    claim = store.create(
        "repair_warranty_claims",
        {
            "job_id": job["id"],
            "claimed_at": "2027-04-01T09:00:00Z",
            "issue": "Holder rivet worked loose.",
        },
    )
    assert claim["status"] == "open"
    approved = store.transition("repair_warranty_claims", int(claim["id"]), "approved")
    assert approved["status"] == "approved"


def test_warranty_claim_after_window_refused(store: Store) -> None:
    job = _collected_job(store)
    with pytest.raises(ConflictError, match="warranty ended 2027-05-09"):
        store.create(
            "repair_warranty_claims",
            {
                "job_id": job["id"],
                "claimed_at": "2027-05-20T09:00:00Z",
                "issue": "Holder rivet worked loose.",
            },
        )


def test_warranty_needs_collection_first(store: Store) -> None:
    job = _job(store)
    with pytest.raises(ConflictError, match="warranty starts at collection"):
        store.create(
            "repair_warranty_claims",
            {
                "job_id": job["id"],
                "claimed_at": "2027-02-05T09:00:00Z",
                "issue": "Holder rivet worked loose.",
            },
        )


def test_overdue_jobs_past_promise(store: Store) -> None:
    job = _job(store)
    assert repairs.overdue_jobs(store, datetime(2027, 2, 8, 9, tzinfo=UTC)) == []
    rows = repairs.overdue_jobs(store, datetime(2027, 2, 11, 9, tzinfo=UTC))
    assert len(rows) == 1
    assert rows[0]["job_id"] == job["id"]
    assert rows[0]["days_overdue"] == 3
    assert rows[0]["balance_cents"] == 15_000
    store.transition("repair_jobs", int(job["id"]), "in_progress")
    store.transition("repair_jobs", int(job["id"]), "ready")
    assert repairs.overdue_jobs(store, datetime(2027, 2, 11, 9, tzinfo=UTC)) == []


def test_job_position_and_summary(store: Store) -> None:
    job = _job(store)
    repairs.fit_part(store, int(job["id"]), "Blade holder", 2, 1_500, 180, "2027-02-03T10:00:00Z")
    repairs.record_labour(store, int(job["id"]), "Bench Ben", 45, 3_000, "2027-02-03T11:00:00Z")
    repairs.take_payment(store, int(job["id"]), "2027-02-05T09:00:00Z", 10_000, "card")
    position = repairs.job_position(store, int(job["id"]))
    assert position["quoted_cents"] == 20_000
    assert position["parts_cents"] == 3_000
    assert position["parts_weight_grams"] == 360
    assert position["labour_minutes"] == 45
    assert position["labour_pay_cents"] == 2_250
    assert position["paid_cents"] == 10_000
    assert position["balance_cents"] == 8_000
    summary = repairs.repairs_summary(store, JAN, MAR)
    assert summary["jobs"] == 1
    assert summary["quoted_cents"] == 20_000
    assert summary["deposits_cents"] == 5_000
    assert summary["parts_cents"] == 3_000
    assert summary["paid_cents"] == 10_000


def test_cli_handlers_and_permissions(ctx_factory: Ctx, store: Store) -> None:
    job = _job(store)
    started = repairs.job_start(ctx_factory("operator"), {"id": str(job["id"])})
    assert started["status"] == "in_progress"
    paid = repairs.pay(
        ctx_factory("operator"),
        {
            "job_id": str(job["id"]),
            "paid_at": "2027-02-05T09:00:00Z",
            "amount_cents": "5000",
            "method": "card",
        },
    )
    assert paid["balance_cents"] == 10_000
    catalogue = repairs.catalogue(ctx_factory("viewer"), {})
    assert catalogue["warranty_days"] == 90
    for command in ("kitrepairs jobs", "kitrepairs summary", "kitrepairs collect"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)
    for command in ("kitrepairs catalogue", "kitrepairs quote"):
        require_permission(ctx_factory("viewer").actor, command)
    for command in ("kitrepairs job-start", "kitrepairs part-fit", "kitrepairs pay"):
        require_permission(ctx_factory("operator").actor, command)
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("viewer").actor, command)


def test_customer_history_jobs_with_balances(store: Store) -> None:
    job = _job(store)
    repairs.take_payment(store, int(job["id"]), "2027-02-05T09:00:00Z", 10_000, "card")
    rows = repairs.customer_history(store, "CARA@example.org")
    assert len(rows) == 1
    assert rows[0]["item_kind"] == "skates"
    assert rows[0]["balance_cents"] == 5_000
    assert repairs.customer_history(store, "nobody@example.org") == []
