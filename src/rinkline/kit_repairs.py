"""Kit repairs bench: skates, sticks, and protective kit mended.

Rules unique to this slice:
- A job opens with a deposit of at least a quarter of the
  quote in basis points, rounded up a cent, and promises
  inside thirty days; a vague promise is refused at intake.
- Parts fit only while the job is on the bench, each with a
  weighed gram count, and their line totals land on the
  balance the moment they are fitted.
- Payments never exceed the balance still owed, and a ready
  job collects only at a zero balance, stamping the
  collection date the warranty clock runs from.
- Warranty claims live inside ninety days of collection;
  a claim against a job still on the bench, or after the
  window closes, is refused with the closing date named.
- Customer names and repair money are sensitive: registers,
  positions, and the summary need a manager. Bench work and
  payments are operator work; the catalogue and quote name
  nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.kit_repairs_services import (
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
    balance_cents,
    collect_job,
    customer_history,
    fit_part,
    grams_from_kg,
    job_position,
    labour_pay_cents,
    minimum_deposit_cents,
    open_job,
    overdue_jobs,
    quote_job,
    record_labour,
    repairs_summary,
    take_payment,
    warranty_until,
)

__all__ = (
    "COMMANDS",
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
    "catalogue",
    "collect",
    "collect_job",
    "customer_history",
    "fit_part",
    "grams_from_kg",
    "job_add",
    "job_position",
    "job_ready",
    "job_start",
    "jobs",
    "labour",
    "labour_pay_cents",
    "minimum_deposit_cents",
    "open_job",
    "overdue",
    "overdue_jobs",
    "part_fit",
    "pay",
    "position",
    "quote",
    "quote_job",
    "record_labour",
    "repairs_summary",
    "summary",
    "take_payment",
    "warranty_add",
    "warranty_until",
)

# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    item_kinds=ITEM_KINDS,
    payment_methods=PAYMENT_METHODS,
    deposit_basis_points=DEPOSIT_BASIS_POINTS,
    warranty_days=WARRANTY_DAYS,
    max_turnaround_days=MAX_TURNAROUND_DAYS,
)
quote = commands.calculator(quote_job, "quoted_cents:int")
jobs = commands.lister("repair_jobs", order="promised_at", filters=("item_kind", "status"))
job_add = commands.delegate(
    open_job,
    "customer_name",
    "customer_email",
    "item_kind",
    "description",
    "received_at:datestr",
    "promised_at:datestr",
    "quoted_cents:int",
    "deposit_cents:int",
)
job_start = commands.transitioner("repair_jobs", "in_progress")
job_ready = commands.transitioner("repair_jobs", "ready")
part_fit = commands.delegate(
    fit_part,
    "job_id:int",
    "part_name",
    "quantity:int",
    "unit_cents:int",
    "weight_grams:int",
    "fitted_at:datestr",
)
labour = commands.delegate(
    record_labour, "job_id:int", "worker_name", "minutes:int", "rate_cents:int", "worked_at:datestr"
)
pay = commands.delegate(take_payment, "job_id:int", "paid_at:datestr", "amount_cents:int", "method")
collect = commands.delegate(collect_job, "id:int", "collected_at:datestr")
warranty_add = commands.creator("repair_warranty_claims", ("job_id", "claimed_at", "issue"))
overdue = commands.delegate(overdue_jobs, "at:date")
position = commands.delegate(job_position, "job_id:int")
summary = commands.delegate(repairs_summary, "window")

COMMANDS = commands.registry(
    "kitrepairs",
    ("catalogue", "Item kinds, deposit, warranty.", catalogue),
    ("quote", "Deposit floor for a repair quote.", quote),
    ("jobs", "Repair job register (manager).", jobs),
    ("job-add", "Open a repair job (manager).", job_add),
    ("job-start", "Move a job onto the bench.", job_start),
    ("job-ready", "Mark a job ready to collect.", job_ready),
    ("part-fit", "Fit a weighed part.", part_fit),
    ("labour", "Record bench labour.", labour),
    ("pay", "Take a payment against the balance.", pay),
    ("collect", "Collect a settled ready job (manager).", collect),
    ("warranty-add", "Lodge a warranty claim (manager).", warranty_add),
    ("overdue", "Jobs past their promise (manager).", overdue),
    ("position", "One job's money and balance (manager).", position),
    ("summary", "Repairs summary over a window (manager).", summary),
)
