"""Service layer for goalie kit: transactional logic.

Constants, pure rules, validators, and specs live in
``goalie_kit_domain``; this module keeps the functions that read
and write through the store.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.goalie_kit_domain import (
    DAMAGE_KINDS,
    DRYING_HOURS,
    PIECES,
    covered_span_mm,
    deposit_for,
    mask_expires_at,
    pad_fits,
)
from rinkline.store import Record, Store


# -- service layer ---------------------------------------------------
def add_kit(
    store: Store,
    code: str,
    piece: str,
    size_label: str,
    pad_length_mm: int,
    manufactured_at: str | None,
) -> Record:
    """Add one piece; the deposit derives from the catalogue."""
    entry = store.add(
        "goalie_kit_items",
        code=code,
        piece=piece,
        size_label=size_label,
        pad_length_mm=pad_length_mm,
        manufactured_at=manufactured_at,
        deposit_cents=deposit_for(piece),
    )
    entry["mask_expires_at"] = mask_expires_at(manufactured_at) if manufactured_at else None
    return entry


def loan_kit(
    store: Store,
    kit_id: int,
    borrower_name: str,
    ankle_knee_mm: int,
    loaned_at: str,
    due_at: str,
) -> Record:
    """Loan one piece after fit, certification, and drying checks."""
    loaned = parse_ts(loaned_at, "loaned_at")
    if parse_ts(due_at, "due_at") <= loaned:
        raise ValidationError("due_at must fall after loaned_at")
    with store.transaction():
        kit = store.get_in("goalie_kit_items", kit_id, ("available",), "goalie kit")
        if kit["available_from"] and loaned < parse_ts(str(kit["available_from"])):
            raise ConflictError(f"kit {kit['code']} is still drying until {kit['available_from']}")
        if kit["piece"] == "leg_pads" and not pad_fits(
            ankle_knee_mm, int(kit["pad_length_mm"]), str(kit["size_label"])
        ):
            raise ConflictError(
                f"pad {kit['code']} does not cover a {ankle_knee_mm} mm ankle-to-knee"
            )
        if kit["piece"] == "mask" and loaned >= parse_ts(
            mask_expires_at(str(kit["manufactured_at"]))
        ):
            raise ConflictError(f"mask {kit['code']} certification has expired")
        entry = store.add(
            "goalie_kit_loans",
            kit_id=kit_id,
            borrower_name=borrower_name,
            ankle_knee_mm=ankle_knee_mm,
            loaned_at=loaned_at,
            due_at=due_at,
            deposit_held_cents=int(kit["deposit_cents"]),
        )
        store.patch("goalie_kit_items", kit_id, status="on_loan")
    entry["covered_span_mm"] = (
        covered_span_mm(ankle_knee_mm, str(kit["size_label"]))
        if kit["piece"] == "leg_pads"
        else None
    )
    return entry


def return_kit(store: Store, loan_id: int, returned_at: str) -> Record:
    """Return a loan; the piece dries for a day before reuse."""
    returned = parse_ts(returned_at, "returned_at")
    with store.transaction():
        loan = store.get("goalie_kit_loans", loan_id)
        if loan["status"] != "out":
            raise ConflictError(f"loan #{loan_id} is {loan['status']}")
        if returned < parse_ts(str(loan["loaned_at"])):
            raise ValidationError("returned_at cannot precede loaned_at")
        damage = store.sum_field(
            "goalie_kit_damage",
            "charge_cents",
            {"loan_id": loan_id, "status": "recorded", "waived": 0},
        )
        entry = store.transition(
            "goalie_kit_loans",
            loan_id,
            "returned",
            {"returned_at": returned_at, "damage_cents": damage},
        )
        ready = format_ts(returned + timedelta(hours=DRYING_HOURS))
        store.patch("goalie_kit_items", int(loan["kit_id"]), status="drying", available_from=ready)
    entry["deposit_refund_cents"] = max(0, int(loan["deposit_held_cents"]) - damage)
    entry["available_from"] = ready
    entry["late_minutes"] = max(
        0, int((returned - parse_ts(str(loan["due_at"]))).total_seconds() // 60)
    )
    return entry


def record_damage(
    store: Store, loan_id: int, kind: str, charge_cents: int, found_at: str
) -> Record:
    """Record damage against an open loan, capped at the deposit."""
    parse_ts(found_at, "found_at")
    with store.transaction():
        loan = store.get("goalie_kit_loans", loan_id)
        if loan["status"] != "out":
            raise ConflictError(f"loan #{loan_id} is {loan['status']}; damage is settled")
        already = store.sum_field(
            "goalie_kit_damage", "charge_cents", {"loan_id": loan_id, "status": "recorded"}
        )
        if already + charge_cents > int(loan["deposit_held_cents"]):
            raise ConflictError("damage charges cannot pass the deposit held")
        entry = store.add(
            "goalie_kit_damage",
            loan_id=loan_id,
            kind=kind,
            charge_cents=charge_cents,
            found_at=found_at,
        )
    entry["damage_total_cents"] = already + charge_cents
    return entry


def release_dried(store: Store, kit_id: int, at: str) -> Record:
    """Move a dried piece back to available once its day is up."""
    moment = parse_ts(at, "at")
    kit = store.get("goalie_kit_items", kit_id)
    if kit["status"] != "drying":
        raise ConflictError(f"kit {kit['code']} is {kit['status']}, not drying")
    if kit["available_from"] and moment < parse_ts(str(kit["available_from"])):
        raise ConflictError(f"kit {kit['code']} dries until {kit['available_from']}")
    return store.patch("goalie_kit_items", kit_id, status="available")


def goalie_kit_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Loans, damage, and deposits over a window, in SQL."""
    w = store.window(start, end)
    return {
        "loans": w.count("goalie_kit_loans", "loaned_at"),
        "deposits_held_cents": w.total("goalie_kit_loans", "deposit_held_cents", "loaned_at"),
        "damage_cents": w.total("goalie_kit_damage", "charge_cents", "found_at", waived=0),
        "damage_by_kind": w.groups("goalie_kit_damage", "kind", DAMAGE_KINDS, "found_at"),
        "kit_by_piece": w.groups("goalie_kit_items", "piece", PIECES),
        "kit_by_status": w.groups(
            "goalie_kit_items", "status", ("available", "on_loan", "drying", "repair", "retired")
        ),
        "out_now": store.count("goalie_kit_loans", {"status": "out"}),
    }
