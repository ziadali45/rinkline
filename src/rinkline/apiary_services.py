"""Service layer for apiary: specs, pure rules, domain logic.

Split from ``apiary`` so the declarative and transactional
half reads separately from the CLI wiring; ``apiary``
re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, specs_of
from rinkline.units import grams_from_kg as grams_from_kg

HIVE_KINDS = ("national", "langstroth", "top_bar", "warre")
TREATMENT_KINDS = ("oxalic_acid", "thymol", "formic_acid", "queen_caging")
INSPECTION_DAYS = 14
VARROA_TREAT_BASIS_POINTS = 300
MIN_WINTER_STORES_GRAMS = 18_000
SUPER_CAPACITY_GRAMS = 12_000
HONEY_PRICE_FLOOR_CENTS_PER_KG = 800
QUEEN_STATES = ("laying", "virgin", "missing", "superseded")


def varroa_basis_points(mites: int, bees_sampled: int) -> int:
    """Mite share of a sampled bee count, exact basis points."""
    if bees_sampled < 1:
        raise ValidationError("bees_sampled must be positive")
    if mites < 0 or mites > bees_sampled:
        raise ValidationError("mites must sit inside the sample")
    return mites * 10_000 // bees_sampled


def treatment_due(mites: int, bees_sampled: int) -> bool:
    """Whether a mite count crosses the treatment threshold."""
    return varroa_basis_points(mites, bees_sampled) >= VARROA_TREAT_BASIS_POINTS


def honey_value_cents(grams: int, price_cents_per_kg: int) -> int:
    """Exact honey money from whole grams and a per-kilo price."""
    if grams < 1:
        raise ValidationError("grams must be positive")
    if price_cents_per_kg < HONEY_PRICE_FLOOR_CENTS_PER_KG:
        raise ValidationError(
            f"price_cents_per_kg under the {HONEY_PRICE_FLOOR_CENTS_PER_KG} floor is a giveaway"
        )
    return grams * price_cents_per_kg // 1_000


def inspection_due_at(last_inspected_at: str) -> str:
    """Next inspection date, exact days after the last one."""
    moment = parse_ts(last_inspected_at, "last_inspected_at") + timedelta(days=INSPECTION_DAYS)
    return format_ts(moment)


def winter_ready(stores_grams: int, queen_state: str) -> bool:
    """A colony winters only with stores and a laying queen."""
    if queen_state not in QUEEN_STATES:
        raise ValidationError(f"queen_state must be one of {', '.join(QUEEN_STATES)}")
    return stores_grams >= MIN_WINTER_STORES_GRAMS and queen_state == "laying"


def _hive(store: Store, hive_id: int) -> Record:
    return store.get("apiary_hives", hive_id)


def _check_hive(_store: Store, values: Record) -> None:
    if int(values["supers"]) < 1:
        raise ValidationError("a hive carries at least one super")


def _check_inspection(store: Store, values: Record) -> None:
    hive = _hive(store, int(values["hive_id"]))
    share = varroa_basis_points(int(values["mites"]), int(values["bees_sampled"]))
    expected = 1 if share >= VARROA_TREAT_BASIS_POINTS else 0
    if int(values["treatment_due"]) != expected:
        raise ValidationError(
            f"treatment_due must be the computed {expected}; mites are {share} basis points"
        )
    if creating(values) and hive["status"] != "active":
        raise ConflictError(f"hive {hive['label']!r} is {hive['status']}")
    if parse_ts(str(values["inspected_at"])) < parse_ts(str(hive["installed_at"])):
        raise ValidationError("inspected_at cannot precede installation")


def _check_treatment(store: Store, values: Record) -> None:
    hive = _hive(store, int(values["hive_id"]))
    if not creating(values):
        return
    if hive["status"] != "active":
        raise ConflictError(f"hive {hive['label']!r} is {hive['status']}")
    latest = store.latest(
        "apiary_inspections",
        where={"hive_id": hive["id"], "status": "recorded"},
        order="inspected_at",
    )
    if latest is None or not int(latest["treatment_due"]):
        raise ConflictError("treatment follows a mite count over the threshold, not the calendar")
    if parse_ts(str(values["treated_at"])) < parse_ts(str(latest["inspected_at"])):
        raise ValidationError("treated_at cannot precede the inspection that called for it")


def _check_harvest(store: Store, values: Record) -> None:
    hive = _hive(store, int(values["hive_id"]))
    expected = honey_value_cents(int(values["honey_grams"]), int(values["price_cents_per_kg"]))
    if int(values["value_cents"]) != expected:
        raise ValidationError(f"value_cents must be the computed {expected}")
    if int(values["honey_grams"]) > int(values["supers_taken"]) * SUPER_CAPACITY_GRAMS:
        raise ValidationError(
            f"one super holds at most {SUPER_CAPACITY_GRAMS} grams; the harvest overstates it"
        )
    if creating(values) and hive["status"] != "active":
        raise ConflictError(f"hive {hive['label']!r} is {hive['status']}")
    if int(values["stores_left_grams"]) < MIN_WINTER_STORES_GRAMS:
        raise ValidationError(
            f"harvest leaves {values['stores_left_grams']} grams; "
            f"the colony keeps {MIN_WINTER_STORES_GRAMS}"
        )


def _check_sale(store: Store, values: Record) -> None:
    expected = honey_value_cents(int(values["grams"]), int(values["price_cents_per_kg"]))
    if int(values["total_cents"]) != expected:
        raise ValidationError(f"total_cents must be the computed {expected}")
    if not creating(values):
        return
    harvested = store.sum_field("apiary_harvests", "honey_grams", {"status": "recorded"})
    sold = store.sum_field("apiary_sales", "grams", {"status": "recorded"})
    if sold + int(values["grams"]) > harvested:
        raise ConflictError(f"only {harvested - sold} grams of harvested honey remain to sell")


HIVE_SPEC = spec(
    "apiary_hives",
    label=text(max_length=40),
    kind=text(choices=HIVE_KINDS),
    location_label=text(max_length=80),
    supers=count(minimum=1, maximum=12),
    installed_at=stamp(),
    status=status("active", ("active", "dead", "removed")),
    unique=("label",),
    transitions={"active": ("dead", "removed")},
    validate=_check_hive,
)

INSPECTION_SPEC = recorded_spec(
    "apiary_inspections",
    hive_id=ref(),
    inspected_at=stamp(),
    inspector_name=text(),
    queen_state=text(choices=QUEEN_STATES),
    frames_of_bees=count(maximum=40),
    stores_grams=count(maximum=100_000),
    bees_sampled=count(minimum=1, maximum=10_000),
    mites=count(maximum=10_000),
    treatment_due=flag(),
    validate=_check_inspection,
)

TREATMENT_SPEC = recorded_spec(
    "apiary_treatments",
    hive_id=ref(),
    kind=text(choices=TREATMENT_KINDS),
    treated_at=stamp(),
    dose_grams=count(minimum=1, maximum=10_000),
    cost_cents=money(),
    treated_by=text(),
    validate=_check_treatment,
)

HARVEST_SPEC = recorded_spec(
    "apiary_harvests",
    hive_id=ref(),
    harvested_at=stamp(),
    supers_taken=count(minimum=1, maximum=12),
    honey_grams=count(minimum=1, maximum=200_000),
    stores_left_grams=count(maximum=100_000),
    price_cents_per_kg=money(),
    value_cents=money(),
    validate=_check_harvest,
)

SALE_SPEC = recorded_spec(
    "apiary_sales",
    buyer_name=text(),
    buyer_email=email("buyer_email"),
    grams=count(minimum=1, maximum=200_000),
    price_cents_per_kg=money(),
    total_cents=money(),
    sold_at=stamp(),
    validate=_check_sale,
)

SPECS = specs_of(HIVE_SPEC, INSPECTION_SPEC, TREATMENT_SPEC, HARVEST_SPEC, SALE_SPEC)


def record_inspection(
    store: Store,
    hive_id: int,
    inspected_at: str,
    inspector_name: str,
    queen_state: str,
    frames_of_bees: int,
    stores_grams: int,
    bees_sampled: int,
    mites: int,
) -> Record:
    """Inspect a hive; the treatment verdict is computed from mites."""
    row = store.add(
        "apiary_inspections",
        hive_id=hive_id,
        inspected_at=inspected_at,
        inspector_name=inspector_name,
        queen_state=queen_state,
        frames_of_bees=frames_of_bees,
        stores_grams=stores_grams,
        bees_sampled=bees_sampled,
        mites=mites,
        treatment_due=1 if treatment_due(mites, bees_sampled) else 0,
    )
    row["varroa_basis_points"] = varroa_basis_points(mites, bees_sampled)
    row["winter_ready"] = winter_ready(stores_grams, queen_state)
    return row


def harvest_honey(
    store: Store,
    hive_id: int,
    harvested_at: str,
    supers_taken: int,
    honey_grams: int,
    stores_left_grams: int,
    price_cents_per_kg: int,
) -> Record:
    """Harvest supers, leaving the colony its winter stores."""
    return store.add(
        "apiary_harvests",
        hive_id=hive_id,
        harvested_at=harvested_at,
        supers_taken=supers_taken,
        honey_grams=honey_grams,
        stores_left_grams=stores_left_grams,
        price_cents_per_kg=price_cents_per_kg,
        value_cents=honey_value_cents(honey_grams, price_cents_per_kg),
    )


def sell_honey(
    store: Store,
    buyer_name: str,
    buyer_email: str,
    grams: int,
    price_cents_per_kg: int,
    sold_at: str,
) -> Record:
    """Sell harvested honey; stock and money are exact."""
    row = store.add(
        "apiary_sales",
        buyer_name=buyer_name,
        buyer_email=buyer_email,
        grams=grams,
        price_cents_per_kg=price_cents_per_kg,
        total_cents=honey_value_cents(grams, price_cents_per_kg),
        sold_at=sold_at,
    )
    harvested = store.sum_field("apiary_harvests", "honey_grams", {"status": "recorded"})
    sold = store.sum_field("apiary_sales", "grams", {"status": "recorded"})
    row["stock_left_grams"] = harvested - sold
    return row


def inspection_due_list(store: Store, at: datetime) -> list[Record]:
    """Active hives past their inspection date at an explicit date."""
    rows: list[Record] = []
    latest = store.latest_by(
        "apiary_inspections", "hive_id", "inspected_at", where={"status": "recorded"}
    )
    for hive in store.list("apiary_hives", where={"status": "active"}, order="label"):
        seen = latest.get(hive["id"])
        base = str(seen["inspected_at"]) if seen else str(hive["installed_at"])
        due = inspection_due_at(base)
        if parse_ts(due) < at:
            rows.append(
                {
                    "label": hive["label"],
                    "last_inspected_at": seen["inspected_at"] if seen else None,
                    "due_at": due,
                    "days_overdue": (at - parse_ts(due)).days,
                }
            )
    return rows


def hive_position(store: Store, hive_id: int) -> Record:
    """Inspections, treatments, harvests, and winter state for a hive."""
    hive = _hive(store, hive_id)
    latest = store.latest(
        "apiary_inspections",
        where={"hive_id": hive_id, "status": "recorded"},
        order="inspected_at",
    )
    return {
        "hive_id": hive_id,
        "label": hive["label"],
        "status": hive["status"],
        "inspections": store.count(
            "apiary_inspections", {"hive_id": hive_id, "status": "recorded"}
        ),
        "queen_state": latest["queen_state"] if latest else None,
        "winter_ready": bool(
            latest and winter_ready(int(latest["stores_grams"]), str(latest["queen_state"]))
        ),
        "treatment_due": bool(latest and int(latest["treatment_due"])),
        "treatments": store.count("apiary_treatments", {"hive_id": hive_id, "status": "recorded"}),
        "treatment_cost_cents": store.sum_field(
            "apiary_treatments", "cost_cents", {"hive_id": hive_id, "status": "recorded"}
        ),
        "honey_grams": store.sum_field(
            "apiary_harvests", "honey_grams", {"hive_id": hive_id, "status": "recorded"}
        ),
        "honey_value_cents": store.sum_field(
            "apiary_harvests", "value_cents", {"hive_id": hive_id, "status": "recorded"}
        ),
    }


def apiary_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Inspections, treatments, honey, and sales over a window."""
    window = store.window(start, end)
    return {
        "hives_active": store.count("apiary_hives", {"status": "active"}),
        "inspections": window.count("apiary_inspections", "inspected_at", status="recorded"),
        "treatments_due": window.count(
            "apiary_inspections", "inspected_at", status="recorded", treatment_due=1
        ),
        "treatments": window.count("apiary_treatments", "treated_at", status="recorded"),
        "treatment_cost_cents": window.total(
            "apiary_treatments", "cost_cents", "treated_at", status="recorded"
        ),
        "honey_grams": window.total(
            "apiary_harvests", "honey_grams", "harvested_at", status="recorded"
        ),
        "sales_cents": window.total("apiary_sales", "total_cents", "sold_at", status="recorded"),
        "stock_left_grams": store.sum_field(
            "apiary_harvests", "honey_grams", {"status": "recorded"}
        )
        - store.sum_field("apiary_sales", "grams", {"status": "recorded"}),
    }


def quote_honey(grams: int, price_cents_per_kg: int, mites: int, bees_sampled: int) -> Record:
    """Honey money and mite verdict for a sample (viewer-safe)."""
    return {
        "grams": grams,
        "value_cents": honey_value_cents(grams, price_cents_per_kg),
        "varroa_basis_points": varroa_basis_points(mites, bees_sampled),
        "treatment_due": treatment_due(mites, bees_sampled),
    }
