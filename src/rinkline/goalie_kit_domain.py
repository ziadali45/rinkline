"""Domain layer for goalie kit: constants, pure rules, validators, specs.

Split from ``goalie_kit`` so the declarative half reads separately
from the transactional service functions; ``goalie_kit`` wires the CLI
and re-exports these names for existing callers.
"""

from __future__ import annotations

from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Record, Store, count, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import recorded_spec, specs_of

PIECES = ("leg_pads", "mask", "blocker", "catcher", "chest_protector", "goalie_skates")
DAMAGE_KINDS = ("torn_strap", "cracked_shell", "cut_palm", "bent_cage", "worn_toe")
MASK_CERT_YEARS = 5
DRYING_HOURS = 24
DEPOSIT_CENTS = {
    "leg_pads": 15000,
    "mask": 12000,
    "blocker": 6000,
    "catcher": 6000,
    "chest_protector": 9000,
    "goalie_skates": 8000,
}
# Thigh rise above the knee, millimetres, by pad size label.
THIGH_RISE_MM = {"junior": 90, "intermediate": 110, "senior": 130, "pro": 150}


def covered_span_mm(ankle_knee_mm: int, size_label: str) -> int:
    """Millimetres a pad covers from ankle to top of thigh rise."""
    if size_label not in THIGH_RISE_MM:
        raise ValidationError(f"size_label must be one of {', '.join(THIGH_RISE_MM)}")
    if ankle_knee_mm < 300 or ankle_knee_mm > 650:
        raise ValidationError("ankle_knee_mm must sit between 300 and 650")
    return ankle_knee_mm + THIGH_RISE_MM[size_label]


def pad_fits(ankle_knee_mm: int, pad_length_mm: int, size_label: str) -> bool:
    """True when the pad covers ankle-to-knee plus its thigh rise."""
    needed = covered_span_mm(ankle_knee_mm, size_label)
    return pad_length_mm >= needed and pad_length_mm <= needed + 60


def mask_expires_at(manufactured_at: str) -> str:
    """Certification expiry, five years after manufacture."""
    made = parse_ts(manufactured_at, "manufactured_at")
    try:
        expiry = made.replace(year=made.year + MASK_CERT_YEARS)
    except ValueError:  # 29 February manufacture, non-leap expiry year
        expiry = made.replace(year=made.year + MASK_CERT_YEARS, day=28)
    return format_ts(expiry)


def deposit_for(piece: str) -> int:
    """Exact deposit in cents for one piece of goalie kit."""
    try:
        return DEPOSIT_CENTS[piece]
    except KeyError:
        raise ValidationError(f"piece must be one of {', '.join(PIECES)}") from None


def _validate_kit(_store: Store, values: Record) -> None:
    if values["piece"] == "leg_pads" and int(values["pad_length_mm"]) == 0:
        raise ValidationError("leg pads must state pad_length_mm")
    if values["piece"] == "mask" and not values.get("manufactured_at"):
        raise ValidationError("a mask must state manufactured_at for its certification")
    if int(values["deposit_cents"]) != deposit_for(str(values["piece"])):
        raise ValidationError("deposit_cents must match the catalogue deposit for the piece")


KIT_SPEC = spec(
    "goalie_kit_items",
    code=text(max_length=20),
    piece=text(choices=PIECES),
    size_label=text(choices=tuple(THIGH_RISE_MM)),
    pad_length_mm=count(maximum=1200, default=0),
    manufactured_at=stamp(required=False),
    deposit_cents=money(),
    available_from=stamp(required=False),
    status=status("available", ("available", "on_loan", "drying", "repair", "retired")),
    unique=("code",),
    transitions={
        "available": ("on_loan", "repair", "retired"),
        "on_loan": ("drying", "repair"),
        "drying": ("available", "repair"),
        "repair": ("available", "retired"),
    },
    validate=_validate_kit,
)

LOAN_SPEC = spec(
    "goalie_kit_loans",
    kit_id=ref(),
    borrower_name=text(max_length=80),
    ankle_knee_mm=count(minimum=300, maximum=650),
    loaned_at=stamp(),
    due_at=stamp(),
    returned_at=stamp(required=False),
    deposit_held_cents=money(default=0),
    damage_cents=money(default=0),
    status=status("out", ("out", "returned", "overdue_written_off")),
    transitions={"out": ("returned", "overdue_written_off")},
)

DAMAGE_SPEC = recorded_spec(
    "goalie_kit_damage",
    loan_id=ref(),
    kind=text(choices=DAMAGE_KINDS),
    charge_cents=money(),
    found_at=stamp(),
    waived=flag(),
)

SPECS = specs_of(KIT_SPEC, LOAN_SPEC, DAMAGE_SPEC)
