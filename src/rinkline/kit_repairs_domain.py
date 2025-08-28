"""Domain layer for kit_repairs: constants, pure rules, validators, specs.

Split from ``kit_repairs_services`` so the declarative half (what the
tables are and which writes refuse) reads separately from the
transactional service functions; ``kit_repairs_services`` re-exports
these names for existing callers, and ``kit_repairs`` wires the CLI.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, specs_of
from rinkline.units import grams_from_kg as grams_from_kg

ITEM_KINDS = ("skates", "stick", "helmet", "pads", "gloves", "bag", "other")
PAYMENT_METHODS = ("card", "cash", "transfer")
DEPOSIT_BASIS_POINTS = 2_500
WARRANTY_DAYS = 90
MAX_TURNAROUND_DAYS = 30
JOB_STATUSES = ("received", "in_progress", "ready", "collected", "cancelled")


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
