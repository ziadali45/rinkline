"""Service layer for the model railway club: transactional logic.

Constants, pure scale rules, validators, and specs live in
``model_railway_domain``; this module keeps the functions that
read and write through the store.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.errors import ConflictError, ValidationError
from rinkline.model_railway_domain import (
    ENTRY_STATUSES,
    EXHIBITION_STATUSES,
    FAULT_KINDS,
    LAYOUT_STATUSES,
    POWER_KINDS,
    SCALES,
    SEVERITIES,
    derailment_bp,
    exhibition_fee_cents,
    fault_priority_bp,
    gradient_bp,
    power_draw_tenths_watt,
    scale_speed_tenths_kmh,
)
from rinkline.store import Record, Store


def enter_exhibition(
    store: Store, exhibition_id: int, layout_id: int, operator_name: str, operator_email: str
) -> Record:
    """Enter a layout; fee, capacity, and duplicates checked live."""
    exhibition = store.get("rail_exhibitions", exhibition_id)
    layout = store.get("rail_layouts", layout_id)
    fee = exhibition_fee_cents(
        int(exhibition["base_fee_cents"]), str(layout["scale"]), int(layout["frontage_m"])
    )
    row = store.add(
        "rail_entries",
        exhibition_id=exhibition_id,
        layout_id=layout_id,
        operator_name=operator_name,
        operator_email=operator_email,
        fee_cents=fee,
    )
    row["fee_cents"] = fee
    row["layout_code"] = layout["code"]
    row["places_left"] = int(exhibition["capacity"]) - store.count(
        "rail_entries",
        {"exhibition_id": exhibition_id, "status": ("entered", "confirmed", "shown")},
    )
    return row


def confirm_entry(store: Store, entry_id: int) -> Record:
    """Confirm an entry once the operator has paid the fee."""
    return store.transition("rail_entries", entry_id, "confirmed")


def withdraw_entry(store: Store, entry_id: int) -> Record:
    """Withdraw an entry, freeing its exhibition place."""
    return store.transition("rail_entries", entry_id, "withdrawn")


def record_session(
    store: Store,
    layout_id: int,
    starts_at: str,
    ends_at: str,
    operator_name: str,
    trains_run: int,
    derailments: int,
) -> Record:
    """Record a running session; the derailment share is computed."""
    share = derailment_bp(derailments, trains_run)
    row = store.add(
        "rail_sessions",
        layout_id=layout_id,
        starts_at=starts_at,
        ends_at=ends_at,
        operator_name=operator_name,
        trains_run=trains_run,
        derailments=derailments,
        derailment_bp=share,
    )
    row["derailment_bp"] = share
    row["flagged"] = 1 if share > 2_000 else 0
    return row


def report_fault(
    store: Store,
    locomotive_id: int,
    reported_at: str,
    reporter_name: str,
    kind: str,
    severity: str,
) -> Record:
    """Report a fault; a grounded loco leaves the running roster."""
    loco = store.get("rail_locomotives", locomotive_id)
    with store.transaction():
        row = store.add(
            "rail_faults",
            locomotive_id=locomotive_id,
            reported_at=reported_at,
            reporter_name=reporter_name,
            kind=kind,
            severity=severity,
        )
        if severity == "grounded" and loco["status"] in ("available", "on_layout"):
            store.transition("rail_locomotives", locomotive_id, "under_repair")
    row["priority_bp"] = fault_priority_bp(severity, 0)
    return row


def start_repair(store: Store, fault_id: int) -> Record:
    """Move a reported fault into the workshop queue."""
    return store.transition("rail_faults", fault_id, "in_workshop")


def resolve_fault(store: Store, fault_id: int, cost_cents: int) -> Record:
    """Resolve a fault at a stated cost; the loco returns if clear."""
    if cost_cents < 0:
        raise ValidationError("cost_cents must not be negative")
    fault = store.get_in("rail_faults", fault_id, ("reported", "in_workshop"), "fault")
    loco_id = int(fault["locomotive_id"])
    with store.transaction():
        if fault["status"] == "reported":
            store.transition("rail_faults", fault_id, "in_workshop")
        row = store.patch("rail_faults", fault_id, cost_cents=cost_cents)
        row = store.transition("rail_faults", fault_id, "resolved")
        open_faults = store.count(
            "rail_faults",
            {"locomotive_id": loco_id, "status": ("reported", "in_workshop")},
        )
        loco = store.get("rail_locomotives", loco_id)
        if open_faults == 0 and loco["status"] == "under_repair":
            store.transition("rail_locomotives", loco_id, "available")
    row["cost_cents"] = cost_cents
    row["locomotive_status"] = store.get("rail_locomotives", loco_id)["status"]
    return row


def open_faults(store: Store, at: datetime) -> list[Record]:
    """Open faults by workshop priority at a stated date."""
    rows = store.list(
        "rail_faults", where={"status": ("reported", "in_workshop")}, order="reported_at"
    )
    for row in rows:
        reported = str(row["reported_at"])[:10]
        age = (at.date() - datetime.fromisoformat(reported).date()).days
        if age < 0:
            raise ValidationError("at sits before a fault was reported")
        row["age_days"] = age
        row["priority_bp"] = fault_priority_bp(str(row["severity"]), age)
        row["locomotive_code"] = store.get("rail_locomotives", int(row["locomotive_id"]))["code"]
    rows.sort(key=lambda item: -int(item["priority_bp"]))
    return rows


def exhibitions_due(store: Store, at: datetime, within_days: int) -> list[Record]:
    """Scheduled exhibitions starting inside a stated horizon."""
    rows = store.list_due(
        "rail_exhibitions", "starts_at", at, within_days, where={"status": "scheduled"}
    )
    for row in rows:
        row["entered"] = store.count(
            "rail_entries",
            {"exhibition_id": row["id"], "status": ("entered", "confirmed", "shown")},
        )
        row["places_left"] = int(row["capacity"]) - int(row["entered"])
    return rows


def layout_position(store: Store, layout_id: int) -> Record:
    """Locos, sessions, derailments, and entries for one layout."""
    layout = store.get("rail_layouts", layout_id)
    trains = store.sum_field("rail_sessions", "trains_run", {"layout_id": layout_id})
    derailed = store.sum_field("rail_sessions", "derailments", {"layout_id": layout_id})
    return {
        "layout_id": layout_id,
        "code": layout["code"],
        "name": layout["name"],
        "scale": layout["scale"],
        "status": layout["status"],
        "locomotives": store.count("rail_locomotives", {"layout_id": layout_id}),
        "locos_available": store.count(
            "rail_locomotives", {"layout_id": layout_id, "status": "available"}
        ),
        "sessions": store.count("rail_sessions", {"layout_id": layout_id}),
        "trains_run": trains,
        "derailments": derailed,
        "derailment_bp": derailment_bp(derailed, trains) if trains else 0,
        "entries": store.count("rail_entries", {"layout_id": layout_id}),
        "entry_fees_cents": store.sum_field(
            "rail_entries", "fee_cents", {"layout_id": layout_id, "status": "confirmed"}
        ),
    }


def exhibition_position(store: Store, exhibition_id: int) -> Record:
    """Entries, fees, and places left for one exhibition."""
    exhibition = store.get("rail_exhibitions", exhibition_id)
    entered = store.count(
        "rail_entries",
        {"exhibition_id": exhibition_id, "status": ("entered", "confirmed", "shown")},
    )
    if entered > int(exhibition["capacity"]):
        raise ConflictError("exhibition holds more entries than its capacity")
    return {
        "exhibition_id": exhibition_id,
        "title": exhibition["title"],
        "venue": exhibition["venue"],
        "status": exhibition["status"],
        "capacity": exhibition["capacity"],
        "entered": entered,
        "places_left": int(exhibition["capacity"]) - entered,
        "fees_cents": store.sum_field(
            "rail_entries", "fee_cents", {"exhibition_id": exhibition_id, "status": "confirmed"}
        ),
        "scales": sorted(
            {
                str(store.get("rail_layouts", int(row["layout_id"]))["scale"])
                for row in store.list("rail_entries", where={"exhibition_id": exhibition_id})
            }
        ),
    }


def railway_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Layouts, exhibitions, sessions, and faults in a window."""
    window = store.window(start, end)
    return {
        "layouts_by_scale": store.group_counts("rail_layouts", "scale", choices=SCALES),
        "layouts_by_status": store.group_counts("rail_layouts", "status", choices=LAYOUT_STATUSES),
        "locos_by_power": store.group_counts("rail_locomotives", "power_kind", choices=POWER_KINDS),
        "exhibitions": window.count("rail_exhibitions", "starts_at"),
        "exhibitions_by_status": store.group_counts(
            "rail_exhibitions", "status", choices=EXHIBITION_STATUSES
        ),
        "entries_by_status": store.group_counts("rail_entries", "status", choices=ENTRY_STATUSES),
        "sessions": window.count("rail_sessions", "starts_at", status="recorded"),
        "trains_run": window.total("rail_sessions", "trains_run", "starts_at", status="recorded"),
        "derailments": window.total("rail_sessions", "derailments", "starts_at", status="recorded"),
        "faults": window.count("rail_faults", "reported_at"),
        "faults_by_kind": store.group_counts("rail_faults", "kind", choices=FAULT_KINDS),
        "faults_by_severity": store.group_counts("rail_faults", "severity", choices=SEVERITIES),
        "repair_cost_cents": store.sum_field("rail_faults", "cost_cents", {"status": "resolved"}),
    }


def quote_railway(
    scale: str, model_mm_per_second: int, rise_mm: int, run_mm: int, frontage_m: int
) -> Record:
    """Scale speed, gradient, and frontage fee for a shape."""
    return {
        "scale": scale,
        "speed_tenths_kmh": scale_speed_tenths_kmh(model_mm_per_second, scale),
        "gradient_bp": gradient_bp(rise_mm, run_mm),
        "frontage_fee_cents": exhibition_fee_cents(0, scale, frontage_m),
        "power_tenths_watt": power_draw_tenths_watt(4, 500, 150),
    }
