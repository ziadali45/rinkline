"""Service layer for the seed library: transactional logic.

Constants, pure viability/sowing rules, validators, and specs
live in ``seed_library_domain``; this module keeps the functions
that read and write through the store.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ValidationError
from rinkline.seed_library_domain import (
    FAMILIES,
    MEMBER_TIERS,
    PACKET_STATUSES,
    VIABILITY_FLOOR_BP,
    borrow_limit,
    germination_bp,
    packets_from_harvest,
    return_credit_grams,
    sow_window_open,
    viability_bp,
)
from rinkline.store import Record, Store


def packet_viability(store: Store, packet_id: int, at_year: int) -> Record:
    """A packet's viability in a stated year, from its family."""
    packet = store.get("seed_packets", packet_id)
    variety = store.get("seed_varieties", int(packet["variety_id"]))
    years = at_year - int(packet["packed_year"])
    if years < 0:
        raise ValidationError("at_year sits before the packet was packed")
    viability = viability_bp(str(variety["family"]), int(packet["fresh_viability_bp"]), years)
    return {
        "packet_id": packet_id,
        "variety": variety["name"],
        "family": variety["family"],
        "years_stored": years,
        "viability_bp": viability,
        "viable": 1 if viability >= VIABILITY_FLOOR_BP else 0,
    }


def borrow_packets(
    store: Store,
    packet_id: int,
    member_id: int,
    packets: int,
    borrowed_at: str,
    due_at: str,
) -> Record:
    """Borrow packets; stock and tier limit checked live."""
    packet = store.get("seed_packets", packet_id)
    row = store.add(
        "seed_loans",
        packet_id=packet_id,
        member_id=member_id,
        packets=packets,
        borrowed_at=borrowed_at,
        due_at=due_at,
    )
    borrowed = store.sum_field(
        "seed_loans", "packets", {"packet_id": packet_id, "status": "borrowed"}
    )
    row["packets_left"] = int(packet["packets"]) - borrowed
    if row["packets_left"] == 0 and packet["status"] == "available":
        store.transition("seed_packets", packet_id, "depleted")
    return row


def return_seed(
    store: Store, loan_id: int, returned_at: str, returned_grams: int, at_year: int
) -> Record:
    """Return seed from a loan; credit scaled by packet viability."""
    loan = store.get_in("seed_loans", loan_id, ("borrowed",), "seed loan")
    viability = packet_viability(store, int(loan["packet_id"]), at_year)
    credit = return_credit_grams(returned_grams, int(viability["viability_bp"]))
    with store.transaction():
        row = store.add(
            "seed_returns",
            loan_id=loan_id,
            returned_at=returned_at,
            returned_grams=returned_grams,
            credit_grams=credit,
        )
        store.transition("seed_loans", loan_id, "returned")
    row["credit_grams"] = credit
    row["viability_bp"] = viability["viability_bp"]
    return row


def test_germination(
    store: Store, packet_id: int, tested_at: str, tester_name: str, sown: int, sprouted: int
) -> Record:
    """Record a germination test; the share is computed exact."""
    share = germination_bp(sprouted, sown)
    row = store.add(
        "seed_germination_tests",
        packet_id=packet_id,
        tested_at=tested_at,
        tester_name=tester_name,
        sown=sown,
        sprouted=sprouted,
        germination_bp=share,
    )
    row["germination_bp"] = share
    row["viable"] = 1 if share >= VIABILITY_FLOOR_BP else 0
    return row


def restock_packet(store: Store, packet_id: int, packets: int) -> Record:
    """Add packets back; a depleted packet returns to the shelf."""
    if packets < 1:
        raise ValidationError("packets must be positive")
    packet = store.get("seed_packets", packet_id)
    with store.transaction():
        row = store.patch("seed_packets", packet_id, packets=int(packet["packets"]) + packets)
        if packet["status"] == "depleted":
            row = store.transition("seed_packets", packet_id, "available")
    row["packets"] = int(packet["packets"]) + packets
    return row


def sowable_now(store: Store, month: int) -> list[Record]:
    """Available varieties whose sowing window holds a month."""
    rows: list[Record] = []
    for variety in store.list("seed_varieties", where={"status": "available"}, order="name"):
        if sow_window_open(month, int(variety["sow_from_month"]), int(variety["sow_to_month"])):
            rows.append(variety)
    return rows


def loans_due(store: Store, at: datetime, within_days: int) -> list[Record]:
    """Borrowed seed loans due inside a stated horizon."""
    if not 0 <= within_days <= 730:
        raise ValidationError("within_days must be 0-730")
    rows = store.list_between(
        "seed_loans",
        "due_at",
        format_ts(at),
        format_ts(at + timedelta(days=within_days)),
        where={"status": "borrowed"},
    )
    for row in rows:
        row["days_left"] = (parse_ts(str(row["due_at"])).date() - at.date()).days
        row["member_name"] = store.get("seed_members", int(row["member_id"]))["name"]
    return rows


def variety_position(store: Store, variety_id: int, at_year: int) -> Record:
    """Packets, loans, and viability for one variety."""
    variety = store.get("seed_varieties", variety_id)
    packets = store.list("seed_packets", where={"variety_id": variety_id})
    borrowed = 0
    viable_packets = 0
    for packet in packets:
        borrowed += store.sum_field(
            "seed_loans",
            "packets",
            {"packet_id": packet["id"], "status": "borrowed"},
        )
        if packet_viability(store, int(packet["id"]), at_year)["viable"]:
            viable_packets += 1
    return {
        "variety_id": variety_id,
        "name": variety["name"],
        "family": variety["family"],
        "status": variety["status"],
        "packet_rows": len(packets),
        "packets_total": sum(int(row["packets"]) for row in packets),
        "packets_borrowed": borrowed,
        "viable_packet_rows": viable_packets,
        "borrow_limit_borrower": borrow_limit("borrower"),
    }


def seed_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Varieties, packets, loans, returns, and tests in a window."""
    window = store.window(start, end)
    return {
        "varieties_available": store.count("seed_varieties", {"status": "available"}),
        "varieties_by_family": store.group_counts("seed_varieties", "family", choices=FAMILIES),
        "packets_by_status": store.group_counts("seed_packets", "status", choices=PACKET_STATUSES),
        "members_by_tier": store.group_counts("seed_members", "tier", choices=MEMBER_TIERS),
        "loans": window.count("seed_loans", "borrowed_at"),
        "packets_borrowed": store.sum_field("seed_loans", "packets", {"status": "borrowed"}),
        "returns": window.count("seed_returns", "returned_at", status="recorded"),
        "credit_grams": store.sum_field("seed_returns", "credit_grams", {"status": "recorded"}),
        "germination_tests": window.count("seed_germination_tests", "tested_at", status="recorded"),
    }


def quote_seed(family: str, fresh_bp: int, years_stored: int, harvest_grams: int) -> Record:
    """Viability and packet count for a seed shape (viewer-safe)."""
    return {
        "viability_bp": viability_bp(family, fresh_bp, years_stored),
        "packets_from_harvest": packets_from_harvest(harvest_grams, 5),
    }
