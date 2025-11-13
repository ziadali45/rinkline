"""Domain layer for antidoping: constants, rules, validators, specs.

Split from the service/CLI module, which re-exports these names.
"""

from __future__ import annotations

from rinkline.dates import parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Record, Store, count, flag, ref, spec, stamp, status, text
from rinkline.store_spec import recorded_spec, specs_of

SAMPLE_KINDS = ("urine", "blood", "dried_blood_spot")
VOID_REASONS = ("seal_broken", "kit_damaged", "insufficient_volume", "athlete_unavailable")
MAX_OBSERVED_GAP_MINUTES = 60
KIT_CODE_MAX_LENGTH = 30


def observed_gap_minutes(notified_at: str, sealed_at: str) -> int:
    """Exact minutes from notification to sealing, never negative."""
    gap = int(
        (parse_ts(sealed_at, "sealed_at") - parse_ts(notified_at, "notified_at")).total_seconds()
        // 60
    )
    if gap < 0:
        raise ValidationError("sealed_at is before notification")
    return gap


def _validate_sample(_store: Store, values: Record) -> None:
    gap = observed_gap_minutes(str(values["notified_at"]), str(values["sealed_at"]))
    if int(values["gap_minutes"]) != gap:
        raise ValidationError(f"gap_minutes must be the computed {gap}")


SESSION_SPEC = spec(
    "doping_sessions",
    event_label=text(max_length=80),
    authority=text(max_length=80),
    starts_at=stamp(),
    chaperone_name=text(max_length=80),
    status=status("open", ("open", "closed", "cancelled")),
    transitions={"open": ("closed", "cancelled")},
)

KIT_SPEC = spec(
    "sample_kits",
    kit_code=text(max_length=KIT_CODE_MAX_LENGTH),
    seal_number=text(max_length=KIT_CODE_MAX_LENGTH),
    kind=text(choices=SAMPLE_KINDS),
    received_at=stamp(),
    status=status("in_stock", ("in_stock", "issued", "sealed", "void")),
    unique=("kit_code",),
    transitions={"in_stock": ("issued", "void"), "issued": ("sealed", "void")},
)

SAMPLE_SPEC = spec(
    "doping_samples",
    session_id=ref(),
    kit_id=ref(),
    sample_code=text(max_length=KIT_CODE_MAX_LENGTH),
    notified_at=stamp(),
    sealed_at=stamp(),
    gap_minutes=count(maximum=10_000),
    status=status("sealed", ("sealed", "handed_over", "void")),
    unique=("sample_code",),
    transitions={"sealed": ("handed_over", "void")},
    validate=_validate_sample,
)

HANDOVER_SPEC = recorded_spec(
    "sample_handovers",
    sample_id=ref(),
    courier_name=text(max_length=80),
    seal_number=text(max_length=KIT_CODE_MAX_LENGTH),
    handed_over_at=stamp(),
)

STATION_CHECK_SPEC = recorded_spec(
    "doping_station_checks",
    checked_at=stamp(),
    private_room_ok=flag(),
    sealed_drinks_ok=flag(),
    forms_ok=flag(),
    passed=flag(),
    checker_name=text(max_length=80),
)

SPECS = specs_of(SESSION_SPEC, KIT_SPEC, SAMPLE_SPEC, HANDOVER_SPEC, STATION_CHECK_SPEC)
