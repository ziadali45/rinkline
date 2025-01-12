"""Flood water treatment: purity tests and stored batches.

Rules unique to this slice:
- Ice is only as clear as the water it is flooded with. A test
  measures hardness and total dissolved solids in exact parts
  per million and free chlorine in tenths of a part per million;
  the verdict is derived from the three together — clear only
  when all three are inside their bands, reject when any one
  passes its hard limit, caution between.
- A batch may only be produced from a unit whose latest test is
  at most seven days old and not a reject, checked inside the
  creating transaction. Treated water keeps for seventy-two
  hours; the expiry is computed from production, never typed,
  and using a batch after its expiry is refused by date, not
  by someone remembering to mark it expired.
- Production time for a stated volume at a unit's rated litres
  per hour is exact tenths of an hour, so a flood plan knows
  whether the tank can be ready before the session.
- Unit codes and test registers are plant records: operators
  test, produce, and use; registers and the summary are
  manager-only. The catalogue and production quote are public.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, ref, spec, stamp, status, text
from rinkline.store_spec import creating

UNIT_KINDS = ("reverse_osmosis", "deioniser", "softener", "carbon_filter")
VERDICTS = ("clear", "caution", "reject")
# (clear at or under, reject over) per measure.
HARDNESS_PPM = (50, 150)
TDS_PPM = (100, 300)
CHLORINE_TENTHS_PPM = (5, 20)
TEST_MAX_AGE_DAYS = 7
BATCH_KEEP_HOURS = 72


def water_verdict(hardness_ppm: int, tds_ppm: int, chlorine_tenths_ppm: int) -> str:
    """Derived purity verdict from the three exact measures."""
    measures = (
        (hardness_ppm, HARDNESS_PPM),
        (tds_ppm, TDS_PPM),
        (chlorine_tenths_ppm, CHLORINE_TENTHS_PPM),
    )
    if any(value < 0 for value, _bands in measures):
        raise ValidationError("water measures must not be negative")
    if any(value > reject for value, (_clear, reject) in measures):
        return "reject"
    if all(value <= clear for value, (clear, _reject) in measures):
        return "clear"
    return "caution"


def production_hours_tenths(litres: int, capacity_litres_per_hour: int) -> int:
    """Tenths of an hour to treat a volume at a rated capacity."""
    if litres < 1:
        raise ValidationError("litres must be at least 1")
    if capacity_litres_per_hour < 1:
        raise ValidationError("capacity_litres_per_hour must be at least 1")
    return -(-litres * 10 // capacity_litres_per_hour)


def batch_expiry(produced_at: str) -> str:
    """Computed expiry: production plus the seventy-two hour keep."""
    return format_ts(parse_ts(produced_at, "produced_at") + timedelta(hours=BATCH_KEEP_HOURS))


def _latest_test(store: Store, unit_id: int, before: datetime) -> Record | None:
    tests = [
        row
        for row in store.list(
            "water_tests", where={"unit_id": unit_id, "status": "recorded"}, order="tested_at"
        )
        if parse_ts(str(row["tested_at"])) <= before
    ]
    return tests[-1] if tests else None


def _validate_unit(_store: Store, values: Record) -> None:
    if not str(values["code"]).strip():
        raise ValidationError("unit code must not be blank")


def _validate_test(store: Store, values: Record) -> None:
    if not creating(values):
        return
    store.get_in("water_units", int(values["unit_id"]), ("active",), "treatment unit")
    expected = water_verdict(
        int(values["hardness_ppm"]),
        int(values["tds_ppm"]),
        int(values["chlorine_tenths_ppm"]),
    )
    if values["verdict"] != expected:
        raise ValidationError(f"verdict must be the derived {expected!r}")


def _validate_batch(store: Store, values: Record) -> None:
    if not creating(values):
        return
    store.get_in("water_units", int(values["unit_id"]), ("active",), "treatment unit")
    produced = parse_ts(str(values["produced_at"]))
    latest = _latest_test(store, int(values["unit_id"]), produced)
    if latest is None:
        raise ConflictError(f"unit #{values['unit_id']} has no purity test before production")
    age = produced - parse_ts(str(latest["tested_at"]))
    if age > timedelta(days=TEST_MAX_AGE_DAYS):
        raise ConflictError(
            f"latest test is {age.days} days old; production needs one within "
            f"{TEST_MAX_AGE_DAYS} days"
        )
    if latest["verdict"] == "reject":
        raise ConflictError("latest test is a reject; this unit may not produce flood water")
    expected = batch_expiry(str(values["produced_at"]))
    if parse_ts(str(values["expires_at"])) != parse_ts(expected):
        raise ValidationError(f"expires_at must be the computed {expected}")


UNIT_SPEC = spec(
    "water_units",
    code=text(max_length=20),
    kind=text(choices=UNIT_KINDS),
    capacity_litres_per_hour=count(minimum=1, maximum=100_000),
    installed_at=stamp(),
    status=status("active", ("active", "retired")),
    transitions={"active": ("retired",)},
    unique=("code",),
    validate=_validate_unit,
)

TEST_SPEC = spec(
    "water_tests",
    unit_id=ref(),
    tested_at=stamp(),
    hardness_ppm=count(minimum=0, maximum=5_000),
    tds_ppm=count(minimum=0, maximum=10_000),
    chlorine_tenths_ppm=count(minimum=0, maximum=1_000),
    verdict=text(choices=VERDICTS, default="caution"),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_test,
)

BATCH_SPEC = spec(
    "water_batches",
    unit_id=ref(),
    produced_at=stamp(),
    litres=count(minimum=1, maximum=1_000_000),
    expires_at=stamp(),
    used_at=stamp(required=False),
    status=status("stored", ("stored", "used", "expired", "discarded")),
    transitions={"stored": ("used", "expired", "discarded")},
    validate=_validate_batch,
)

SPECS = {s.table: s for s in (UNIT_SPEC, TEST_SPEC, BATCH_SPEC)}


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


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    unit_kinds=UNIT_KINDS,
    verdicts=VERDICTS,
    hardness_ppm=list(HARDNESS_PPM),
    tds_ppm=list(TDS_PPM),
    chlorine_tenths_ppm=list(CHLORINE_TENTHS_PPM),
    test_max_age_days=TEST_MAX_AGE_DAYS,
    batch_keep_hours=BATCH_KEEP_HOURS,
)
quote = commands.calculator(quote_production, "litres:int", "capacity_litres_per_hour:int")
list_units = commands.lister("water_units", order="code", filters=("kind", "status"))
add_unit = commands.creator(
    "water_units", ("code", "kind", "capacity_litres_per_hour", "installed_at")
)
retire_unit = commands.transitioner("water_units", "retired")
test = commands.delegate(
    record_test,
    "unit_id:int",
    "tested_at:datestr",
    "hardness_ppm:int",
    "tds_ppm:int",
    "chlorine_tenths_ppm:int",
)
list_tests = commands.lister(
    "water_tests", order="tested_at", filters=("verdict", "status"), int_filters=("unit_id",)
)
produce = commands.delegate(produce_batch, "unit_id:int", "produced_at:datestr", "litres:int")
list_batches = commands.lister(
    "water_batches", order="produced_at", filters=("status",), int_filters=("unit_id",)
)
use = commands.delegate(use_batch, "id:int", "used_at:datestr")
discard = commands.transitioner("water_batches", "discarded")
stock = commands.delegate(stock_position, "at:date")
summary = commands.delegate(flood_summary, "window")

COMMANDS = commands.registry(
    "floodwater",
    ("catalogue", "Unit kinds and purity bands.", catalogue),
    ("quote", "Production time for a volume.", quote),
    ("units", "Treatment unit register (manager).", list_units),
    ("unit-add", "Add a treatment unit (manager).", add_unit),
    ("unit-retire", "Retire a unit (manager).", retire_unit),
    ("test", "Record a purity test (operator).", test),
    ("tests", "Purity test register (manager).", list_tests),
    ("produce", "Produce a treated batch (operator).", produce),
    ("batches", "Batch register (manager).", list_batches),
    ("use", "Use a stored batch (operator).", use),
    ("discard", "Discard a batch (manager).", discard),
    ("stock", "Stored litres by freshness (manager).", stock),
    ("summary", "Flood water summary (manager).", summary),
)
