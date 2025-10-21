"""Seed library: varieties, packets, members, loans, and returns.

Rules unique to this slice:
- Viability decays per stored year at the family's rate; allium
  fades in a season or two while brassica keeps for years, and a
  packet under half viability is no longer viable stock.
- Borrowing respects both live packet stock and the member
  tier's packet limit, counted across every open loan.
- Returned seed earns credit grams scaled by the packet's
  viability in the return year, and germination shares are
  computed from sprouted over sown, never chosen.
- Member and donor names and emails are sensitive: registers,
  positions, and the summary need a manager. Borrowing, returns,
  and germination tests are operator work; catalogue, sowable
  list, and quote name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.seed_library_domain import (
    BORROW_LIMITS,
    FAMILIES,
    MEMBER_SPEC,
    MEMBER_TIERS,
    PACKET_SPEC,
    SPECS,
    VARIETY_SPEC,
    VIABILITY_DECAY_BP_YEAR,
    basis_points,
    borrow_limit,
    germination_bp,
    grams_from_kg,
    packets_from_harvest,
    return_credit_grams,
    sow_window_open,
    viability_bp,
)
from rinkline.seed_library_services import (
    borrow_packets,
    loans_due,
    packet_viability,
    quote_seed,
    restock_packet,
    return_seed,
    seed_summary,
    sowable_now,
    test_germination,
    variety_position,
)

__all__ = [
    "BORROW_LIMITS",
    "FAMILIES",
    "MEMBER_SPEC",
    "MEMBER_TIERS",
    "PACKET_SPEC",
    "SPECS",
    "VARIETY_SPEC",
    "VIABILITY_DECAY_BP_YEAR",
    "basis_points",
    "borrow_limit",
    "borrow_packets",
    "germination_bp",
    "grams_from_kg",
    "loans_due",
    "packet_viability",
    "packets_from_harvest",
    "quote_seed",
    "restock_packet",
    "return_credit_grams",
    "return_seed",
    "seed_summary",
    "sow_window_open",
    "sowable_now",
    "test_germination",
    "variety_position",
    "viability_bp",
]

# -- CLI layer -------------------------------------------------------
seed_catalogue = commands.catalogue_of(families=FAMILIES, member_tiers=MEMBER_TIERS)
seed_quote = commands.calculator(
    quote_seed, "family", "fresh_bp:int", "years_stored:int", "harvest_grams:int"
)
seed_sowable = commands.delegate(sowable_now, "month:int")
seed_varieties = commands.lister("seed_varieties", order="name", filters=("family", "status"))
seed_variety_add = commands.creator(
    "seed_varieties",
    ("code", "name", "family", "sow_from_month", "sow_to_month", "packet_grams"),
)
seed_packets = commands.lister(
    "seed_packets", order="packed_year", filters=("status",), int_filters=("variety_id",)
)
seed_packet_add = commands.creator(
    "seed_packets",
    ("variety_id", "packed_year", "packets", "fresh_viability_bp", "donor_name"),
)
seed_packet_restock = commands.delegate(restock_packet, "packet_id:int", "packets:int")
seed_members = commands.lister("seed_members", order="name", filters=("tier", "status"))
seed_member_add = commands.creator("seed_members", ("name", "email", "tier", "joined_at"))
seed_borrow = commands.delegate(
    borrow_packets,
    "packet_id:int",
    "member_id:int",
    "packets:int",
    "borrowed_at:datestr",
    "due_at:datestr",
)
seed_loans = commands.lister("seed_loans", order="due_at", filters=("status",))
seed_return = commands.delegate(
    return_seed, "loan_id:int", "returned_at:datestr", "returned_grams:int", "at_year:int"
)
seed_germination_test = commands.delegate(
    test_germination,
    "packet_id:int",
    "tested_at:datestr",
    "tester_name",
    "sown:int",
    "sprouted:int",
)
seed_viability = commands.delegate(packet_viability, "packet_id:int", "at_year:int")
seed_loans_due = commands.delegate(loans_due, "at:date", "within_days:int=90")
seed_position = commands.delegate(variety_position, "variety_id:int", "at_year:int")
seed_summary_cmd = commands.delegate(seed_summary, "window")

COMMANDS = commands.registry(
    "seedlibrary",
    ("catalogue", "Seed families and member tiers.", seed_catalogue),
    ("quote", "Viability and packet count.", seed_quote),
    ("sowable", "Varieties sowable in a month.", seed_sowable),
    ("varieties", "Variety register (manager).", seed_varieties),
    ("variety-add", "Add a variety (manager).", seed_variety_add),
    ("packets", "Packet register (manager).", seed_packets),
    ("packet-add", "Add packets (manager).", seed_packet_add),
    ("packet-restock", "Restock packets (manager).", seed_packet_restock),
    ("members", "Member register (manager).", seed_members),
    ("member-add", "Register a member (manager).", seed_member_add),
    ("borrow", "Borrow seed packets.", seed_borrow),
    ("loans", "Loan register (manager).", seed_loans),
    ("return", "Return seed from a loan.", seed_return),
    ("germination-test", "Record a germination test.", seed_germination_test),
    ("viability", "One packet's viability (manager).", seed_viability),
    ("loans-due", "Seed loans due soon (manager).", seed_loans_due),
    ("position", "One variety's packets and loans (manager).", seed_position),
    ("summary", "Seed summary over a window (manager).", seed_summary_cmd),
)
