"""Domain layer for flood water: constants, pure rules, validators, specs.

Split from ``flood_water`` so the declarative half reads separately
from the transactional service functions; ``flood_water`` wires the CLI
and re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime, timedelta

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
