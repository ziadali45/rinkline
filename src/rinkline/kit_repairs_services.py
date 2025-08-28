"""Service layer for kit_repairs: transactional domain logic.

Constants, pure rules, validators, and specs live in
``kit_repairs_domain``; this module keeps the functions that read
and write through the store and re-exports the domain names
existing callers import from here.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError
from rinkline.kit_repairs_domain import (
    DEPOSIT_BASIS_POINTS,
    ITEM_KINDS,
    JOB_SPEC,
    JOB_STATUSES,
    LABOUR_SPEC,
    MAX_TURNAROUND_DAYS,
    PART_SPEC,
    PAYMENT_METHODS,
    PAYMENT_SPEC,
    SPECS,
    WARRANTY_DAYS,
    WARRANTY_SPEC,
    _job,
    _parts_cents,
    balance_cents,
    grams_from_kg,
    labour_pay_cents,
    minimum_deposit_cents,
    warranty_until,
)
from rinkline.store import Record, Store

__all__ = (
    "DEPOSIT_BASIS_POINTS",
    "ITEM_KINDS",
    "JOB_SPEC",
    "JOB_STATUSES",
    "LABOUR_SPEC",
    "MAX_TURNAROUND_DAYS",
    "PART_SPEC",
    "PAYMENT_METHODS",
    "PAYMENT_SPEC",
    "SPECS",
    "WARRANTY_DAYS",
    "WARRANTY_SPEC",
    "balance_cents",
    "collect_job",
    "customer_history",
    "fit_part",
    "grams_from_kg",
    "job_position",
    "labour_pay_cents",
    "minimum_deposit_cents",
    "open_job",
    "overdue_jobs",
    "quote_job",
    "record_labour",
    "repairs_summary",
    "take_payment",
    "warranty_until",
)


def open_job(
    store: Store,
    customer_name: str,
    customer_email: str,
    item_kind: str,
    description: str,
    received_at: str,
    promised_at: str,
    quoted_cents: int,
    deposit_cents: int,
) -> Record:
    """Open a repair job; the deposit floor is checked in transaction."""
    row = store.add(
        "repair_jobs",
        customer_name=customer_name,
        customer_email=customer_email,
        item_kind=item_kind,
        description=description,
        received_at=received_at,
        promised_at=promised_at,
        quoted_cents=quoted_cents,
        deposit_cents=deposit_cents,
    )
    row["balance_cents"] = balance_cents(store, row)
    row["minimum_deposit_cents"] = minimum_deposit_cents(quoted_cents)
    return row


def fit_part(
    store: Store,
    job_id: int,
    part_name: str,
    quantity: int,
    unit_cents: int,
    weight_grams: int,
    fitted_at: str,
) -> Record:
    """Fit a part; its line total lands on the balance at once."""
    row = store.add(
        "repair_parts",
        job_id=job_id,
        part_name=part_name,
        quantity=quantity,
        unit_cents=unit_cents,
        weight_grams=weight_grams,
        fitted_at=fitted_at,
    )
    row["line_cents"] = quantity * unit_cents
    row["balance_cents"] = balance_cents(store, _job(store, job_id))
    return row


def record_labour(
    store: Store, job_id: int, worker_name: str, minutes: int, rate_cents: int, worked_at: str
) -> Record:
    """Record bench labour; pay derives from minutes and rate."""
    row = store.add(
        "repair_labour",
        job_id=job_id,
        worker_name=worker_name,
        minutes=minutes,
        rate_cents=rate_cents,
        pay_cents=labour_pay_cents(rate_cents, minutes),
        worked_at=worked_at,
    )
    return row


def take_payment(store: Store, job_id: int, paid_at: str, amount_cents: int, method: str) -> Record:
    """Take a payment no larger than the balance still owed."""
    row = store.add(
        "repair_payments",
        job_id=job_id,
        paid_at=paid_at,
        amount_cents=amount_cents,
        method=method,
    )
    row["balance_cents"] = balance_cents(store, _job(store, job_id))
    return row


def collect_job(store: Store, job_id: int, collected_at: str) -> Record:
    """Collect a ready job only once its balance is settled."""
    job = store.get_in("repair_jobs", job_id, ("ready",), "job")
    balance = balance_cents(store, job)
    if balance > 0:
        raise ConflictError(f"job #{job_id} still owes {balance} cents; settle before collection")
    parse_ts(collected_at, "collected_at")
    row = store.transition("repair_jobs", job_id, "collected", {"collected_at": collected_at})
    row["warranty_until"] = warranty_until(collected_at)
    return row


def overdue_jobs(store: Store, at: datetime) -> list[Record]:
    """Unfinished jobs past their promised date at an explicit date."""
    rows: list[Record] = []
    for job in store.list("repair_jobs", order="promised_at"):
        if job["status"] not in ("received", "in_progress"):
            continue
        promised = parse_ts(str(job["promised_at"]))
        if at <= promised:
            continue
        rows.append(
            {
                "job_id": job["id"],
                "customer_name": job["customer_name"],
                "item_kind": job["item_kind"],
                "status": job["status"],
                "promised_at": job["promised_at"],
                "days_overdue": (at - promised).days,
                "balance_cents": balance_cents(store, job),
            }
        )
    return rows


def job_position(store: Store, job_id: int) -> Record:
    """Quote, parts, labour, payments, and balance for one job."""
    job = _job(store, job_id)
    parts = store.list("repair_parts", where={"job_id": job_id, "status": "recorded"})
    labour = store.list("repair_labour", where={"job_id": job_id, "status": "recorded"})
    payments = store.list("repair_payments", where={"job_id": job_id, "status": "recorded"})
    claims = store.list("repair_warranty_claims", where={"job_id": job_id})
    return {
        "job_id": job_id,
        "customer_name": job["customer_name"],
        "item_kind": job["item_kind"],
        "status": job["status"],
        "quoted_cents": job["quoted_cents"],
        "parts_cents": _parts_cents(store, job_id),
        "parts_weight_grams": sum(int(row["quantity"]) * int(row["weight_grams"]) for row in parts),
        "labour_minutes": commands.total_cents(labour, "minutes"),
        "labour_pay_cents": commands.total_cents(labour, "pay_cents"),
        "deposit_cents": job["deposit_cents"],
        "paid_cents": commands.total_cents(payments, "amount_cents"),
        "balance_cents": balance_cents(store, job),
        "warranty_claims_open": commands.count_where(claims, "status", "open"),
    }


def repairs_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Jobs, quotes, parts, payments, and warranty claims in a window."""
    jobs = store.between("repair_jobs", "received_at", start, end)
    parts = store.between("repair_parts", "fitted_at", start, end)
    payments = store.between("repair_payments", "paid_at", start, end)
    claims = store.between("repair_warranty_claims", "claimed_at", start, end)
    return {
        "jobs": len(jobs),
        "jobs_by_status": commands.counts_by(jobs, "status", JOB_STATUSES),
        "quoted_cents": commands.total_cents(jobs, "quoted_cents"),
        "deposits_cents": commands.total_cents(jobs, "deposit_cents"),
        "parts_cents": sum(
            int(row["quantity"]) * int(row["unit_cents"])
            for row in parts
            if row["status"] == "recorded"
        ),
        "paid_cents": commands.total_cents(payments, "amount_cents"),
        "warranty_claims": len(claims),
        "warranty_open": commands.count_where(claims, "status", "open"),
    }


def quote_job(quoted_cents: int) -> Record:
    """Deposit floor and balance shape for a quote (viewer-safe)."""
    floor = minimum_deposit_cents(quoted_cents)
    return {
        "quoted_cents": quoted_cents,
        "minimum_deposit_cents": floor,
        "balance_after_deposit_cents": quoted_cents - floor,
        "warranty_days": WARRANTY_DAYS,
    }


def customer_history(store: Store, customer_email: str) -> list[Record]:
    """One customer's repair jobs with balances, oldest first."""
    rows: list[Record] = []
    for job in store.list("repair_jobs", order="received_at"):
        if str(job["customer_email"]).lower() != customer_email.lower():
            continue
        rows.append(
            {
                "job_id": job["id"],
                "item_kind": job["item_kind"],
                "received_at": job["received_at"],
                "status": job["status"],
                "quoted_cents": job["quoted_cents"],
                "balance_cents": balance_cents(store, job),
            }
        )
    return rows
