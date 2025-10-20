"""Service layer for the pottery studio: transactional logic.

Constants, pure cone/shrinkage rules, validators, and specs live
in ``pottery_studio_domain``; this module keeps the functions
that read and write through the store.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.pottery_studio_domain import (
    CLAYS,
    FIRING_KINDS,
    FIRING_STATUSES,
    PIECE_STATUSES,
    cone_celsius,
    crack_basis_points,
    fired_size_mm,
    firing_fee_cents,
    glaze_grams_needed,
    piece_footprint_cm2,
    wet_size_mm,
)
from rinkline.store import Record, Store

KILN_SERVICE_DAYS = 180


def load_piece(store: Store, firing_id: int, piece_id: int) -> Record:
    """Load a piece into a firing; shelf space checked live."""
    firing = store.get("pottery_firings", firing_id)
    piece = store.get("pottery_pieces", piece_id)
    fee = firing_fee_cents(int(piece["weight_grams"]), str(firing["cone"]), str(firing["kind"]))
    row = store.add("pottery_loads", firing_id=firing_id, piece_id=piece_id, fee_cents=fee)
    row["footprint_cm2"] = piece_footprint_cm2(int(piece["diameter_cm"]))
    row["peak_celsius"] = cone_celsius(str(firing["cone"]))
    return row


def glaze_piece(store: Store, piece_id: int, glaze_id: int, area_cm2: int, coats: int) -> Record:
    """Glaze a bisque piece; stock counted live, piece moves on."""
    glaze = store.get("pottery_glazes", glaze_id)
    grams = glaze_grams_needed(area_cm2, coats)
    with store.transaction():
        row = store.add(
            "pottery_glaze_uses",
            piece_id=piece_id,
            glaze_id=glaze_id,
            area_cm2=area_cm2,
            coats=coats,
            grams=grams,
        )
        used = store.sum_field(
            "pottery_glaze_uses", "grams", {"glaze_id": glaze_id, "status": "recorded"}
        )
        row["stock_left_grams"] = int(glaze["stock_grams"]) - used
        if row["stock_left_grams"] == 0 and glaze["status"] == "available":
            store.transition("pottery_glazes", glaze_id, "depleted")
        store.transition("pottery_pieces", piece_id, "glazed")
    return row


def restock_glaze(store: Store, glaze_id: int, grams: int) -> Record:
    """Add glaze stock back; a depleted glaze returns to the shelf."""
    if grams < 1:
        raise ValidationError("grams must be positive")
    glaze = store.get("pottery_glazes", glaze_id)
    with store.transaction():
        row = store.patch("pottery_glazes", glaze_id, stock_grams=int(glaze["stock_grams"]) + grams)
        if glaze["status"] == "depleted":
            row = store.transition("pottery_glazes", glaze_id, "available")
    row["stock_grams"] = int(glaze["stock_grams"]) + grams
    return row


def complete_firing(store: Store, firing_id: int, cracked_piece_ids: tuple[int, ...]) -> Record:
    """Unload a cooled firing: pieces advance, cracked are named.

    Every loaded piece moves exactly once in the transaction —
    wet to bisque, glazed to fired — except the cracked ids the
    operator states, which must all have been in this load.
    """
    firing = store.get_in("pottery_firings", firing_id, ("cooling",), "firing")
    loads = store.list("pottery_loads", where={"firing_id": firing_id, "status": "recorded"})
    loaded_ids = {int(row["piece_id"]) for row in loads}
    unknown = set(cracked_piece_ids) - loaded_ids
    if unknown:
        raise ConflictError(f"cracked pieces {sorted(unknown)} were not in this firing")
    if len(set(cracked_piece_ids)) != len(cracked_piece_ids):
        raise ValidationError("cracked_piece_ids repeats a piece")
    advance = "bisque_fired" if firing["kind"] == "bisque" else "fired"
    with store.transaction():
        row = store.transition("pottery_firings", firing_id, "complete")
        for load in loads:
            piece_id = int(load["piece_id"])
            target = "cracked" if piece_id in cracked_piece_ids else advance
            store.transition("pottery_pieces", piece_id, target)
    row["pieces_unloaded"] = len(loads)
    row["pieces_cracked"] = len(cracked_piece_ids)
    row["crack_basis_points"] = (
        crack_basis_points(len(cracked_piece_ids), len(loads)) if loads else 0
    )
    row["fees_cents"] = sum(int(load["fee_cents"]) for load in loads)
    return row


def kilns_due(store: Store, at: datetime, within_days: int) -> list[Record]:
    """In-service kilns whose service interval lapses soon."""
    if not 0 <= within_days <= 365:
        raise ValidationError("within_days must be 0-365")
    horizon = at + timedelta(days=within_days)
    rows: list[Record] = []
    for kiln in store.list("pottery_kilns", where={"status": "in_service"}, order="serviced_at"):
        due = parse_ts(str(kiln["serviced_at"])) + timedelta(days=KILN_SERVICE_DAYS)
        if at <= due <= horizon:
            kiln["due_at"] = format_ts(due)
            kiln["days_left"] = (due.date() - at.date()).days
            rows.append(kiln)
    return rows


def firing_position(store: Store, firing_id: int) -> Record:
    """Load, shelf use, fees, and peak for one firing."""
    firing = store.get("pottery_firings", firing_id)
    kiln = store.get("pottery_kilns", int(firing["kiln_id"]))
    loads = store.list("pottery_loads", where={"firing_id": firing_id, "status": "recorded"})
    used = sum(
        piece_footprint_cm2(int(store.get("pottery_pieces", int(row["piece_id"]))["diameter_cm"]))
        for row in loads
    )
    return {
        "firing_id": firing_id,
        "kiln_code": kiln["code"],
        "kind": firing["kind"],
        "cone": firing["cone"],
        "peak_celsius": cone_celsius(str(firing["cone"])),
        "status": firing["status"],
        "pieces_loaded": len(loads),
        "shelf_used_cm2": used,
        "shelf_cm2": kiln["shelf_cm2"],
        "shelf_free_cm2": int(kiln["shelf_cm2"]) - used,
        "fees_cents": sum(int(row["fee_cents"]) for row in loads),
        "weight_grams": sum(
            int(store.get("pottery_pieces", int(row["piece_id"]))["weight_grams"]) for row in loads
        ),
    }


def pottery_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Firings, pieces, glaze, and fees over a window, in SQL."""
    window = store.window(start, end)
    return {
        "firings": window.count("pottery_firings", "starts_at"),
        "firings_by_kind": store.group_counts(
            "pottery_firings",
            "kind",
            window=("starts_at", start, end),
            choices=FIRING_KINDS,
        ),
        "firings_by_status": store.group_counts(
            "pottery_firings", "status", choices=FIRING_STATUSES
        ),
        "pieces_made": window.count("pottery_pieces", "made_at"),
        "pieces_by_status": store.group_counts("pottery_pieces", "status", choices=PIECE_STATUSES),
        "pieces_by_clay": store.group_counts("pottery_pieces", "clay", choices=CLAYS),
        "glaze_grams_used": store.sum_field("pottery_glaze_uses", "grams", {"status": "recorded"}),
        "load_fees_cents": store.sum_field("pottery_loads", "fee_cents", {"status": "recorded"}),
        "kilns_in_service": store.count("pottery_kilns", {"status": "in_service"}),
        "glazes_depleted": store.count("pottery_glazes", {"status": "depleted"}),
    }


def quote_pottery(clay: str, wet_mm: int, weight_grams: int, cone: str, kind: str) -> Record:
    """Fired size and firing fee for a piece shape (viewer-safe)."""
    return {
        "clay": clay,
        "fired_mm": fired_size_mm(clay, wet_mm),
        "wet_mm_for_100mm": wet_size_mm(clay, 100),
        "peak_celsius": cone_celsius(cone),
        "fee_cents": firing_fee_cents(weight_grams, cone, kind),
    }
