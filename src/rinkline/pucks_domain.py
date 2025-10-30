"""Domain layer for pucks: constants, pure rules, validators, specs.

Split from ``pucks`` so the declarative half reads separately
from the transactional service functions; ``pucks`` wires the CLI
and re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Record, Store, count, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import recorded_spec, specs_of

PUCK_KINDS = ("game", "practice", "logo", "training_weighted")
CULL_REASONS = ("cracked", "logo_worn", "chewed_edge", "lost_in_ice")
FREEZER_MIN_TENTHS_C = -180
FREEZER_MAX_TENTHS_C = -120
MAX_REFREEZE_CYCLES = 3
MIN_FREEZE_HOURS = 12


def freezer_ok(temp_tenths_c: int) -> bool:
    """True when the freezer sits inside the game-puck band."""
    return FREEZER_MIN_TENTHS_C <= temp_tenths_c <= FREEZER_MAX_TENTHS_C


def shortfall_cents(issued: int, returned: int, unit_price_cents: int) -> int:
    """Charge for pucks not returned, exact cents, never negative."""
    if issued < 0 or returned < 0 or unit_price_cents < 0:
        raise ValidationError("counts and unit price cannot be negative")
    if returned > issued:
        raise ValidationError("more pucks returned than were issued")
    return (issued - returned) * unit_price_cents


def freeze_ready_at(frozen_at: str) -> str:
    """Earliest game use, twelve hours after the batch went in."""
    return format_ts(parse_ts(frozen_at, "frozen_at") + timedelta(hours=MIN_FREEZE_HOURS))


def _validate_batch(_store: Store, values: Record) -> None:
    if int(values["on_hand"]) > int(values["bought"]):
        raise ValidationError("on_hand cannot pass the number bought")
    if (
        int(values["refreeze_cycles"]) > MAX_REFREEZE_CYCLES
        and values["kind"] == "game"
        and values["status"] in ("frozen", "in_use")
    ):
        raise ValidationError("a game batch past three refreeze cycles is practice-only")


BATCH_SPEC = spec(
    "puck_batches",
    code=text(max_length=20),
    kind=text(choices=PUCK_KINDS),
    bought=count(minimum=1, maximum=10_000),
    on_hand=count(maximum=10_000),
    unit_price_cents=money(),
    frozen_at=stamp(),
    refreeze_cycles=count(maximum=20, default=0),
    status=status("frozen", ("frozen", "in_use", "practice_only", "exhausted")),
    unique=("code",),
    transitions={
        "frozen": ("in_use", "practice_only", "exhausted"),
        "in_use": ("frozen", "practice_only", "exhausted"),
        "practice_only": ("exhausted",),
    },
    validate=_validate_batch,
)

CHECK_SPEC = recorded_spec(
    "puck_freezer_checks",
    checked_at=stamp(),
    temp_tenths_c=count(minimum=-400, maximum=400),
    passed=flag(),
    checker_name=text(max_length=80),
)

ISSUE_SPEC = spec(
    "puck_issues",
    batch_id=ref(),
    game_label=text(max_length=80),
    issued=count(minimum=1, maximum=500),
    returned=count(maximum=500, default=0),
    issued_at=stamp(),
    returned_at=stamp(required=False),
    shortfall_cents=money(default=0),
    status=status("out", ("out", "returned", "written_off")),
    transitions={"out": ("returned", "written_off")},
)

CULL_SPEC = recorded_spec(
    "puck_culls",
    batch_id=ref(),
    culled=count(minimum=1, maximum=500),
    reason=text(choices=CULL_REASONS),
    culled_at=stamp(),
)

SPECS = specs_of(BATCH_SPEC, CHECK_SPEC, ISSUE_SPEC, CULL_SPEC)
