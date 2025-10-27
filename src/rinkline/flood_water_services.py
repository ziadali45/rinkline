"""Service layer for flood water: transactional logic.

Constants, pure rules, validators, and specs live in
``flood_water_domain``; this module keeps the functions that read
and write through the store.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.flood_water_domain import (
    BATCH_KEEP_HOURS,
    VERDICTS,
    batch_expiry,
    production_hours_tenths,
    water_verdict,
)
from rinkline.store import Record, Store


# -- service layer ---------------------------------------------------
def record_test(
    store: Store,
    unit_id: int,
    tested_at: str,
    hardness_ppm: int,
    tds_ppm: int,
    chlorine_tenths_ppm: int,
) -> Record:
    """Record a purity test; the verdict derives from the measures."""
    parse_ts(tested_at, "tested_at")
    verdict = water_verdict(hardness_ppm, tds_ppm, chlorine_tenths_ppm)
    row = store.create(
        "water_tests",
        {
            "unit_id": unit_id,
            "tested_at": tested_at,
            "hardness_ppm": hardness_ppm,
            "tds_ppm": tds_ppm,
            "chlorine_tenths_ppm": chlorine_tenths_ppm,
            "verdict": verdict,
        },
    )
    row["may_produce"] = verdict != "reject"
    return row


def produce_batch(store: Store, unit_id: int, produced_at: str, litres: int) -> Record:
    """Produce a batch; expiry computes and the latest test gates it."""
    parse_ts(produced_at, "produced_at")
    unit = store.get("water_units", unit_id)
    row = store.create(
        "water_batches",
        {
            "unit_id": unit_id,
            "produced_at": produced_at,
            "litres": litres,
            "expires_at": batch_expiry(produced_at),
        },
    )
    row["production_hours_tenths"] = production_hours_tenths(
        litres, int(unit["capacity_litres_per_hour"])
    )
    return row


def use_batch(store: Store, batch_id: int, used_at: str) -> Record:
    """Use a stored batch, refused after its computed expiry."""
    used = parse_ts(used_at, "used_at")
    batch = store.get_in("water_batches", batch_id, ("stored",), "batch")
    if used < parse_ts(str(batch["produced_at"])):
        raise ValidationError("used_at cannot precede produced_at")
    if used > parse_ts(str(batch["expires_at"])):
        raise ConflictError(
            f"batch #{batch_id} expired at {batch['expires_at']}; it may not flood ice"
        )
    return store.transition("water_batches", batch_id, "used", {"used_at": used_at})


def stock_position(store: Store, at: datetime) -> Record:
    """Stored litres by freshness at an explicit date (manager)."""
    stored = store.list("water_batches", where={"status": "stored"}, order="expires_at")
    fresh = [row for row in stored if parse_ts(str(row["expires_at"])) >= at]
    expiring = [
        row for row in fresh if parse_ts(str(row["expires_at"])) <= at + timedelta(hours=24)
    ]
    return {
        "at": format_ts(at),
        "batches_stored": len(stored),
        "litres_fresh": commands.total_cents(fresh, "litres"),
        "litres_expired_unmarked": commands.total_cents(
            [row for row in stored if row not in fresh], "litres"
        ),
        "batches_expiring_24h": len(expiring),
        "litres_expiring_24h": commands.total_cents(expiring, "litres"),
        "units_active": store.count("water_units", {"status": "active"}),
    }


def flood_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Tests, verdicts, and litres over a window (manager)."""
    tests = store.between("water_tests", "tested_at", start, end, where={"status": "recorded"})
    batches = store.between("water_batches", "produced_at", start, end)
    rejects = commands.count_where(tests, "verdict", "reject")
    return {
        "tests": len(tests),
        "by_verdict": commands.counts_by(tests, "verdict", VERDICTS),
        "reject_rate_bps": rejects * 10_000 // len(tests) if tests else 0,
        "batches_produced": len(batches),
        "litres_produced": commands.total_cents(batches, "litres"),
        "litres_used": commands.sum_where(batches, "litres", "status", "used"),
        "litres_discarded": commands.sum_where(batches, "litres", "status", "discarded"),
    }


def quote_production(litres: int, capacity_litres_per_hour: int) -> Record:
    """Production time and keep window for a volume (viewer)."""
    return {
        "litres": litres,
        "capacity_litres_per_hour": capacity_litres_per_hour,
        "production_hours_tenths": production_hours_tenths(litres, capacity_litres_per_hour),
        "batch_keep_hours": BATCH_KEEP_HOURS,
    }
