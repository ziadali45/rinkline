"""Press box domain: constants, pure rules, validators, and specs.

Split from ``press_box`` so the declarative half reads separately
from the service and CLI layer; ``press_box`` re-exports these
names for existing callers.
"""

from __future__ import annotations

from rinkline.dates import parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, specs_of, stamp, status, text

ACCESS_KINDS = ("press_box", "mixed_zone", "photo_position", "press_conference")
BIB_DEPOSIT_CENTS = 2_500
MIXED_ZONE_MAX_MINUTES = 90
NO_SHOW_FLAG_COUNT = 3


def mixed_zone_minutes(starts_at: str, ends_at: str) -> int:
    """Exact mixed-zone window in minutes, bounded at ninety."""
    minutes = int(
        (parse_ts(ends_at, "ends_at") - parse_ts(starts_at, "starts_at")).total_seconds() // 60
    )
    if minutes <= 0:
        raise ValidationError("mixed-zone window must end after it starts")
    if minutes > MIXED_ZONE_MAX_MINUTES:
        raise ValidationError(
            f"mixed-zone window runs {minutes} minutes; the limit is {MIXED_ZONE_MAX_MINUTES}"
        )
    return minutes


def _validate_accreditation(_store: Store, values: Record) -> None:
    if values["access"] == "mixed_zone":
        if not values.get("window_starts_at") or not values.get("window_ends_at"):
            raise ValidationError("mixed-zone access must name its window")
        mixed_zone_minutes(str(values["window_starts_at"]), str(values["window_ends_at"]))


GAME_SPEC = spec(
    "press_games",
    game_label=text(max_length=80),
    starts_at=stamp(),
    press_capacity=count(minimum=1, maximum=500),
    status=status("open", ("open", "closed", "cancelled")),
    unique=("game_label",),
    transitions={"open": ("closed", "cancelled")},
)

ACCREDITATION_SPEC = spec(
    "press_accreditations",
    game_id=ref(),
    person_name=text(max_length=80),
    outlet=text(max_length=80),
    access=text(choices=ACCESS_KINDS),
    window_starts_at=stamp(required=False),
    window_ends_at=stamp(required=False),
    status=status("granted", ("granted", "collected", "no_show", "revoked")),
    transitions={"granted": ("collected", "no_show", "revoked"), "collected": ("revoked",)},
    validate=_validate_accreditation,
)

BIB_SPEC = spec(
    "photo_bibs",
    bib_number=count(minimum=1, maximum=999),
    status=status("in_stock", ("in_stock", "issued", "lost", "retired")),
    unique=("bib_number",),
    transitions={"in_stock": ("issued", "retired"), "issued": ("in_stock", "lost")},
)

BIB_ISSUE_SPEC = spec(
    "bib_issues",
    bib_id=ref(),
    accreditation_id=ref(),
    issued_at=stamp(),
    returned_at=stamp(required=False),
    deposit_cents=money(default=BIB_DEPOSIT_CENTS),
    charged_cents=money(default=0),
    status=status("out", ("out", "returned", "charged")),
    transitions={"out": ("returned", "charged")},
)

SPECS = specs_of(GAME_SPEC, ACCREDITATION_SPEC, BIB_SPEC, BIB_ISSUE_SPEC)
