"""Domain layer for allotments: plots, tenancies, crops, and specs.

Split from ``allotments_services`` so the declarative half reads
separately from the transactional service functions;
``allotments`` wires the CLI. Areas are whole square metres,
harvests whole grams, water whole litres, cultivation shares
basis points, and rent integer cents.
"""

from __future__ import annotations

from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, require_computed, specs_of
from rinkline.units import basis_points as basis_points
from rinkline.units import grams_from_kg as grams_from_kg

SOILS = ("loam", "clay", "sandy", "chalk", "peat")
PLOT_STATUSES = ("vacant", "let", "resting", "retired")
TENANT_STATUSES = ("active", "suspended", "left")
TENANCY_STATUSES = ("active", "notice", "ended")
CROPS = (
    "potatoes",
    "beans",
    "peas",
    "courgettes",
    "tomatoes",
    "leeks",
    "cabbages",
    "carrots",
    "soft_fruit",
    "herbs",
)
# Row spacing in centimetres and expected yield grams per square
# metre, the site handbook stated once for quotes and validation.
CROP_SPACING_CM = {
    "potatoes": 60,
    "beans": 45,
    "peas": 30,
    "courgettes": 90,
    "tomatoes": 60,
    "leeks": 30,
    "cabbages": 45,
    "carrots": 15,
    "soft_fruit": 120,
    "herbs": 25,
}
CROP_YIELD_GRAMS_PER_M2 = {
    "potatoes": 3_000,
    "beans": 1_500,
    "peas": 900,
    "courgettes": 4_000,
    "tomatoes": 5_000,
    "leeks": 2_000,
    "cabbages": 3_500,
    "carrots": 2_500,
    "soft_fruit": 1_200,
    "herbs": 600,
}
PLANTING_STATUSES = ("growing", "harvested", "failed")
INSPECTION_RESULTS = ("pass", "warning", "fail")
RENT_CENTS_PER_M2_YEAR = 45
WATER_STANDING_CENTS_YEAR = 1_800
CULTIVATION_PASS_BP = 6_000
CULTIVATION_WARNING_BP = 4_000
MAX_TENANCY_YEARS = 10


def annual_rent_cents(area_m2: int, water_connected: bool) -> int:
    """Year's rent: per-metre rate plus the water standing charge."""
    if area_m2 < 1:
        raise ValidationError("area_m2 must be positive")
    rent = area_m2 * RENT_CENTS_PER_M2_YEAR
    return rent + WATER_STANDING_CENTS_YEAR if water_connected else rent


def plants_for_bed(crop: str, bed_length_cm: int, rows: int) -> int:
    """Plants a bed holds at the crop's row spacing."""
    if crop not in CROP_SPACING_CM:
        raise ValidationError(f"crop must be one of {', '.join(CROPS)}: {crop!r}")
    if bed_length_cm < 1 or rows < 1:
        raise ValidationError("bed_length_cm and rows must be positive")
    return bed_length_cm // CROP_SPACING_CM[crop] * rows


def expected_yield_grams(crop: str, area_m2: int) -> int:
    """Handbook yield for a planted area, whole grams."""
    if crop not in CROP_YIELD_GRAMS_PER_M2:
        raise ValidationError(f"crop must be one of {', '.join(CROPS)}: {crop!r}")
    if area_m2 < 1:
        raise ValidationError("area_m2 must be positive")
    return CROP_YIELD_GRAMS_PER_M2[crop] * area_m2


def yield_basis_points(harvested_grams: int, crop: str, area_m2: int) -> int:
    """Harvest against handbook expectation, basis points.

    A bumper year passes 10000, so this is a ratio, not a share;
    it is computed directly rather than through the share helper
    that refuses a part larger than its whole.
    """
    if harvested_grams < 0:
        raise ValidationError("harvested_grams must not be negative")
    return harvested_grams * 10_000 // expected_yield_grams(crop, area_m2)


def inspection_result(cultivated_bp: int, weeds_bp: int) -> str:
    """Pass, warning, or fail from cultivated and weed shares."""
    for name, value in (("cultivated_bp", cultivated_bp), ("weeds_bp", weeds_bp)):
        if not 0 <= value <= 10_000:
            raise ValidationError(f"{name} must sit 0-10000")
    if cultivated_bp + weeds_bp > 10_000:
        raise ValidationError("cultivated and weeds cannot pass the whole plot")
    if cultivated_bp >= CULTIVATION_PASS_BP and weeds_bp <= 2_000:
        return "pass"
    if cultivated_bp >= CULTIVATION_WARNING_BP:
        return "warning"
    return "fail"


def waiting_priority_points(years_waiting: int, distance_m: int, household_size: int) -> int:
    """Waiting-list points: time waited, nearness, household size."""
    if years_waiting < 0 or distance_m < 0 or household_size < 1:
        raise ValidationError("waiting inputs must not be negative")
    nearness = max(0, 20 - distance_m // 500)
    return years_waiting * 10 + nearness + min(household_size, 6) * 2


def _check_tenancy(store: Store, values: Record) -> None:
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "tenancy")
    if (ends - starts).days > MAX_TENANCY_YEARS * 366:
        raise ValidationError(f"a tenancy runs at most {MAX_TENANCY_YEARS} years")
    plot = store.get("allotment_plots", int(values["plot_id"]))
    expected = annual_rent_cents(int(plot["area_m2"]), bool(plot["water_connected"]))
    require_computed(values, "rent_cents_year", expected)
    if not creating(values):
        return
    tenant = store.get("allotment_tenants", int(values["tenant_id"]))
    if tenant["status"] != "active":
        raise ConflictError(f"tenant is {tenant['status']}")
    if plot["status"] != "vacant":
        raise ConflictError(f"plot {plot['code']!r} is {plot['status']}")
    held = store.count(
        "allotment_tenancies", {"tenant_id": tenant["id"], "status": ("active", "notice")}
    )
    if held >= 2:
        raise ConflictError("one tenant holds at most two plots")


def _check_planting(store: Store, values: Record) -> None:
    tenancy = store.get("allotment_tenancies", int(values["tenancy_id"]))
    plot = store.get("allotment_plots", int(tenancy["plot_id"]))
    if int(values["area_m2"]) > int(plot["area_m2"]):
        raise ValidationError(f"area_m2 passes the plot's {plot['area_m2']}m2")
    if values["status"] == "harvested" and not values.get("harvested_at"):
        raise ValidationError("a harvested planting states harvested_at")
    if not creating(values):
        return
    if tenancy["status"] != "active":
        raise ConflictError(f"tenancy is {tenancy['status']}")
    planted = store.sum_field(
        "allotment_plantings",
        "area_m2",
        {"tenancy_id": tenancy["id"], "status": "growing"},
    )
    if planted + int(values["area_m2"]) > int(plot["area_m2"]):
        raise ConflictError(f"plot holds {plot['area_m2']}m2; {planted}m2 already growing")


def _check_inspection(store: Store, values: Record) -> None:
    store.get("allotment_tenancies", int(values["tenancy_id"]))
    expected = inspection_result(int(values["cultivated_bp"]), int(values["weeds_bp"]))
    if str(values["result"]) != expected:
        raise ValidationError(f"result must be the computed {expected!r}")


def _check_water(store: Store, values: Record) -> None:
    store.get("allotment_plots", int(values["plot_id"]))
    if int(values["closing_litres"]) < int(values["opening_litres"]):
        raise ValidationError("closing_litres cannot sit below opening_litres")
    used = int(values["closing_litres"]) - int(values["opening_litres"])
    if int(values["used_litres"]) != used:
        raise ValidationError(f"used_litres must be the computed {used}")


PLOT_SPEC = spec(
    "allotment_plots",
    code=text(max_length=20),
    area_m2=count(minimum=10, maximum=2_000),
    soil=text(choices=SOILS),
    water_connected=flag(),
    shed=flag(),
    status=status("vacant", PLOT_STATUSES),
    unique=("code",),
    transitions={
        "vacant": ("let", "resting", "retired"),
        "let": ("vacant", "resting"),
        "resting": ("vacant", "retired"),
    },
)

TENANT_SPEC = spec(
    "allotment_tenants",
    name=text(),
    email=email("email"),
    household_size=count(minimum=1, maximum=12),
    distance_m=count(minimum=0, maximum=100_000),
    joined_at=stamp(),
    status=status("active", TENANT_STATUSES),
    unique=("email",),
    transitions={"active": ("suspended", "left"), "suspended": ("active", "left")},
)

TENANCY_SPEC = spec(
    "allotment_tenancies",
    plot_id=ref(),
    tenant_id=ref(),
    starts_at=stamp(),
    ends_at=stamp(),
    rent_cents_year=money(),
    status=status("active", TENANCY_STATUSES),
    transitions={"active": ("notice", "ended"), "notice": ("ended",)},
    validate=_check_tenancy,
)

PLANTING_SPEC = spec(
    "allotment_plantings",
    tenancy_id=ref(),
    crop=text(choices=CROPS),
    area_m2=count(minimum=1, maximum=2_000),
    sown_at=stamp(),
    harvested_at=stamp(required=False),
    harvested_grams=count(minimum=0, maximum=10_000_000, default=0),
    status=status("growing", PLANTING_STATUSES),
    transitions={"growing": ("harvested", "failed")},
    validate=_check_planting,
)

INSPECTION_SPEC = recorded_spec(
    "allotment_inspections",
    tenancy_id=ref(),
    inspected_at=stamp(),
    inspector_name=text(),
    cultivated_bp=count(minimum=0, maximum=10_000),
    weeds_bp=count(minimum=0, maximum=10_000),
    result=text(choices=INSPECTION_RESULTS),
    validate=_check_inspection,
)

WATER_SPEC = recorded_spec(
    "allotment_water_readings",
    plot_id=ref(),
    read_at=stamp(),
    opening_litres=count(minimum=0, maximum=100_000_000),
    closing_litres=count(minimum=0, maximum=100_000_000),
    used_litres=count(minimum=0, maximum=100_000_000),
    validate=_check_water,
)

SPECS = specs_of(PLOT_SPEC, TENANT_SPEC, TENANCY_SPEC, PLANTING_SPEC, INSPECTION_SPEC, WATER_SPEC)
