"""Domain layer for sponsor_activation: constants, pure rules, validators, specs.

Split from ``sponsor_activation_services`` so the declarative half (what the
tables are and which writes refuse) reads separately from the
transactional service functions; ``sponsor_activation_services`` re-exports
these names for existing callers, and ``sponsor_activation`` wires the CLI.
"""

from __future__ import annotations

from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, specs_of

CATEGORIES = ("banking", "automotive", "telecom", "energy", "food_drink", "retail", "health")
DELIVERABLE_KINDS = (
    "board_weeks",
    "programme_pages",
    "announcements",
    "hospitality_seats",
    "social_posts",
    "jersey_patches",
)
MAKE_GOOD_FLOOR_BASIS_POINTS = 9_000
SPONSORSHIP_STATUSES = ("active", "paused", "ended")
DELIVERABLE_STATUSES = ("open", "fulfilled", "short", "waived")


def fulfilment_basis_points(delivered: int, contracted: int) -> int:
    """Delivered share of a contracted quantity, in basis points."""
    if contracted < 1:
        raise ValidationError("contracted must be positive")
    if delivered < 0:
        raise ValidationError("delivered must not be negative")
    return delivered * 10_000 // contracted


def shortfall_units(delivered: int, contracted: int) -> int:
    """Units still owed on a deliverable, floored at zero."""
    if contracted < 1 or delivered < 0:
        raise ValidationError("contracted must be positive and delivered not negative")
    return max(0, contracted - delivered)


def shortfall_value_cents(delivered: int, contracted: int, unit_value_cents: int) -> int:
    """Exact cents a shortfall is worth at the unit value."""
    if unit_value_cents < 0:
        raise ValidationError("unit_value_cents must not be negative")
    return shortfall_units(delivered, contracted) * unit_value_cents


def _delivered_units(store: Store, deliverable_id: int) -> int:
    return store.sum_field(
        "activation_deliveries", "units", {"deliverable_id": deliverable_id, "status": "recorded"}
    )


def _check_sponsorship(store: Store, values: Record) -> None:
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "sponsorship")
    if not creating(values) or not int(values["exclusive"]):
        return
    for other in store.list("sponsorships", where={"category": values["category"]}):
        if other["status"] != "active" or not int(other["exclusive"]):
            continue
        overlap = parse_ts(str(other["starts_at"])) < ends and starts < parse_ts(
            str(other["ends_at"])
        )
        if overlap:
            raise ConflictError(
                f"category {values['category']!r} exclusivity is already sold to "
                f"{other['sponsor_name']!r} over that window"
            )


def _check_deliverable(store: Store, values: Record) -> None:
    if creating(values):
        store.get_in(
            "sponsorships", int(values["sponsorship_id"]), ("active", "paused"), "sponsorship"
        )


def _check_delivery(store: Store, values: Record) -> None:
    if not creating(values):
        return
    deliverable = store.get("activation_deliverables", int(values["deliverable_id"]))
    sponsorship = store.get_in(
        "sponsorships", int(deliverable["sponsorship_id"]), ("active",), "sponsorship"
    )
    delivered_at = parse_ts(str(values["delivered_at"]), "delivered_at")
    if (
        not parse_ts(str(sponsorship["starts_at"]))
        <= delivered_at
        <= parse_ts(str(sponsorship["ends_at"]))
    ):
        raise ConflictError("delivery sits outside the sponsorship window; it does not count")


def _check_seat_draw(store: Store, values: Record) -> None:
    if not creating(values):
        return
    sponsorship = store.get_in(
        "sponsorships", int(values["sponsorship_id"]), ("active",), "sponsorship"
    )
    match_at = parse_ts(str(values["match_at"]), "match_at")
    if (
        not parse_ts(str(sponsorship["starts_at"]))
        <= match_at
        <= parse_ts(str(sponsorship["ends_at"]))
    ):
        raise ConflictError("hospitality draw sits outside the sponsorship window")
    promised = 0
    for deliverable in store.list(
        "activation_deliverables", where={"sponsorship_id": values["sponsorship_id"]}
    ):
        if deliverable["kind"] == "hospitality_seats":
            promised += int(deliverable["contracted_units"])
    drawn = store.sum_field(
        "hospitality_draws",
        "seats",
        {"sponsorship_id": values["sponsorship_id"], "status": "recorded"},
    )
    if drawn + int(values["seats"]) > promised:
        raise ConflictError(
            f"seat draws would reach {drawn + int(values['seats'])}, "
            f"over the {promised} seats promised"
        )


SPONSORSHIP_SPEC = spec(
    "sponsorships",
    sponsor_name=text(max_length=80),
    category=text(choices=CATEGORIES),
    contact_email=email(),
    exclusive=count(maximum=1, default=0),
    fee_cents=money(maximum=100_000_000),
    starts_at=stamp(),
    ends_at=stamp(),
    status=status("active", SPONSORSHIP_STATUSES),
    transitions={"active": ("paused", "ended"), "paused": ("active", "ended")},
    validate=_check_sponsorship,
)

DELIVERABLE_SPEC = spec(
    "activation_deliverables",
    sponsorship_id=ref(),
    kind=text(choices=DELIVERABLE_KINDS),
    contracted_units=count(minimum=1, maximum=100_000),
    unit_value_cents=money(),
    status=status("open", DELIVERABLE_STATUSES),
    transitions={"open": ("fulfilled", "short", "waived")},
    validate=_check_deliverable,
)

DELIVERY_SPEC = recorded_spec(
    "activation_deliveries",
    deliverable_id=ref(),
    delivered_at=stamp(),
    units=count(minimum=1, maximum=100_000),
    proof_ref=text(max_length=80),
    validate=_check_delivery,
)

SEAT_DRAW_SPEC = recorded_spec(
    "hospitality_draws",
    sponsorship_id=ref(),
    match_at=stamp(),
    seats=count(minimum=1, maximum=500),
    guest_label=text(max_length=80),
    validate=_check_seat_draw,
)

SPECS = specs_of(SPONSORSHIP_SPEC, DELIVERABLE_SPEC, DELIVERY_SPEC, SEAT_DRAW_SPEC)
