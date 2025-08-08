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

from rinkline import commands
from rinkline.sponsor_activation_services import (
    CATEGORIES,
    DELIVERABLE_KINDS,
    DELIVERABLE_SPEC,
    DELIVERABLE_STATUSES,
    DELIVERY_SPEC,
    MAKE_GOOD_FLOOR_BASIS_POINTS,
    SEAT_DRAW_SPEC,
    SPECS,
    SPONSORSHIP_SPEC,
    SPONSORSHIP_STATUSES,
    activation_summary,
    assess_deliverable,
    category_position,
    draw_seats,
    expiring_sponsorships,
    fulfilment_basis_points,
    quote_fulfilment,
    record_delivery,
    shortfall_units,
    shortfall_value_cents,
    sponsorship_position,
)

__all__ = (
    "CATEGORIES",
    "COMMANDS",
    "DELIVERABLE_KINDS",
    "DELIVERABLE_SPEC",
    "DELIVERABLE_STATUSES",
    "DELIVERY_SPEC",
    "MAKE_GOOD_FLOOR_BASIS_POINTS",
    "SEAT_DRAW_SPEC",
    "SPECS",
    "SPONSORSHIP_SPEC",
    "SPONSORSHIP_STATUSES",
    "activation_summary",
    "add_deliverable",
    "add_sponsorship",
    "assess",
    "assess_deliverable",
    "catalogue",
    "category",
    "category_position",
    "delivery",
    "draw_seats",
    "end_sponsorship",
    "expiring",
    "expiring_sponsorships",
    "fulfilment_basis_points",
    "list_deliverables",
    "list_sponsorships",
    "position",
    "quote",
    "quote_fulfilment",
    "record_delivery",
    "seats",
    "shortfall_units",
    "shortfall_value_cents",
    "sponsorship_position",
    "summary",
)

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
