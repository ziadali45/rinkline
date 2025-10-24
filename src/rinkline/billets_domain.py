"""Domain layer for billets: constants, pure rules, validators, specs.

Split from ``billets`` so the declarative half reads separately
from the transactional service functions; ``billets`` wires the CLI
and re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating

CHECK_VALID_DAYS = 3 * 365
MAX_PLACEMENT_NIGHTS = 300
STIPEND_MIN_CENTS = 800
STIPEND_MAX_CENTS = 4_000
MEAL_PLANS = ("full_board", "half_board", "room_only")


def placement_nights(starts_at: str, ends_at: str) -> int:
    start = parse_ts(starts_at, "starts_at")
    end = parse_ts(ends_at, "ends_at")
    nights = (end - start).days
    if nights < 1:
        raise ValidationError("a placement must run at least one night")
    if nights > MAX_PLACEMENT_NIGHTS:
        raise ValidationError(f"a placement runs at most {MAX_PLACEMENT_NIGHTS} nights")
    return nights


def stipend_cents(nights: int, nightly_cents: int) -> int:
    if nights < 0:
        raise ValidationError("nights must not be negative")
    if not STIPEND_MIN_CENTS <= nightly_cents <= STIPEND_MAX_CENTS:
        raise ValidationError(
            f"nightly stipend must be {STIPEND_MIN_CENTS}-{STIPEND_MAX_CENTS} cents"
        )
    return nights * nightly_cents


def check_expiry(checked_at: str) -> str:
    return format_ts(parse_ts(checked_at, "checked_at") + timedelta(days=CHECK_VALID_DAYS))


def _family(store: Store, family_id: int) -> Record:
    return store.get("billet_families", family_id)


def _validate_family(_store: Store, values: Record) -> None:
    if int(values["spare_bedrooms"]) < 1:
        raise ValidationError("a billet family needs at least one spare bedroom")


def _validate_placement(store: Store, values: Record) -> None:
    if not creating(values):
        return
    family = _family(store, int(values["family_id"]))
    if family["status"] != "approved":
        raise ConflictError(f"family #{family['id']} is {family['status']}, not approved")
    nights = placement_nights(str(values["starts_at"]), str(values["ends_at"]))
    values["nights"] = nights
    values["stipend_total_cents"] = stipend_cents(nights, int(values["nightly_cents"]))
    if parse_ts(str(values["starts_at"])) < parse_ts(str(family["checked_at"])):
        raise ConflictError("placement starts before the family's safeguarding check")
    if parse_ts(str(values["ends_at"])) > parse_ts(check_expiry(str(family["checked_at"]))):
        raise ConflictError("placement runs past the family's safeguarding check expiry")
    active = [
        row
        for row in store.list("billet_placements", where={"family_id": family["id"]})
        if row["status"] == "active"
        and parse_ts(str(row["starts_at"])) < parse_ts(str(values["ends_at"]))
        and parse_ts(str(values["starts_at"])) < parse_ts(str(row["ends_at"]))
    ]
    if len(active) >= int(family["spare_bedrooms"]):
        raise ConflictError(
            f"family #{family['id']} has {family['spare_bedrooms']} spare bedrooms, all taken"
        )
    for row in store.list("billet_placements", where={"status": "active"}):
        if str(row["player_name"]).lower() == str(values["player_name"]).lower():
            raise ConflictError(
                f"{values['player_name']!r} already holds active placement #{row['id']}"
            )


def _validate_payment(store: Store, values: Record) -> None:
    if not creating(values):
        return
    placement = store.get("billet_placements", int(values["placement_id"]))
    expected = stipend_cents(int(values["nights"]), int(placement["nightly_cents"]))
    if int(values["amount_cents"]) != expected:
        raise ValidationError(f"amount_cents must be the computed {expected}")
    paid_nights = sum(
        int(row["nights"])
        for row in store.list("billet_payments", where={"placement_id": placement["id"]})
        if row["status"] == "paid"
    )
    if paid_nights + int(values["nights"]) > int(placement["nights"]):
        raise ConflictError("payments would exceed the placement's nights")


FAMILY_SPEC = spec(
    "billet_families",
    family_name=text(),
    contact_email=email(),
    address=text(max_length=200),
    spare_bedrooms=count(minimum=1, maximum=6),
    checked_at=stamp(),
    check_reference=text(max_length=40),
    meal_plan=text(choices=MEAL_PLANS),
    status=status("pending", ("pending", "approved", "suspended", "withdrawn")),
    transitions={
        "pending": ("approved", "withdrawn"),
        "approved": ("suspended", "withdrawn"),
        "suspended": ("approved", "withdrawn"),
    },
    validate=_validate_family,
)

PLACEMENT_SPEC = spec(
    "billet_placements",
    family_id=ref(),
    player_name=text(),
    player_age=count(minimum=14, maximum=21),
    starts_at=stamp(),
    ends_at=stamp(),
    nightly_cents=money(),
    nights=count(minimum=0, maximum=MAX_PLACEMENT_NIGHTS, default=0),
    stipend_total_cents=money(default=0),
    status=status("active", ("active", "ended", "moved")),
    transitions={"active": ("ended", "moved")},
    validate=_validate_placement,
)

PAYMENT_SPEC = spec(
    "billet_payments",
    placement_id=ref(),
    paid_at=stamp(),
    nights=count(minimum=1, maximum=31),
    amount_cents=money(),
    method=text(choices=("bank_transfer", "cheque")),
    status=status("paid", ("paid", "void")),
    transitions={"paid": ("void",)},
    validate=_validate_payment,
)

SPECS = {s.table: s for s in (FAMILY_SPEC, PLACEMENT_SPEC, PAYMENT_SPEC)}
