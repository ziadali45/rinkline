"""Grease interceptors: fat depth, servicing, and disposal proof.

Rules unique to this slice:
- A trap is serviced on measured fat depth, not on hope: when
  the fat and solids layer passes a quarter of the working
  depth in basis points, the trap is due, and a reading at or
  over that line moves it out of service until it is emptied.
- Emptying is weighed in whole grams of waste removed and
  priced per kilogram with a call-out floor; the waste leaves
  under a manifest reference, because fat poured into a drain
  at midnight is still the rink's fat in the morning.
- A service that removes more waste than the trap can hold is
  refused, as is a manifest reference already used, so one
  tanker visit cannot paper over two traps.
- Kitchen discharge is sampled for fat in milligrams per litre;
  a sample over the consent limit records a breach and the
  surcharge is exact cents per milligram over, per day sampled,
  so a dirty kitchen pays by measurement, not by argument.
- Servicing intervals are explicit: the next due date is the
  service date plus the trap's interval days, and an overdue
  list is judged against a stated date, never the wall clock.
- Contractor contacts, manifests, and surcharge money are
  sensitive: traps, services, samples, and the summary need a
  manager. Recording a depth reading is operator work; the
  catalogue and the fill quote are viewer-safe.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, specs_of

TRAP_KINDS = ("passive", "automatic", "biological")
LOCATIONS = ("main_kitchen", "concessions", "cafe", "function_room")
DUE_FILL_BASIS_POINTS = 2_500
CONSENT_LIMIT_MG_PER_LITRE = 100
SURCHARGE_CENTS_PER_MG = 25
CALLOUT_FLOOR_CENTS = 12_000
TRAP_STATUSES = ("in_service", "due", "out_of_service", "retired")


def fill_basis_points(fat_depth_mm: int, working_depth_mm: int) -> int:
    """Fat layer as basis points of the trap's working depth."""
    if working_depth_mm < 1:
        raise ValidationError("working_depth_mm must be positive")
    if fat_depth_mm < 0:
        raise ValidationError("fat_depth_mm must not be negative")
    if fat_depth_mm > working_depth_mm:
        raise ValidationError("fat depth cannot pass the working depth")
    return fat_depth_mm * 10_000 // working_depth_mm


def service_due(fat_depth_mm: int, working_depth_mm: int) -> bool:
    """Due at or over the quarter-depth fat line."""
    return fill_basis_points(fat_depth_mm, working_depth_mm) >= DUE_FILL_BASIS_POINTS


def emptying_fee_cents(price_per_kg_cents: int, waste_grams: int) -> int:
    """Weighed emptying fee with a call-out floor, exact cents."""
    if price_per_kg_cents < 1:
        raise ValidationError("price_per_kg_cents must be positive")
    if waste_grams < 1:
        raise ValidationError("waste_grams must be positive")
    weighed = (price_per_kg_cents * waste_grams + 999) // 1_000
    return max(CALLOUT_FLOOR_CENTS, weighed)


def breach_surcharge_cents(fat_mg_per_litre: int) -> int:
    """Surcharge for one sampled day over the consent limit."""
    if fat_mg_per_litre < 0:
        raise ValidationError("fat_mg_per_litre must not be negative")
    over = fat_mg_per_litre - CONSENT_LIMIT_MG_PER_LITRE
    return over * SURCHARGE_CENTS_PER_MG if over > 0 else 0


def _check_trap(_store: Store, values: Record) -> None:
    if int(values["capacity_litres"]) < 10:
        raise ValidationError("a grease trap under 10 litres is a bucket, not a trap")


def _check_reading(store: Store, values: Record) -> None:
    if not creating(values):
        return
    trap = store.get_in(
        "grease_traps", int(values["trap_id"]), ("in_service", "due"), "grease trap"
    )
    expected = fill_basis_points(int(values["fat_depth_mm"]), int(trap["working_depth_mm"]))
    if int(values["fill_basis_points"]) != expected:
        raise ValidationError(f"fill_basis_points must be the computed {expected}")
    if parse_ts(str(values["read_at"])) < parse_ts(str(trap["installed_at"])):
        raise ValidationError("reading predates the trap being installed")


def _check_service(store: Store, values: Record) -> None:
    if not creating(values):
        return
    trap = store.get_in(
        "grease_traps",
        int(values["trap_id"]),
        ("in_service", "due", "out_of_service"),
        "grease trap",
    )
    serviced = parse_ts(str(values["serviced_at"]), "serviced_at")
    if serviced < parse_ts(str(trap["installed_at"])):
        raise ValidationError("service predates the trap being installed")
    capacity_grams = int(trap["capacity_litres"]) * 1_000
    if int(values["waste_grams"]) > capacity_grams:
        raise ConflictError(
            f"waste {values['waste_grams']} grams passes the trap capacity "
            f"{capacity_grams} grams; the tanker weighed another trap"
        )
    expected_fee = emptying_fee_cents(int(trap["price_per_kg_cents"]), int(values["waste_grams"]))
    if int(values["fee_cents"]) != expected_fee:
        raise ValidationError(f"fee_cents must be the computed {expected_fee}")
    promised = format_ts(serviced + timedelta(days=int(trap["interval_days"])))
    if str(values["next_due_at"]) != promised:
        raise ValidationError(f"next_due_at must be the computed {promised}")
    for other in store.list("grease_services", where={"status": "recorded"}):
        if other["manifest_ref"] == values["manifest_ref"]:
            raise ConflictError(
                f"manifest {values['manifest_ref']!r} already papers service #{other['id']}"
            )


def _check_sample(store: Store, values: Record) -> None:
    if not creating(values):
        return
    trap = store.get("grease_traps", int(values["trap_id"]))
    if parse_ts(str(values["sampled_at"])) < parse_ts(str(trap["installed_at"])):
        raise ValidationError("sample predates the trap being installed")
    expected = breach_surcharge_cents(int(values["fat_mg_per_litre"]))
    if int(values["surcharge_cents"]) != expected:
        raise ValidationError(f"surcharge_cents must be the computed {expected}")


TRAP_SPEC = spec(
    "grease_traps",
    label=text(max_length=60),
    kind=text(choices=TRAP_KINDS),
    location=text(choices=LOCATIONS),
    capacity_litres=count(minimum=10, maximum=20_000),
    working_depth_mm=count(minimum=100, maximum=5_000),
    interval_days=count(minimum=7, maximum=365),
    price_per_kg_cents=money(maximum=100_000),
    contractor_email=email(),
    installed_at=stamp(),
    status=status("in_service", TRAP_STATUSES),
    transitions={
        "in_service": ("due", "out_of_service", "retired"),
        "due": ("in_service", "out_of_service", "retired"),
        "out_of_service": ("in_service", "retired"),
    },
    unique=("label",),
    validate=_check_trap,
)

READING_SPEC = recorded_spec(
    "grease_readings",
    trap_id=ref(),
    read_at=stamp(),
    fat_depth_mm=count(maximum=5_000),
    fill_basis_points=count(maximum=10_000),
    reader_name=text(max_length=80),
    validate=_check_reading,
)

SERVICE_SPEC = recorded_spec(
    "grease_services",
    trap_id=ref(),
    serviced_at=stamp(),
    waste_grams=count(minimum=1, maximum=20_000_000),
    manifest_ref=text(max_length=60),
    fee_cents=money(),
    next_due_at=stamp(),
    validate=_check_service,
)

SAMPLE_SPEC = recorded_spec(
    "grease_samples",
    trap_id=ref(),
    sampled_at=stamp(),
    fat_mg_per_litre=count(maximum=100_000),
    surcharge_cents=money(default=0),
    lab_ref=text(max_length=60),
    validate=_check_sample,
)

SPECS = specs_of(TRAP_SPEC, READING_SPEC, SERVICE_SPEC, SAMPLE_SPEC)


def record_reading(
    store: Store, trap_id: int, read_at: str, fat_depth_mm: int, reader_name: str
) -> Record:
    """Record a fat depth; crossing the line marks the trap due."""
    trap = store.get("grease_traps", trap_id)
    fill = fill_basis_points(fat_depth_mm, int(trap["working_depth_mm"]))
    with store.transaction():
        row = store.add(
            "grease_readings",
            trap_id=trap_id,
            read_at=read_at,
            fat_depth_mm=fat_depth_mm,
            fill_basis_points=fill,
            reader_name=reader_name,
        )
        if fill >= DUE_FILL_BASIS_POINTS and trap["status"] == "in_service":
            store.transition("grease_traps", trap_id, "due")
    row["due"] = fill >= DUE_FILL_BASIS_POINTS
    row["trap_status"] = store.get("grease_traps", trap_id)["status"]
    return row


def service_trap(
    store: Store, trap_id: int, serviced_at: str, waste_grams: int, manifest_ref: str
) -> Record:
    """Empty a trap under a manifest; fee and next due computed."""
    trap = store.get("grease_traps", trap_id)
    serviced = parse_ts(serviced_at, "serviced_at")
    with store.transaction():
        row = store.add(
            "grease_services",
            trap_id=trap_id,
            serviced_at=serviced_at,
            waste_grams=waste_grams,
            manifest_ref=manifest_ref,
            fee_cents=emptying_fee_cents(int(trap["price_per_kg_cents"]), waste_grams),
            next_due_at=format_ts(serviced + timedelta(days=int(trap["interval_days"]))),
        )
        if trap["status"] in ("due", "out_of_service"):
            store.transition("grease_traps", trap_id, "in_service")
    row["trap_status"] = store.get("grease_traps", trap_id)["status"]
    return row


def record_sample(
    store: Store, trap_id: int, sampled_at: str, fat_mg_per_litre: int, lab_ref: str
) -> Record:
    """Record a discharge sample; breach surcharge is computed."""
    row = store.add(
        "grease_samples",
        trap_id=trap_id,
        sampled_at=sampled_at,
        fat_mg_per_litre=fat_mg_per_litre,
        surcharge_cents=breach_surcharge_cents(fat_mg_per_litre),
        lab_ref=lab_ref,
    )
    row["breach"] = fat_mg_per_litre > CONSENT_LIMIT_MG_PER_LITRE
    row["consent_limit_mg_per_litre"] = CONSENT_LIMIT_MG_PER_LITRE
    return row


def overdue_traps(store: Store, at: datetime) -> list[Record]:
    """Traps past their service interval at a stated date."""
    rows: list[Record] = []
    for trap in store.list("grease_traps"):
        if trap["status"] in ("retired", "out_of_service"):
            continue
        services = store.list(
            "grease_services",
            where={"trap_id": trap["id"], "status": "recorded"},
            order="serviced_at",
        )
        if services:
            due_at = parse_ts(str(services[-1]["next_due_at"]))
        else:
            due_at = parse_ts(str(trap["installed_at"])) + timedelta(
                days=int(trap["interval_days"])
            )
        if at > due_at:
            rows.append(
                {
                    "trap_id": trap["id"],
                    "label": trap["label"],
                    "location": trap["location"],
                    "status": trap["status"],
                    "due_at": format_ts(due_at),
                    "days_overdue": (at - due_at).days,
                }
            )
    return rows


def trap_position(store: Store, trap_id: int) -> Record:
    """Readings, services, waste, and surcharges for one trap."""
    trap = store.get("grease_traps", trap_id)
    readings = store.list(
        "grease_readings", where={"trap_id": trap_id, "status": "recorded"}, order="read_at"
    )
    services = store.list(
        "grease_services", where={"trap_id": trap_id, "status": "recorded"}, order="serviced_at"
    )
    samples = store.list("grease_samples", where={"trap_id": trap_id, "status": "recorded"})
    return {
        "trap_id": trap_id,
        "label": trap["label"],
        "location": trap["location"],
        "status": trap["status"],
        "readings": len(readings),
        "latest_fill_basis_points": readings[-1]["fill_basis_points"] if readings else None,
        "services": len(services),
        "waste_grams": commands.total_cents(services, "waste_grams"),
        "fees_cents": commands.total_cents(services, "fee_cents"),
        "next_due_at": services[-1]["next_due_at"] if services else None,
        "samples": len(samples),
        "breaches": sum(
            1 for row in samples if int(row["fat_mg_per_litre"]) > CONSENT_LIMIT_MG_PER_LITRE
        ),
        "surcharges_cents": commands.total_cents(samples, "surcharge_cents"),
    }


def grease_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Readings, emptying, and breach money over a window."""
    readings = store.between("grease_readings", "read_at", start, end, where={"status": "recorded"})
    services = store.between(
        "grease_services", "serviced_at", start, end, where={"status": "recorded"}
    )
    samples = store.between(
        "grease_samples", "sampled_at", start, end, where={"status": "recorded"}
    )
    traps = store.list("grease_traps")
    return {
        "traps": len(traps),
        "traps_by_status": commands.counts_by(traps, "status", TRAP_STATUSES),
        "readings": len(readings),
        "readings_due": sum(
            1 for row in readings if int(row["fill_basis_points"]) >= DUE_FILL_BASIS_POINTS
        ),
        "services": len(services),
        "waste_grams": commands.total_cents(services, "waste_grams"),
        "fees_cents": commands.total_cents(services, "fee_cents"),
        "samples": len(samples),
        "surcharges_cents": commands.total_cents(samples, "surcharge_cents"),
    }


def quote_fill(fat_depth_mm: int, working_depth_mm: int) -> Record:
    """Fill share and due answer for a measured depth (viewer)."""
    fill = fill_basis_points(fat_depth_mm, working_depth_mm)
    return {
        "fat_depth_mm": fat_depth_mm,
        "working_depth_mm": working_depth_mm,
        "fill_basis_points": fill,
        "due_fill_basis_points": DUE_FILL_BASIS_POINTS,
        "due": fill >= DUE_FILL_BASIS_POINTS,
    }


def sample_trend(store: Store, trap_id: int) -> Record:
    """Discharge trend for one trap: latest, worst, and mean.

    A single clean sample after a breach is luck; the mean over
    every recorded sample and the breach count say whether the
    kitchen actually changed its habits.
    """
    trap = store.get("grease_traps", trap_id)
    samples = store.list(
        "grease_samples", where={"trap_id": trap_id, "status": "recorded"}, order="sampled_at"
    )
    levels = [int(row["fat_mg_per_litre"]) for row in samples]
    return {
        "trap_id": trap_id,
        "label": trap["label"],
        "samples": len(samples),
        "latest_mg_per_litre": levels[-1] if levels else None,
        "worst_mg_per_litre": max(levels) if levels else None,
        "mean_mg_per_litre_tenths": sum(levels) * 10 // len(levels) if levels else 0,
        "breaches": sum(1 for level in levels if level > CONSENT_LIMIT_MG_PER_LITRE),
        "consent_limit_mg_per_litre": CONSENT_LIMIT_MG_PER_LITRE,
    }


def location_position(store: Store, location: str) -> Record:
    """Traps, waste, and breach money for one kitchen location.

    The concessions stand and the main kitchen blame each
    other for every surcharge; per-location totals settle it
    from the manifest and lab rows.
    """
    if location not in LOCATIONS:
        raise ValidationError(f"unknown location {location!r}")
    traps = store.list("grease_traps", where={"location": location})
    trap_ids = {int(row["id"]) for row in traps}
    services = [
        row
        for row in store.list("grease_services", where={"status": "recorded"})
        if int(row["trap_id"]) in trap_ids
    ]
    samples = [
        row
        for row in store.list("grease_samples", where={"status": "recorded"})
        if int(row["trap_id"]) in trap_ids
    ]
    return {
        "location": location,
        "traps": len(traps),
        "traps_due": commands.count_where(traps, "status", "due"),
        "services": len(services),
        "waste_grams": commands.total_cents(services, "waste_grams"),
        "fees_cents": commands.total_cents(services, "fee_cents"),
        "samples": len(samples),
        "breaches": sum(
            1 for row in samples if int(row["fat_mg_per_litre"]) > CONSENT_LIMIT_MG_PER_LITRE
        ),
        "surcharges_cents": commands.total_cents(samples, "surcharge_cents"),
    }


catalogue = commands.catalogue_of(
    trap_kinds=TRAP_KINDS,
    locations=LOCATIONS,
    due_fill_basis_points=DUE_FILL_BASIS_POINTS,
    consent_limit_mg_per_litre=CONSENT_LIMIT_MG_PER_LITRE,
)
quote = commands.calculator(quote_fill, "fat_depth_mm:int", "working_depth_mm:int")
list_traps = commands.lister("grease_traps", order="label", filters=("location", "status"))
add_trap = commands.creator(
    "grease_traps",
    (
        "label",
        "kind",
        "location",
        "capacity_litres",
        "working_depth_mm",
        "interval_days",
        "price_per_kg_cents",
        "contractor_email",
        "installed_at",
    ),
)
retire_trap = commands.transitioner("grease_traps", "retired")
reading = commands.delegate(
    record_reading, "trap_id:int", "read_at:datestr", "fat_depth_mm:int", "@actor"
)
list_readings = commands.lister(
    "grease_readings", order="read_at", filters=("status",), int_filters=("trap_id",)
)
service = commands.delegate(
    service_trap, "trap_id:int", "serviced_at:datestr", "waste_grams:int", "manifest_ref"
)
list_services = commands.lister(
    "grease_services", order="serviced_at", filters=("status",), int_filters=("trap_id",)
)
sample = commands.delegate(
    record_sample, "trap_id:int", "sampled_at:datestr", "fat_mg_per_litre:int", "lab_ref"
)
overdue = commands.delegate(overdue_traps, "at:date")
trend = commands.delegate(sample_trend, "trap_id:int")
position = commands.delegate(trap_position, "trap_id:int")
location = commands.delegate(location_position, "location")
summary = commands.delegate(grease_summary, "window")

COMMANDS = commands.registry(
    "greasetraps",
    ("catalogue", "Trap kinds, locations, consent limit.", catalogue),
    ("quote", "Fill share and due answer by depth.", quote),
    ("traps", "Grease trap register (manager).", list_traps),
    ("trap-add", "Register a grease trap (manager).", add_trap),
    ("trap-retire", "Retire a grease trap (manager).", retire_trap),
    ("reading", "Record a fat depth reading.", reading),
    ("readings", "Reading register (manager).", list_readings),
    ("service", "Empty a trap under a manifest (manager).", service),
    ("services", "Service and manifest register (manager).", list_services),
    ("sample", "Record a discharge sample (manager).", sample),
    ("overdue", "Traps past interval at a date (manager).", overdue),
    ("trend", "Discharge sample trend for a trap (manager).", trend),
    ("position", "One trap's readings and waste (manager).", position),
    ("location", "One location's traps and surcharges (manager).", location),
    ("summary", "Grease summary over a window (manager).", summary),
)
