"""Domain layer for grease interceptors: constants, pure rules, validators, specs.

Split from ``grease_interceptors_services`` so the declarative half (what the
tables are and which writes refuse) reads separately from the
transactional service functions; the services module re-exports
these names for existing callers.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, specs_of
from rinkline.units import basis_points

TRAP_KINDS = ("passive", "automatic", "biological")
LOCATIONS = ("main_kitchen", "concessions", "cafe", "function_room")
DUE_FILL_BASIS_POINTS = 2_500
CONSENT_LIMIT_MG_PER_LITRE = 100
SURCHARGE_CENTS_PER_MG = 25
CALLOUT_FLOOR_CENTS = 12_000
TRAP_STATUSES = ("in_service", "due", "out_of_service", "retired")


def fill_basis_points(fat_depth_mm: int, working_depth_mm: int) -> int:
    """Fat layer as basis points of the trap's working depth."""
    if fat_depth_mm > working_depth_mm:
        raise ValidationError("fat depth cannot pass the working depth")
    return basis_points(fat_depth_mm, working_depth_mm, "working_depth_mm")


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
