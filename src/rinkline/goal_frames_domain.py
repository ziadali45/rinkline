"""Goal frames domain: constants, pure rules, validators, and specs.

Split from ``goal_frames`` so the declarative half reads separately
from the service and CLI layer; ``goal_frames`` re-exports these
names for existing callers.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Record, Store, count, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, recorded_spec, specs_of

FRAME_SIZES = {"senior": (183, 122), "junior": (170, 115), "youth": (150, 100), "mini": (120, 90)}
PEG_KINDS = ("flexible", "breakaway", "rigid")
NET_LIFE_MONTHS = 18
MESH_MAX_MM = 45
DISPLACEMENT_FLAG_COUNT = 3


def frame_area_cm2(size: str) -> int:
    """Mouth area of a frame size in exact square centimetres."""
    try:
        width, height = FRAME_SIZES[size]
    except KeyError:
        raise ValidationError(f"size must be one of {tuple(FRAME_SIZES)}: {size!r}") from None
    return width * height


def net_due_at(installed_at: str) -> str:
    """Net replacement due date, eighteen thirty-day months out."""
    return format_ts(parse_ts(installed_at, "installed_at") + timedelta(days=30 * NET_LIFE_MONTHS))


def inspection_passes(mesh_mm: int, peg_kind: str, padding_ok: bool) -> bool:
    """True only when mesh, pegs, and padding all pass."""
    if peg_kind not in PEG_KINDS:
        raise ValidationError(f"peg_kind must be one of {PEG_KINDS}: {peg_kind!r}")
    if mesh_mm < 1:
        raise ValidationError("mesh_mm must be at least 1")
    return mesh_mm <= MESH_MAX_MM and peg_kind != "rigid" and padding_ok


def _validate_frame(_store: Store, values: Record) -> None:
    expected = frame_area_cm2(str(values["size"]))
    if int(values["mouth_area_cm2"]) != expected:
        raise ValidationError(f"mouth_area_cm2 must be the computed {expected}")


FRAME_SPEC = spec(
    "goal_frames",
    code=text(max_length=20),
    sheet_label=text(max_length=60),
    size=text(choices=tuple(FRAME_SIZES)),
    mouth_area_cm2=count(minimum=1, maximum=100_000),
    net_installed_at=stamp(),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
    validate=_validate_frame,
)

INSPECTION_SPEC = recorded_spec(
    "goal_frame_inspections",
    frame_id=ref(),
    inspected_at=stamp(),
    mesh_mm=count(minimum=1, maximum=200),
    peg_kind=text(choices=PEG_KINDS),
    padding_ok=flag(),
    passed=flag(),
    inspector_name=text(max_length=80),
)

DISPLACEMENT_SPEC = recorded_spec(
    "goal_displacements",
    frame_id=ref(),
    game_label=text(max_length=80),
    period_number=count(minimum=1, maximum=6),
    occurred_at=stamp(),
    play_stopped=flag(),
)

NET_SPEC = recorded_spec(
    "goal_net_replacements",
    frame_id=ref(),
    replaced_at=stamp(),
    cost_cents=money(default=0),
    fitter_name=text(max_length=80),
)

SPECS = specs_of(FRAME_SPEC, INSPECTION_SPEC, DISPLACEMENT_SPEC, NET_SPEC)
