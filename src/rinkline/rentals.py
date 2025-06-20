"""Skate pairs and rentals: deposits, damage, and pair service.

Rules unique to this slice:
- EU sizes run 25-48 in half steps; anything else is a typo, not a
  size. Recommended size comes from foot length, rounded up to the
  next half size so toes never press the cap.
- Deposit scales with condition (worn pairs cost more to risk) and
  damaged pairs are never rented. Late returns cost 150 cents per
  started hour past due.
- Damage found on return is its own assessed row, never a number
  typed onto the rental: the charge is the kind's base cents times
  severity 1-5, exact and recomputable. Severity 4+ damage marks
  the pair damaged and pulls it into maintenance in the same
  transaction, so the next customer is not handed the evidence.
  Settling or waiving an assessment moves money, so both need a
  manager; reporting damage at the desk is operator work.
- Pair service is logged per pair — sharpen, heat mould, laces,
  blade, inspection — with the next service due computed from the
  work kind (sharpening 30 days, inspection 90, the rest 180).
  Servicing a retired pair is refused, and the service-due list is
  driven by an explicit date so overdue blades are visible before
  a session, not during one.
- Customer names and damage money are sensitive: damage and
  summary reads need a manager, the pair list stays viewer-safe.
- The service functions take a store and typed values; the CLI
  handlers only parse and delegate.
"""

from __future__ import annotations

from functools import partial

from rinkline import commands
from rinkline.rentals_services import (
    DAMAGE_BASE_CENTS,
    DAMAGE_SPEC,
    DEPOSIT_BY_CONDITION,
    PAIR_SERVICE_SPEC,
    PAIR_SPEC,
    RENTAL_SPEC,
    SERIOUS_DAMAGE_SEVERITY,
    SERVICE_INTERVAL_DAYS,
    SERVICE_WORK,
    SPECS,
    damage_charge_cents,
    deposit_for,
    log_pair_service,
    rental_summary,
    report_damage,
    service_due,
    service_due_for,
    settle_damage,
)
from rinkline.skate_fitting import (
    check_size_eu,
    late_fee_cents,
    recommend_size_eu,
    rent,
    return_pair,
)
from rinkline.store import Record

__all__ = [
    "COMMANDS",
    "DAMAGE_BASE_CENTS",
    "DAMAGE_SPEC",
    "DEPOSIT_BY_CONDITION",
    "PAIR_SERVICE_SPEC",
    "PAIR_SPEC",
    "RENTAL_SPEC",
    "SERIOUS_DAMAGE_SEVERITY",
    "SERVICE_INTERVAL_DAYS",
    "SERVICE_WORK",
    "SPECS",
    "check_size_eu",
    "damage_charge_cents",
    "deposit_for",
    "late_fee_cents",
    "log_pair_service",
    "recommend_size_eu",
    "rent",
    "rental_summary",
    "report_damage",
    "return_pair",
    "service_due",
    "service_due_for",
    "settle_damage",
]

# -- CLI layer -------------------------------------------------------
add_pair = commands.creator("skate_pairs", ("label", "size_eu", "condition"))
retire_pair = commands.transitioner("skate_pairs", "retired")
list_damage = commands.lister(
    "rental_damage_reports", order="reported_at", filters=("status",), int_filters=("rental_id",)
)
list_pair_service = commands.lister(
    "skate_pair_service", order="serviced_at", int_filters=("pair_id",)
)


@commands.options("size_eu", "status")
def list_pairs(ctx: commands.Context, args: commands.Args) -> list[Record]:
    where: dict[str, object] = {}
    if "size_eu" in args:
        where["size_eu"] = check_size_eu(float(args["size_eu"]))
    if "status" in args:
        where["status"] = args["status"]
    return ctx.store.list("skate_pairs", where=where, order="label")


@commands.options("foot_mm")
def recommend(ctx: commands.Context, args: commands.Args) -> Record:
    size = recommend_size_eu(float(commands.require(args, "foot_mm")))
    available = ctx.store.list(
        "skate_pairs", where={"size_eu": size, "status": "available"}, order="label"
    )
    return {"recommended_size_eu": size, "available": available}


damage_report = commands.delegate(
    report_damage,
    "rental_id:int",
    "damage_kind",
    "severity:int",
    "reported_at",
    "@actor",
    "notes?",
)


damage_settle = commands.delegate(settle_damage, "id:int", "at")


damage_waive = commands.delegate(partial(settle_damage, waive=True), "id:int", "at")


service_log = commands.delegate(
    log_pair_service,
    "pair_id:int",
    "serviced_at",
    "work",
    "technician",
    "cost_cents:int",
)


service_due_list = commands.delegate(service_due, "at:date")


summary = commands.delegate(rental_summary)


COMMANDS = commands.registry(
    "rentals",
    ("add-pair", "Add a skate pair to stock.", add_pair),
    ("list", "List skate pairs.", list_pairs),
    ("recommend", "Recommend a size from foot length.", recommend),
    ("retire", "Retire a pair permanently.", retire_pair),
    ("damage-report", "Assess rental damage.", damage_report),
    ("damages", "Damage assessments (manager).", list_damage),
    ("damage-settle", "Settle a damage assessment (manager).", damage_settle),
    ("damage-waive", "Waive a damage assessment (manager).", damage_waive),
    ("service-log", "Log pair service.", service_log),
    ("service-history", "Pair service history.", list_pair_service),
    ("service-due", "Pairs past service due date.", service_due_list),
    ("summary", "Rental summary (manager).", summary),
)
