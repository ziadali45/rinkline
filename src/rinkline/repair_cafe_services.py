"""Service layer for the repair cafe: transactional domain logic.

Constants, pure rules, validators, and specs live in
``repair_cafe_domain``; this module keeps the functions that read
and write through the store and re-exports the domain names
existing callers import from here.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ValidationError
from rinkline.repair_cafe_domain import CARBON_SAVED_BASIS_POINTS as CARBON_SAVED_BASIS_POINTS
from rinkline.repair_cafe_domain import ITEM_SPEC as ITEM_SPEC
from rinkline.repair_cafe_domain import ITEM_STATUSES as ITEM_STATUSES
from rinkline.repair_cafe_domain import JOB_OUTCOMES as JOB_OUTCOMES
from rinkline.repair_cafe_domain import JOB_SPEC as JOB_SPEC
from rinkline.repair_cafe_domain import JOB_STATUSES as JOB_STATUSES
from rinkline.repair_cafe_domain import MAX_SESSION_MINUTES as MAX_SESSION_MINUTES
from rinkline.repair_cafe_domain import PART_SPEC as PART_SPEC
from rinkline.repair_cafe_domain import PART_STATUSES as PART_STATUSES
from rinkline.repair_cafe_domain import PART_USE_SPEC as PART_USE_SPEC
from rinkline.repair_cafe_domain import REPAIRER_SPEC as REPAIRER_SPEC
from rinkline.repair_cafe_domain import REPAIRER_STATUSES as REPAIRER_STATUSES
from rinkline.repair_cafe_domain import SESSION_SPEC as SESSION_SPEC
from rinkline.repair_cafe_domain import SESSION_STATUSES as SESSION_STATUSES
from rinkline.repair_cafe_domain import SKILLS as SKILLS
from rinkline.repair_cafe_domain import SLOT_MINUTES as SLOT_MINUTES
from rinkline.repair_cafe_domain import SPECS as SPECS
from rinkline.repair_cafe_domain import _session as _session
from rinkline.repair_cafe_domain import basis_points as basis_points
from rinkline.repair_cafe_domain import carbon_saved_grams as carbon_saved_grams
from rinkline.repair_cafe_domain import grams_from_kg as grams_from_kg
from rinkline.repair_cafe_domain import queue_wait_minutes as queue_wait_minutes
from rinkline.repair_cafe_domain import session_slots as session_slots
from rinkline.repair_cafe_domain import success_basis_points as success_basis_points
from rinkline.repair_cafe_domain import suggested_donation_cents as suggested_donation_cents
from rinkline.store import Record, Store


def register_item(
    store: Store,
    session_id: int,
    owner_name: str,
    owner_email: str,
    category: str,
    description: str,
    weight_grams: int,
) -> Record:
    """Queue an item; the session slot count is checked live."""
    row = store.add(
        "cafe_items",
        session_id=session_id,
        owner_name=owner_name,
        owner_email=owner_email,
        category=category,
        description=description,
        weight_grams=weight_grams,
    )
    queued = store.count("cafe_items", {"session_id": session_id, "status": "queued"})
    session = _session(store, session_id)
    row["queue_position"] = queued
    row["estimated_wait_minutes"] = queue_wait_minutes(queued - 1, int(session["benches"]))
    return row


def start_job(store: Store, item_id: int, repairer_id: int, bench: int, started_at: str) -> Record:
    """Start a repair; the item moves with the job in one transaction."""
    with store.transaction():
        row = store.add(
            "cafe_jobs",
            item_id=item_id,
            repairer_id=repairer_id,
            bench=bench,
            started_at=started_at,
        )
        store.transition("cafe_items", item_id, "in_repair")
    row["bench"] = bench
    return row


def use_part(store: Store, job_id: int, part_id: int, quantity: int) -> Record:
    """Fit parts to a job; stock is counted live and may deplete."""
    part = store.get("cafe_parts", part_id)
    with store.transaction():
        row = store.add(
            "cafe_part_uses",
            job_id=job_id,
            part_id=part_id,
            quantity=quantity,
            total_cents=quantity * int(part["unit_cost_cents"]),
        )
        used = store.sum_field(
            "cafe_part_uses", "quantity", {"part_id": part_id, "status": "recorded"}
        )
        row["stock_left"] = int(part["stock"]) - used
        if row["stock_left"] == 0 and part["status"] == "available":
            store.transition("cafe_parts", part_id, "depleted")
    return row


def finish_job(
    store: Store,
    job_id: int,
    finished_at: str,
    outcome: str,
    labour_minutes: int,
    donation_cents: int,
) -> Record:
    """Finish a job; parts total, item state, and carbon together."""
    job = store.get_in("cafe_jobs", job_id, ("in_progress",), "repair job")
    item = store.get("cafe_items", int(job["item_id"]))
    parts_cents = store.sum_field(
        "cafe_part_uses", "total_cents", {"job_id": job_id, "status": "recorded"}
    )
    with store.transaction():
        row = store.transition(
            "cafe_jobs",
            job_id,
            "finished",
            {
                "finished_at": finished_at,
                "outcome": outcome,
                "labour_minutes": labour_minutes,
                "parts_cents": parts_cents,
                "donation_cents": donation_cents,
            },
        )
        store.transition(
            "cafe_items",
            int(item["id"]),
            "unfixable" if outcome == "unfixable" else "fixed",
        )
    row["suggested_donation_cents"] = suggested_donation_cents(parts_cents, labour_minutes)
    row["carbon_saved_grams"] = (
        carbon_saved_grams(str(item["category"]), int(item["weight_grams"]))
        if outcome != "unfixable"
        else 0
    )
    return row


def restock_part(store: Store, part_id: int, quantity: int) -> Record:
    """Add stock back; a depleted part returns to the shelf."""
    if quantity < 1:
        raise ValidationError("quantity must be positive")
    part = store.get("cafe_parts", part_id)
    with store.transaction():
        row = store.patch("cafe_parts", part_id, stock=int(part["stock"]) + quantity)
        if part["status"] == "depleted":
            row = store.transition("cafe_parts", part_id, "available")
    row["stock"] = int(part["stock"]) + quantity
    return row


def repairers_due(store: Store, at: datetime, within_days: int) -> list[Record]:
    """Active repairers whose insurance lapses inside a horizon."""
    if not 0 <= within_days <= 365:
        raise ValidationError("within_days must be 0-365")
    rows = store.list_between(
        "cafe_repairers",
        "insured_until",
        format_ts(at),
        format_ts(at + timedelta(days=within_days)),
        where={"status": "active"},
    )
    for row in rows:
        row["days_left"] = (parse_ts(str(row["insured_until"])) - at).days
    return rows


def session_position(store: Store, session_id: int) -> Record:
    """Queue, jobs, donations, and carbon for one repair session."""
    session = _session(store, session_id)
    items = store.list("cafe_items", where={"session_id": session_id})
    item_ids = {int(row["id"]) for row in items}
    jobs = [row for row in store.list("cafe_jobs") if int(row["item_id"]) in item_ids]
    finished = [row for row in jobs if row["status"] == "finished"]
    fixed = [row for row in finished if row["outcome"] in ("fixed", "partial")]
    carbon = sum(
        carbon_saved_grams(
            str(store.get("cafe_items", int(job["item_id"]))["category"]),
            int(store.get("cafe_items", int(job["item_id"]))["weight_grams"]),
        )
        for job in fixed
    )
    return {
        "session_id": session_id,
        "title": session["title"],
        "status": session["status"],
        "slots": session_slots(
            str(session["starts_at"]), str(session["ends_at"]), int(session["benches"])
        ),
        "items_by_status": store.group_counts(
            "cafe_items", "status", where={"session_id": session_id}, choices=ITEM_STATUSES
        ),
        "jobs_finished": len(finished),
        "success_basis_points": (
            success_basis_points(len(fixed), len(finished)) if finished else 0
        ),
        "parts_cents": sum(int(row["parts_cents"]) for row in finished),
        "donations_cents": sum(int(row["donation_cents"]) for row in finished),
        "labour_minutes": sum(int(row["labour_minutes"]) for row in finished),
        "carbon_saved_grams": carbon,
    }


def repair_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Sessions, items, jobs, donations, and carbon over a window."""
    window = store.window(start, end)
    sessions = window.rows("cafe_sessions", "starts_at")
    jobs = window.rows("cafe_jobs", "started_at", status="finished")
    fixed = [row for row in jobs if row["outcome"] in ("fixed", "partial")]
    carbon = 0
    for job in fixed:
        item = store.get("cafe_items", int(job["item_id"]))
        carbon += carbon_saved_grams(str(item["category"]), int(item["weight_grams"]))
    return {
        "sessions": len(sessions),
        "items_by_status": store.group_counts("cafe_items", "status", choices=ITEM_STATUSES),
        "jobs_finished": len(jobs),
        "success_basis_points": success_basis_points(len(fixed), len(jobs)) if jobs else 0,
        "parts_cents": sum(int(row["parts_cents"]) for row in jobs),
        "donations_cents": sum(int(row["donation_cents"]) for row in jobs),
        "carbon_saved_grams": carbon,
        "repairers_active": store.count("cafe_repairers", {"status": "active"}),
        "parts_depleted": store.count("cafe_parts", {"status": "depleted"}),
    }


def quote_repair(category: str, weight_grams: int, parts_cents: int, labour_minutes: int) -> Record:
    """Donation suggestion and carbon for a repair shape (viewer-safe)."""
    return {
        "category": category,
        "suggested_donation_cents": suggested_donation_cents(parts_cents, labour_minutes),
        "carbon_saved_grams": carbon_saved_grams(category, weight_grams),
        "slot_minutes": SLOT_MINUTES,
    }
