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

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.skate_fitting import (
    check_size_eu,
    late_fee_cents,
    recommend_size_eu,
    rent,
    return_pair,
)
from rinkline.store import Field, Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating

__all__ = [
    "check_size_eu",
    "late_fee_cents",
    "recommend_size_eu",
    "rent",
    "return_pair",
]

DEPOSIT_BY_CONDITION = {"excellent": 2000, "good": 1500, "worn": 2500, "damaged": 0}
DAMAGE_BASE_CENTS = {"blade": 800, "boot": 1500, "laces": 300, "strap": 600, "other": 500}
SERIOUS_DAMAGE_SEVERITY = 4
SERVICE_WORK = ("sharpen", "heat_mould", "lace_replace", "blade_replace", "inspect")
SERVICE_INTERVAL_DAYS = {
    "sharpen": 30,
    "inspect": 90,
    "heat_mould": 180,
    "lace_replace": 180,
    "blade_replace": 180,
}


def deposit_for(condition: str) -> int:
    try:
        return DEPOSIT_BY_CONDITION[condition]
    except KeyError:
        raise ValidationError(f"unknown condition {condition!r}") from None


def damage_charge_cents(damage_kind: str, severity: int) -> int:
    """Exact assessed charge: kind base cents times severity."""
    try:
        base = DAMAGE_BASE_CENTS[damage_kind]
    except KeyError:
        raise ValidationError(f"unknown damage kind {damage_kind!r}") from None
    if not 1 <= severity <= 5:
        raise ValidationError(f"severity must be 1-5: {severity}")
    return base * severity


def service_due_for(work: str, serviced_at: str) -> str:
    """Next service due date for a work kind, exact days out."""
    try:
        days = SERVICE_INTERVAL_DAYS[work]
    except KeyError:
        raise ValidationError(f"unknown service work {work!r}") from None
    return format_ts(parse_ts(serviced_at, "serviced_at") + timedelta(days=days))


def _validate_pair(_store: Store, values: Record) -> None:
    values["size_eu"] = check_size_eu(float(values["size_eu"]))


def _validate_rental(store: Store, values: Record) -> None:
    pair = store.get("skate_pairs", int(values["pair_id"]))
    if pair["condition"] == "damaged":
        raise ConflictError(f"pair {pair['label']!r} is damaged and cannot be rented")
    if pair["status"] != "available":
        raise ConflictError(f"pair {pair['label']!r} is {pair['status']}, not available")
    if parse_ts(str(values["due_at"])) <= parse_ts(str(values["rented_at"])):
        raise ValidationError("due_at must be after rented_at")
    values["deposit_cents"] = deposit_for(str(pair["condition"]))


def _validate_damage(store: Store, values: Record) -> None:
    rental = store.get("rentals", int(values["rental_id"]))
    if creating(values):
        values["assessed_cents"] = damage_charge_cents(
            str(values["damage_kind"]), int(values["severity"])
        )
        if parse_ts(str(values["reported_at"])) < parse_ts(str(rental["rented_at"])):
            raise ValidationError("damage reported before the rental started")


def _validate_pair_service(store: Store, values: Record) -> None:
    pair = store.get("skate_pairs", int(values["pair_id"]))
    if creating(values):
        if pair["status"] == "retired":
            raise ConflictError(f"pair {pair['label']!r} is retired")
        if not values.get("next_due_at"):
            values["next_due_at"] = service_due_for(str(values["work"]), str(values["serviced_at"]))


PAIR_SPEC = spec(
    "skate_pairs",
    label=text(max_length=40),
    size_eu=Field("size_eu", "float"),
    condition=text(default="good", choices=tuple(DEPOSIT_BY_CONDITION)),
    status=status("available", ("available", "rented", "maintenance", "retired")),
    unique=("label",),
    transitions={
        "available": ("rented", "maintenance", "retired"),
        "rented": ("available", "maintenance"),
        "maintenance": ("available", "retired"),
    },
    validate=_validate_pair,
)

RENTAL_SPEC = spec(
    "rentals",
    pair_id=ref(),
    customer_name=text(),
    deposit_cents=money(default=0),
    rented_at=stamp(),
    due_at=stamp(),
    returned_at=stamp(required=False),
    late_fee_cents=money(default=0),
    damage_fee_cents=money(default=0),
    status=status("out", ("out", "returned")),
    transitions={"out": ("returned",)},
    before_create=_validate_rental,
)

DAMAGE_SPEC = spec(
    "rental_damage_reports",
    rental_id=ref(),
    damage_kind=text(choices=tuple(DAMAGE_BASE_CENTS)),
    severity=count(minimum=1, maximum=5),
    assessed_cents=money(default=0),
    reported_at=stamp(),
    reported_by=text(),
    status=status("assessed", ("assessed", "settled", "waived")),
    settled_at=stamp(required=False),
    notes=text(max_length=300, required=False, default=""),
    transitions={"assessed": ("settled", "waived")},
    validate=_validate_damage,
)

PAIR_SERVICE_SPEC = spec(
    "skate_pair_service",
    pair_id=ref(),
    serviced_at=stamp(),
    work=text(choices=SERVICE_WORK),
    technician=text(),
    cost_cents=money(),
    next_due_at=stamp(required=False),
    status=status("recorded", ("recorded",)),
    validate=_validate_pair_service,
)

SPECS = {s.table: s for s in (PAIR_SPEC, RENTAL_SPEC, DAMAGE_SPEC, PAIR_SERVICE_SPEC)}


# -- service layer ---------------------------------------------------
def report_damage(
    store: Store,
    rental_id: int,
    damage_kind: str,
    severity: int,
    reported_at: str,
    reported_by: str,
    notes: str = "",
) -> Record:
    """Assess damage; serious damage pulls the pair from service."""
    parse_ts(reported_at, "reported_at")
    rental = store.get("rentals", rental_id)
    with store.transaction():
        entry = store.create(
            "rental_damage_reports",
            {
                "rental_id": rental_id,
                "damage_kind": damage_kind,
                "severity": severity,
                "reported_at": reported_at,
                "reported_by": reported_by,
                "notes": notes,
            },
        )
        if severity >= SERIOUS_DAMAGE_SEVERITY:
            pair = store.get("skate_pairs", int(rental["pair_id"]))
            changes: Record = {"condition": "damaged"}
            if pair["status"] in ("available", "rented"):
                changes["status"] = "maintenance"
            store.update("skate_pairs", int(pair["id"]), changes)
            entry["pair_status"] = changes.get("status", pair["status"])
    return entry


def settle_damage(store: Store, report_id: int, at: str, waive: bool = False) -> Record:
    """Settle or waive an assessment at an explicit date (manager)."""
    parse_ts(at, "at")
    report = store.get("rental_damage_reports", report_id)
    if report["status"] != "assessed":
        raise ConflictError(f"damage report #{report_id} is {report['status']}")
    return store.transition(
        "rental_damage_reports",
        report_id,
        "waived" if waive else "settled",
        {"settled_at": at},
    )


def log_pair_service(
    store: Store, pair_id: int, serviced_at: str, work: str, technician: str, cost_cents: int
) -> Record:
    """Log pair service; next due computed from the work kind."""
    parse_ts(serviced_at, "serviced_at")
    return store.create(
        "skate_pair_service",
        {
            "pair_id": pair_id,
            "serviced_at": serviced_at,
            "work": work,
            "technician": technician,
            "cost_cents": cost_cents,
        },
    )


def service_due(store: Store, at: datetime) -> list[Record]:
    """Pairs whose latest service is past due at an explicit date."""
    latest: dict[int, Record] = {}
    for row in store.list("skate_pair_service", order="serviced_at"):
        latest[int(row["pair_id"])] = row
    rows: list[Record] = []
    for pair in store.list("skate_pairs", order="label"):
        if pair["status"] == "retired":
            continue
        last = latest.get(int(pair["id"]))
        if last is None:
            pair["last_service_at"] = None
            pair["next_due_at"] = None
            rows.append(pair)
        elif parse_ts(str(last["next_due_at"])) < at:
            pair["last_service_at"] = last["serviced_at"]
            pair["next_due_at"] = last["next_due_at"]
            pair["days_overdue"] = (at - parse_ts(str(last["next_due_at"]))).days
            rows.append(pair)
    return rows


def rental_summary(store: Store) -> Record:
    """Stock, damage money, and service cost for the manager."""
    pairs = store.list("skate_pairs")
    damage = store.list("rental_damage_reports")
    service = store.list("skate_pair_service")
    return {
        "pairs": len(pairs),
        "pairs_by_status": commands.counts_by(
            pairs, "status", ("available", "rented", "maintenance", "retired")
        ),
        "damage_reports": len(damage),
        "damage_assessed_cents": commands.total_cents(damage, "assessed_cents"),
        "damage_settled_cents": commands.sum_where(damage, "assessed_cents", "status", "settled"),
        "damage_open": commands.count_where(damage, "status", "assessed"),
        "service_rows": len(service),
        "service_cost_cents": commands.total_cents(service, "cost_cents"),
    }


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


@commands.options("rental_id", "damage_kind", "severity", "reported_at", "notes")
def damage_report(ctx: commands.Context, args: commands.Args) -> Record:
    """Assess rental damage; charge derived from kind and severity."""
    return report_damage(
        ctx.store,
        commands.require_int(args, "rental_id"),
        commands.require(args, "damage_kind"),
        commands.require_int(args, "severity"),
        commands.require(args, "reported_at"),
        ctx.actor.name,
        args.get("notes", ""),
    )


@commands.options("id", "at")
def damage_settle(ctx: commands.Context, args: commands.Args) -> Record:
    """Settle a damage assessment (manager)."""
    return settle_damage(ctx.store, commands.require_int(args, "id"), commands.require(args, "at"))


@commands.options("id", "at")
def damage_waive(ctx: commands.Context, args: commands.Args) -> Record:
    """Waive a damage assessment (manager)."""
    return settle_damage(
        ctx.store, commands.require_int(args, "id"), commands.require(args, "at"), waive=True
    )


@commands.options("pair_id", "serviced_at", "work", "technician", "cost_cents")
def service_log(ctx: commands.Context, args: commands.Args) -> Record:
    """Log pair service; next due computed."""
    return log_pair_service(
        ctx.store,
        commands.require_int(args, "pair_id"),
        commands.require(args, "serviced_at"),
        commands.require(args, "work"),
        commands.require(args, "technician"),
        commands.require_int(args, "cost_cents"),
    )


@commands.options("at")
def service_due_list(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Pairs past their service due date."""
    return service_due(ctx.store, commands.require_date(args, "at"))


@commands.options()
def summary(ctx: commands.Context, _args: commands.Args) -> Record:
    """Rental stock and damage summary (manager)."""
    return rental_summary(ctx.store)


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
