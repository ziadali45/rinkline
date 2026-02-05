"""Service layer for rentals: specs, damage, and pair service logic.

Split from ``rentals`` so the declarative and transactional half
reads separately from the CLI wiring; ``rentals`` re-exports these
names for existing callers. Sizing and rent/return stay in
``skate_fitting`` as before.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.skate_fitting import check_size_eu
from rinkline.store import Field, Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating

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
    """Pairs whose latest service is past due at an explicit date.

    The latest service per pair is ranked in SQL (serviced_at, id
    breaking ties as the old fold's last write did) and the due
    predicate is a bound comparison, so only due or never-serviced
    non-retired pairs leave the database, ordered by label.
    """
    cursor = store.conn.execute(
        "SELECT pairs.*, latest.serviced_at AS last_service_at,"
        " latest.next_due_at AS next_due_at FROM skate_pairs AS pairs"
        " LEFT JOIN (SELECT *, ROW_NUMBER() OVER (PARTITION BY pair_id"
        " ORDER BY serviced_at DESC, id DESC) AS _rank"
        " FROM skate_pair_service) AS latest"
        " ON latest.pair_id = pairs.id AND latest._rank = 1"
        " WHERE pairs.status != ?"
        " AND (latest.id IS NULL OR latest.next_due_at < ?)"
        " ORDER BY pairs.label",
        ("retired", format_ts(at)),
    )
    rows: list[Record] = []
    for row in cursor:
        pair = dict(row)
        if pair["next_due_at"] is not None:
            pair["days_overdue"] = (at - parse_ts(str(pair["next_due_at"]))).days
        rows.append(pair)
    return rows


def rental_summary(store: Store) -> Record:
    """Stock, damage money, and service cost for the manager."""
    # Every figure is a bound-parameter SQL aggregate; no stock,
    # damage, or service table loads into Python to be counted.
    return {
        "pairs": store.count("skate_pairs"),
        "pairs_by_status": store.group_counts(
            "skate_pairs", "status", choices=("available", "rented", "maintenance", "retired")
        ),
        "damage_reports": store.count("rental_damage_reports"),
        "damage_assessed_cents": store.sum_field("rental_damage_reports", "assessed_cents"),
        "damage_settled_cents": store.sum_field(
            "rental_damage_reports", "assessed_cents", {"status": "settled"}
        ),
        "damage_open": store.count("rental_damage_reports", {"status": "assessed"}),
        "service_rows": store.count("skate_pair_service"),
        "service_cost_cents": store.sum_field("skate_pair_service", "cost_cents"),
    }
