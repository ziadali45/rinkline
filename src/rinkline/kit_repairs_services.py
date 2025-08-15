"""Service layer for kit_repairs: specs, pure rules, domain logic.

Split from ``kit_repairs`` so the declarative and transactional
half reads separately from the CLI wiring; ``kit_repairs``
re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, specs_of

ITEM_KINDS = ("skates", "stick", "helmet", "pads", "gloves", "bag", "other")
PAYMENT_METHODS = ("card", "cash", "transfer")
DEPOSIT_BASIS_POINTS = 2_500
WARRANTY_DAYS = 90
MAX_TURNAROUND_DAYS = 30
JOB_STATUSES = ("received", "in_progress", "ready", "collected", "cancelled")


def grams_from_kg(kilograms: Decimal) -> int:
    """Whole grams from a Decimal kilogram weight, fractions refused."""
    grams = kilograms * 1_000
    if grams != grams.to_integral_value():
        raise ValidationError(f"weight {kilograms} kg is not a whole number of grams")
    if grams <= 0:
        raise ValidationError("weight must be positive")
    return int(grams)


def minimum_deposit_cents(quoted_cents: int) -> int:
    """Deposit floor in basis points of the quote, rounded up a cent."""
    if quoted_cents < 1:
        raise ValidationError("quoted_cents must be positive")
    return (quoted_cents * DEPOSIT_BASIS_POINTS + 9_999) // 10_000


def labour_pay_cents(rate_cents: int, minutes: int) -> int:
    """Exact labour pay from minutes at an hourly rate, rounded up."""
    if rate_cents < 1:
        raise ValidationError("rate_cents must be positive")
    if minutes < 1:
        raise ValidationError("minutes must be positive")
    return (rate_cents * minutes + 59) // 60


def warranty_until(collected_at: str) -> str:
    """Last warranty date, exact days after collection."""
    moment = parse_ts(collected_at, "collected_at") + timedelta(days=WARRANTY_DAYS)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _job(store: Store, job_id: int) -> Record:
    return store.get("repair_jobs", job_id)


def _parts_cents(store: Store, job_id: int) -> int:
    return sum(
        int(row["quantity"]) * int(row["unit_cents"])
        for row in store.list("repair_parts", where={"job_id": job_id, "status": "recorded"})
    )


def _paid_cents(store: Store, job_id: int) -> int:
    payments = store.list("repair_payments", where={"job_id": job_id, "status": "recorded"})
    return commands.total_cents(payments, "amount_cents")


def balance_cents(store: Store, job: Record) -> int:
    """Quote plus parts, less the deposit and every payment taken."""
    owed = int(job["quoted_cents"]) + _parts_cents(store, int(job["id"]))
    return owed - int(job["deposit_cents"]) - _paid_cents(store, int(job["id"]))


def _check_job(_store: Store, values: Record) -> None:
    received = parse_ts(str(values["received_at"]), "received_at")
    promised = parse_ts(str(values["promised_at"]), "promised_at")
    if promised <= received:
        raise ValidationError("promised_at must sit after received_at")
    if promised - received > timedelta(days=MAX_TURNAROUND_DAYS):
        raise ValidationError(f"a repair promises inside {MAX_TURNAROUND_DAYS} days")
    floor = minimum_deposit_cents(int(values["quoted_cents"]))
    if int(values["deposit_cents"]) < floor:
        raise ValidationError(f"deposit_cents must reach the computed floor {floor}")
    if int(values["deposit_cents"]) > int(values["quoted_cents"]):
        raise ValidationError("deposit_cents cannot exceed the quote")
    if values["status"] == "collected" and not values.get("collected_at"):
        raise ValidationError("a collected job stamps when it left the bench")


def _check_part(store: Store, values: Record) -> None:
    if not creating(values):
        return
    job = _job(store, int(values["job_id"]))
    if job["status"] not in ("received", "in_progress"):
        raise ConflictError(f"job #{job['id']} is {job['status']}; parts fit before it is ready")
    if parse_ts(str(values["fitted_at"])) < parse_ts(str(job["received_at"])):
        raise ValidationError("a part cannot be fitted before the job was received")


def _check_labour(store: Store, values: Record) -> None:
    expected = labour_pay_cents(int(values["rate_cents"]), int(values["minutes"]))
    if int(values["pay_cents"]) != expected:
        raise ValidationError(f"pay_cents must be the computed {expected}")
    if creating(values):
        job = _job(store, int(values["job_id"]))
        if job["status"] in ("collected", "cancelled"):
            raise ConflictError(f"job #{job['id']} is {job['status']}; labour is closed")


def _check_payment(store: Store, values: Record) -> None:
    if int(values["amount_cents"]) < 1:
        raise ValidationError("amount_cents must be positive")
    if not creating(values):
        return
    job = _job(store, int(values["job_id"]))
    if job["status"] in ("collected", "cancelled"):
        raise ConflictError(f"job #{job['id']} is {job['status']}; payments are closed")
    balance = balance_cents(store, job)
    if int(values["amount_cents"]) > balance:
        raise ValidationError(
            f"payment {values['amount_cents']} exceeds the balance {balance} still owed"
        )


def _check_warranty(store: Store, values: Record) -> None:
    if not creating(values):
        return
    job = _job(store, int(values["job_id"]))
    if job["status"] != "collected" or not job.get("collected_at"):
        raise ConflictError(f"job #{job['id']} is {job['status']}; warranty starts at collection")
    claimed = parse_ts(str(values["claimed_at"]), "claimed_at")
    if claimed < parse_ts(str(job["collected_at"])):
        raise ValidationError("a warranty claim cannot predate collection")
    if claimed > parse_ts(warranty_until(str(job["collected_at"]))):
        raise ConflictError(
            f"the {WARRANTY_DAYS}-day warranty ended {warranty_until(str(job['collected_at']))}"
        )


JOB_SPEC = spec(
    "repair_jobs",
    customer_name=text(max_length=80),
    customer_email=email("customer_email"),
    item_kind=text(choices=ITEM_KINDS),
    description=text(max_length=300),
    received_at=stamp(),
    promised_at=stamp(),
    quoted_cents=money(),
    deposit_cents=money(),
    collected_at=stamp(required=False),
    status=status("received", JOB_STATUSES),
    transitions={
        "received": ("in_progress", "cancelled"),
        "in_progress": ("ready", "cancelled"),
        "ready": ("collected",),
    },
    validate=_check_job,
)

PART_SPEC = recorded_spec(
    "repair_parts",
    job_id=ref(),
    part_name=text(max_length=80),
    quantity=count(minimum=1, maximum=100),
    unit_cents=money(),
    weight_grams=count(minimum=1, maximum=100_000),
    fitted_at=stamp(),
    validate=_check_part,
)

LABOUR_SPEC = recorded_spec(
    "repair_labour",
    job_id=ref(),
    worker_name=text(max_length=80),
    minutes=count(minimum=1, maximum=1_440),
    rate_cents=money(),
    pay_cents=money(),
    worked_at=stamp(),
    validate=_check_labour,
)

PAYMENT_SPEC = recorded_spec(
    "repair_payments",
    job_id=ref(),
    paid_at=stamp(),
    amount_cents=money(),
    method=text(choices=PAYMENT_METHODS),
    validate=_check_payment,
)

WARRANTY_SPEC = spec(
    "repair_warranty_claims",
    job_id=ref(),
    claimed_at=stamp(),
    issue=text(max_length=300),
    status=status("open", ("open", "approved", "rejected")),
    transitions={"open": ("approved", "rejected")},
    validate=_check_warranty,
)

SPECS = specs_of(JOB_SPEC, PART_SPEC, LABOUR_SPEC, PAYMENT_SPEC, WARRANTY_SPEC)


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
