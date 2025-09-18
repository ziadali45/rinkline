"""Service layer for apiary: transactional domain logic.

Constants, pure rules, validators, and specs live in
``apiary_domain``; this module keeps the functions that read
and write through the store and re-exports the domain names
existing callers import from here.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.apiary_domain import HARVEST_SPEC as HARVEST_SPEC
from rinkline.apiary_domain import HIVE_KINDS as HIVE_KINDS
from rinkline.apiary_domain import HIVE_SPEC as HIVE_SPEC
from rinkline.apiary_domain import HONEY_PRICE_FLOOR_CENTS_PER_KG as HONEY_PRICE_FLOOR_CENTS_PER_KG
from rinkline.apiary_domain import INSPECTION_DAYS as INSPECTION_DAYS
from rinkline.apiary_domain import INSPECTION_SPEC as INSPECTION_SPEC
from rinkline.apiary_domain import MIN_WINTER_STORES_GRAMS as MIN_WINTER_STORES_GRAMS
from rinkline.apiary_domain import QUEEN_STATES as QUEEN_STATES
from rinkline.apiary_domain import SALE_SPEC as SALE_SPEC
from rinkline.apiary_domain import SPECS as SPECS
from rinkline.apiary_domain import SUPER_CAPACITY_GRAMS as SUPER_CAPACITY_GRAMS
from rinkline.apiary_domain import TREATMENT_KINDS as TREATMENT_KINDS
from rinkline.apiary_domain import TREATMENT_SPEC as TREATMENT_SPEC
from rinkline.apiary_domain import VARROA_TREAT_BASIS_POINTS as VARROA_TREAT_BASIS_POINTS
from rinkline.apiary_domain import _hive
from rinkline.apiary_domain import honey_value_cents as honey_value_cents
from rinkline.apiary_domain import inspection_due_at as inspection_due_at
from rinkline.apiary_domain import treatment_due as treatment_due
from rinkline.apiary_domain import varroa_basis_points as varroa_basis_points
from rinkline.apiary_domain import winter_ready as winter_ready
from rinkline.dates import parse_ts
from rinkline.store import Record, Store
from rinkline.units import grams_from_kg as grams_from_kg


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
