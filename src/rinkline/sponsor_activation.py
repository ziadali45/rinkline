"""Sponsor activation: promised deliverables and make-good.

Rules unique to this slice:
- A sponsorship promises counted deliverables — board weeks,
  programme pages, announcements, hospitality seats — each
  with a contracted quantity and a value in exact cents per
  unit, so a shortfall is arithmetic, not a relationship.
- Delivery is recorded against a deliverable with a date and
  proof reference; delivering past the contracted quantity is
  allowed and stated as over-delivery, but a delivery dated
  outside the sponsorship window does not count and is
  refused rather than quietly banked.
- At any stated date the fulfilment share is delivered over
  contracted in basis points per deliverable; a deliverable
  under the make-good floor at the window end earns make-good
  units equal to the shortfall, recorded as its own row so
  the sponsor sees the remedy, not just the apology.
- Exclusivity is a category promise: two live sponsorships in
  the same category over overlapping windows are refused,
  because selling the same exclusivity twice is the one
  activation trick nobody forgives.
- Hospitality seats drawn cannot pass the seats promised, and
  a draw names the match date so unused seats expire visibly
  instead of rolling into a quiet favour bank.
- Sponsor contacts and values are sensitive: sponsorships,
  deliverables, positions, and the summary need a manager.
  Recording a delivery is operator work; the catalogue and
  the fulfilment quote are viewer-safe and name nobody.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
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


def record_delivery(
    store: Store, deliverable_id: int, delivered_at: str, units: int, proof_ref: str
) -> Record:
    """Record delivered units; fulfilment share is stated."""
    deliverable = store.get("activation_deliverables", deliverable_id)
    with store.transaction():
        row = store.add(
            "activation_deliveries",
            deliverable_id=deliverable_id,
            delivered_at=delivered_at,
            units=units,
            proof_ref=proof_ref,
        )
        delivered = _delivered_units(store, deliverable_id)
        contracted = int(deliverable["contracted_units"])
        if delivered >= contracted and deliverable["status"] == "open":
            store.transition("activation_deliverables", deliverable_id, "fulfilled")
    row["delivered_units"] = delivered
    row["fulfilment_basis_points"] = fulfilment_basis_points(delivered, contracted)
    row["over_delivered_units"] = max(0, delivered - contracted)
    return row


def assess_deliverable(store: Store, deliverable_id: int, at: str) -> Record:
    """Judge a deliverable at a date; shortfalls earn make-good."""
    deliverable = store.get_in(
        "activation_deliverables", deliverable_id, ("open", "fulfilled"), "deliverable"
    )
    sponsorship = store.get("sponsorships", int(deliverable["sponsorship_id"]))
    judged = parse_ts(at, "at")
    delivered = _delivered_units(store, deliverable_id)
    contracted = int(deliverable["contracted_units"])
    share = fulfilment_basis_points(delivered, contracted)
    make_good = 0
    if judged >= parse_ts(str(sponsorship["ends_at"])) and share < MAKE_GOOD_FLOOR_BASIS_POINTS:
        make_good = shortfall_units(delivered, contracted)
        if deliverable["status"] == "open":
            store.transition("activation_deliverables", deliverable_id, "short")
    return {
        "deliverable_id": deliverable_id,
        "kind": deliverable["kind"],
        "contracted_units": contracted,
        "delivered_units": delivered,
        "fulfilment_basis_points": share,
        "shortfall_units": shortfall_units(delivered, contracted),
        "shortfall_value_cents": shortfall_value_cents(
            delivered, contracted, int(deliverable["unit_value_cents"])
        ),
        "make_good_units": make_good,
        "status": store.get("activation_deliverables", deliverable_id)["status"],
    }


def draw_seats(
    store: Store, sponsorship_id: int, match_at: str, seats: int, guest_label: str
) -> Record:
    """Draw hospitality seats against the promised quantity."""
    row = store.add(
        "hospitality_draws",
        sponsorship_id=sponsorship_id,
        match_at=match_at,
        seats=seats,
        guest_label=guest_label,
    )
    promised = sum(
        int(item["contracted_units"])
        for item in store.list("activation_deliverables", where={"sponsorship_id": sponsorship_id})
        if item["kind"] == "hospitality_seats"
    )
    drawn = store.sum_field(
        "hospitality_draws", "seats", {"sponsorship_id": sponsorship_id, "status": "recorded"}
    )
    row["seats_promised"] = promised
    row["seats_left"] = promised - drawn
    return row


def sponsorship_position(store: Store, sponsorship_id: int) -> Record:
    """Deliverables, fulfilment, and shortfall value (manager)."""
    sponsorship = store.get("sponsorships", sponsorship_id)
    deliverables = store.list("activation_deliverables", where={"sponsorship_id": sponsorship_id})
    rows = []
    contracted_value = 0
    shortfall_value = 0
    for deliverable in deliverables:
        delivered = _delivered_units(store, int(deliverable["id"]))
        contracted = int(deliverable["contracted_units"])
        unit_value = int(deliverable["unit_value_cents"])
        contracted_value += contracted * unit_value
        shortfall_value += shortfall_value_cents(delivered, contracted, unit_value)
        rows.append(
            {
                "deliverable_id": deliverable["id"],
                "kind": deliverable["kind"],
                "contracted_units": contracted,
                "delivered_units": delivered,
                "fulfilment_basis_points": fulfilment_basis_points(delivered, contracted),
                "status": deliverable["status"],
            }
        )
    drawn = store.sum_field(
        "hospitality_draws", "seats", {"sponsorship_id": sponsorship_id, "status": "recorded"}
    )
    return {
        "sponsorship_id": sponsorship_id,
        "sponsor_name": sponsorship["sponsor_name"],
        "category": sponsorship["category"],
        "status": sponsorship["status"],
        "fee_cents": sponsorship["fee_cents"],
        "deliverables": rows,
        "contracted_value_cents": contracted_value,
        "shortfall_value_cents": shortfall_value,
        "hospitality_seats_drawn": drawn,
    }


def activation_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Sponsorships, deliveries, and seat draws over a window."""
    sponsorships = store.between("sponsorships", "starts_at", start, end)
    deliveries = store.between(
        "activation_deliveries", "delivered_at", start, end, where={"status": "recorded"}
    )
    draws = store.between("hospitality_draws", "match_at", start, end, where={"status": "recorded"})
    deliverables = store.list("activation_deliverables")
    return {
        "sponsorships": len(sponsorships),
        "sponsorships_by_status": commands.counts_by(sponsorships, "status", SPONSORSHIP_STATUSES),
        "fee_cents": commands.total_cents(sponsorships, "fee_cents"),
        "deliverables": len(deliverables),
        "deliverables_short": commands.count_where(deliverables, "status", "short"),
        "deliveries": len(deliveries),
        "units_delivered": commands.total_cents(deliveries, "units"),
        "hospitality_seats_drawn": commands.total_cents(draws, "seats"),
    }


def quote_fulfilment(delivered: int, contracted: int, unit_value_cents: int) -> Record:
    """Fulfilment share and shortfall value (viewer)."""
    return {
        "delivered_units": delivered,
        "contracted_units": contracted,
        "fulfilment_basis_points": fulfilment_basis_points(delivered, contracted),
        "shortfall_units": shortfall_units(delivered, contracted),
        "shortfall_value_cents": shortfall_value_cents(delivered, contracted, unit_value_cents),
        "make_good_due": fulfilment_basis_points(delivered, contracted)
        < MAKE_GOOD_FLOOR_BASIS_POINTS,
    }


def expiring_sponsorships(store: Store, at: datetime, within_days: int) -> list[Record]:
    """Live sponsorships ending inside a stated horizon.

    Renewal talks start from the shortfall, not the fee: each
    row carries the deliverables still short so the make-good
    conversation happens before the window closes.
    """
    if within_days < 1:
        raise ValidationError("within_days must be positive")
    horizon = at + timedelta(days=within_days)
    rows: list[Record] = []
    for sponsorship in store.list("sponsorships", order="ends_at"):
        if sponsorship["status"] != "active":
            continue
        ends = parse_ts(str(sponsorship["ends_at"]))
        if not at <= ends <= horizon:
            continue
        deliverables = store.list(
            "activation_deliverables", where={"sponsorship_id": sponsorship["id"]}
        )
        short = 0
        for deliverable in deliverables:
            delivered = _delivered_units(store, int(deliverable["id"]))
            share = fulfilment_basis_points(delivered, int(deliverable["contracted_units"]))
            if share < MAKE_GOOD_FLOOR_BASIS_POINTS:
                short += 1
        rows.append(
            {
                "sponsorship_id": sponsorship["id"],
                "sponsor_name": sponsorship["sponsor_name"],
                "category": sponsorship["category"],
                "ends_at": sponsorship["ends_at"],
                "days_left": (ends - at).days,
                "deliverables_short": short,
            }
        )
    return rows


def category_position(store: Store, category: str) -> Record:
    """Sponsorships in one category with shortfall exposure.

    Exclusivity pricing for next season starts from what the
    category actually delivered this season, shortfall value
    included, not from the rate card alone.
    """
    if category not in CATEGORIES:
        raise ValidationError(f"unknown category {category!r}")
    sponsorships = store.list("sponsorships", where={"category": category})
    positions = [sponsorship_position(store, int(row["id"])) for row in sponsorships]
    return {
        "category": category,
        "sponsorships": len(sponsorships),
        "exclusive": sum(int(row["exclusive"]) for row in sponsorships),
        "fee_cents": commands.total_cents(sponsorships, "fee_cents"),
        "contracted_value_cents": sum(int(row["contracted_value_cents"]) for row in positions),
        "shortfall_value_cents": sum(int(row["shortfall_value_cents"]) for row in positions),
        "hospitality_seats_drawn": sum(int(row["hospitality_seats_drawn"]) for row in positions),
    }


catalogue = commands.catalogue_of(
    categories=CATEGORIES,
    deliverable_kinds=DELIVERABLE_KINDS,
    make_good_floor_basis_points=MAKE_GOOD_FLOOR_BASIS_POINTS,
)
quote = commands.calculator(
    quote_fulfilment, "delivered:int", "contracted:int", "unit_value_cents:int"
)
list_sponsorships = commands.lister(
    "sponsorships", order="starts_at", filters=("category", "status")
)
add_sponsorship = commands.creator(
    "sponsorships",
    ("sponsor_name", "category", "contact_email", "exclusive", "fee_cents", "starts_at", "ends_at"),
)
end_sponsorship = commands.transitioner("sponsorships", "ended")
add_deliverable = commands.creator(
    "activation_deliverables",
    ("sponsorship_id", "kind", "contracted_units", "unit_value_cents"),
)
list_deliverables = commands.lister(
    "activation_deliverables",
    order="kind",
    filters=("kind", "status"),
    int_filters=("sponsorship_id",),
)
delivery = commands.delegate(
    record_delivery, "deliverable_id:int", "delivered_at:datestr", "units:int", "proof_ref"
)
assess = commands.delegate(assess_deliverable, "id:int", "at:datestr")
seats = commands.delegate(
    draw_seats, "sponsorship_id:int", "match_at:datestr", "seats:int", "guest_label"
)
expiring = commands.delegate(expiring_sponsorships, "at:date", "within_days:int")
position = commands.delegate(sponsorship_position, "sponsorship_id:int")
category = commands.delegate(category_position, "category")
summary = commands.delegate(activation_summary, "window")

COMMANDS = commands.registry(
    "activation",
    ("catalogue", "Categories and deliverable kinds.", catalogue),
    ("quote", "Fulfilment share and shortfall value.", quote),
    ("sponsorships", "Sponsorship register (manager).", list_sponsorships),
    ("sponsorship-add", "Add a sponsorship (manager).", add_sponsorship),
    ("sponsorship-end", "End a sponsorship (manager).", end_sponsorship),
    ("deliverable-add", "Promise a deliverable (manager).", add_deliverable),
    ("deliverables", "Deliverable register (manager).", list_deliverables),
    ("delivery", "Record delivered units with proof.", delivery),
    ("assess", "Judge fulfilment and make-good (manager).", assess),
    ("seats", "Draw hospitality seats (manager).", seats),
    ("expiring", "Sponsorships ending in a horizon (manager).", expiring),
    ("position", "Sponsorship fulfilment position (manager).", position),
    ("category", "One category's sponsorships (manager).", category),
    ("summary", "Activation summary over a window (manager).", summary),
)
