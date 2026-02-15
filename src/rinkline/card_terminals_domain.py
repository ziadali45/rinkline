"""Domain layer for card_terminals.

Constants and rules: firmware and acquirer-fee rules, and specs.

Split from ``card_terminals`` so the declarative half reads separately
from the service and CLI half; ``card_terminals`` re-exports these
names so existing callers keep importing from one place.
"""

from __future__ import annotations

from rinkline.errors import ValidationError
from rinkline.store import count, money, ref, spec, stamp, status, text
from rinkline.store_spec import recorded_spec, specs_of

LOCATIONS = ("front_desk", "cafe", "proshop", "box_office", "skate_hire")
FIRMWARE_FLOOR = (4, 2, 0)
OFFLINE_CEILING_CENTS = 5000
OFFLINE_MAX_STORED = 50
DEFAULT_FEE_BPS = 145


def parse_firmware(raw: str) -> tuple[int, int, int]:
    """Parse a firmware triple, refusing anything malformed."""
    parts = raw.strip().split(".")
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        raise ValidationError(f"firmware must be a version triple: {raw!r}")
    return int(parts[0]), int(parts[1]), int(parts[2])


def firmware_current(raw: str) -> bool:
    """True at or above the firmware floor."""
    return parse_firmware(raw) >= FIRMWARE_FLOOR


def acquirer_fee_cents(gross_cents: int, fee_bps: int) -> int:
    """Acquirer fee on a batch, exact cents, rounded half up."""
    if gross_cents < 0 or fee_bps < 0 or fee_bps > 2000:
        raise ValidationError("gross and fee_bps must sit in range")
    return (gross_cents * fee_bps + 5000) // 10_000


def expected_net_cents(gross_cents: int, refunds_cents: int, fee_bps: int) -> int:
    """What should land in the bank from one settlement batch."""
    if refunds_cents < 0 or refunds_cents > gross_cents:
        raise ValidationError("refunds_cents cannot pass gross_cents")
    return gross_cents - refunds_cents - acquirer_fee_cents(gross_cents, fee_bps)


TERMINAL_SPEC = spec(
    "card_terminals",
    serial=text(max_length=30),
    location=text(choices=LOCATIONS),
    firmware=text(max_length=20),
    seal_number=text(max_length=30),
    status=status("in_service", ("in_service", "quarantined", "offline", "retired")),
    unique=("serial",),
    transitions={
        "in_service": ("quarantined", "offline", "retired"),
        "quarantined": ("in_service", "retired"),
        "offline": ("in_service", "quarantined", "retired"),
    },
)

INSPECTION_SPEC = recorded_spec(
    "terminal_inspections",
    terminal_id=ref(),
    inspected_at=stamp(),
    seal_seen=text(max_length=30),
    firmware_seen=text(max_length=20),
    passed=count(maximum=1, default=0),
    inspector_name=text(max_length=80),
)

SETTLEMENT_SPEC = spec(
    "terminal_settlements",
    terminal_id=ref(),
    settled_at=stamp(),
    gross_cents=money(),
    refunds_cents=money(default=0),
    fee_bps=count(maximum=2000, default=DEFAULT_FEE_BPS),
    banked_cents=money(),
    reconciled=count(maximum=1, default=0),
    status=status("recorded", ("recorded", "flagged", "void")),
    transitions={"recorded": ("flagged", "void"), "flagged": ("recorded", "void")},
)

OFFLINE_SPEC = spec(
    "terminal_offline_sales",
    terminal_id=ref(),
    sold_at=stamp(),
    amount_cents=money(),
    stored_count=count(minimum=1, maximum=10_000),
    status=status("stored", ("stored", "uploaded", "void")),
    transitions={"stored": ("uploaded", "void")},
)

SPECS = specs_of(TERMINAL_SPEC, INSPECTION_SPEC, SETTLEMENT_SPEC, OFFLINE_SPEC)
