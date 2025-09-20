"""Service layer for grease interceptors: transactional domain logic.

Constants, pure rules, validators, and specs live in
``grease_interceptors_domain``; this module keeps the functions that read
and write through the store and re-exports the domain names
existing callers import from here.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ValidationError
from rinkline.grease_interceptors_domain import CALLOUT_FLOOR_CENTS as CALLOUT_FLOOR_CENTS
from rinkline.grease_interceptors_domain import (
    CONSENT_LIMIT_MG_PER_LITRE as CONSENT_LIMIT_MG_PER_LITRE,
)
from rinkline.grease_interceptors_domain import DUE_FILL_BASIS_POINTS as DUE_FILL_BASIS_POINTS
from rinkline.grease_interceptors_domain import LOCATIONS as LOCATIONS
from rinkline.grease_interceptors_domain import READING_SPEC as READING_SPEC
from rinkline.grease_interceptors_domain import SAMPLE_SPEC as SAMPLE_SPEC
from rinkline.grease_interceptors_domain import SERVICE_SPEC as SERVICE_SPEC
from rinkline.grease_interceptors_domain import SPECS as SPECS
from rinkline.grease_interceptors_domain import SURCHARGE_CENTS_PER_MG as SURCHARGE_CENTS_PER_MG
from rinkline.grease_interceptors_domain import TRAP_KINDS as TRAP_KINDS
from rinkline.grease_interceptors_domain import TRAP_SPEC as TRAP_SPEC
from rinkline.grease_interceptors_domain import TRAP_STATUSES as TRAP_STATUSES
from rinkline.grease_interceptors_domain import breach_surcharge_cents as breach_surcharge_cents
from rinkline.grease_interceptors_domain import emptying_fee_cents as emptying_fee_cents
from rinkline.grease_interceptors_domain import fill_basis_points as fill_basis_points
from rinkline.grease_interceptors_domain import service_due as service_due
from rinkline.store import Record, Store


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
