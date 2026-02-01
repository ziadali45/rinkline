"""Hydration stations domain: constants, pure rules, validators, and specs.

Split from ``hydration_stations`` so the declarative half reads separately
from the service and CLI layer; ``hydration_stations`` re-exports these
names for existing callers.
"""

from __future__ import annotations

from rinkline.errors import ValidationError
from rinkline.store import count, money, ref, spec, stamp, status, text
from rinkline.store_spec import recorded_spec, specs_of

STATION_KINDS = ("bottle_refill", "fountain", "team_bench")
MIN_FLUSH_MINUTES = 2
MAX_FLUSH_TENTHS_C = 250
DEFAULT_FILTER_RATING_LITRES = 5_000


def flush_passes(minutes: int, outlet_tenths_c: int) -> bool:
    """A flush passes long enough and cold enough."""
    if minutes < 0:
        raise ValidationError("minutes cannot be negative")
    return minutes >= MIN_FLUSH_MINUTES and outlet_tenths_c <= MAX_FLUSH_TENTHS_C


def filter_due(throughput_litres: int, rating_litres: int) -> bool:
    """True once throughput reaches the cartridge rating."""
    if rating_litres <= 0:
        raise ValidationError("rating_litres must be positive")
    if throughput_litres < 0:
        raise ValidationError("throughput_litres cannot be negative")
    return throughput_litres >= rating_litres


STATION_SPEC = spec(
    "hydration_stations",
    code=text(max_length=20),
    kind=text(choices=STATION_KINDS),
    location=text(max_length=80),
    meter_litres=count(maximum=100_000_000, default=0),
    filter_rating_litres=count(
        minimum=100, maximum=1_000_000, default=DEFAULT_FILTER_RATING_LITRES
    ),
    litres_since_filter=count(maximum=100_000_000, default=0),
    status=status("in_service", ("in_service", "filter_due", "out_of_service", "retired")),
    unique=("code",),
    transitions={
        "in_service": ("filter_due", "out_of_service", "retired"),
        "filter_due": ("in_service", "out_of_service", "retired"),
        "out_of_service": ("in_service", "filter_due", "retired"),
    },
)

READING_SPEC = recorded_spec(
    "hydration_readings",
    station_id=ref(),
    read_at=stamp(),
    meter_litres=count(maximum=100_000_000),
    dispensed_litres=count(maximum=100_000_000, default=0),
    operator_name=text(max_length=80),
)

FLUSH_SPEC = recorded_spec(
    "hydration_flushes",
    station_id=ref(),
    flushed_at=stamp(),
    minutes=count(maximum=600),
    outlet_tenths_c=count(minimum=-100, maximum=1_000),
    passed=count(maximum=1, default=0),
    operator_name=text(max_length=80),
)

FILTER_SPEC = recorded_spec(
    "hydration_filter_changes",
    station_id=ref(),
    changed_at=stamp(),
    cartridge_kind=text(max_length=40),
    cost_cents=money(),
    operator_name=text(max_length=80),
)

SPECS = specs_of(STATION_SPEC, READING_SPEC, FLUSH_SPEC, FILTER_SPEC)
