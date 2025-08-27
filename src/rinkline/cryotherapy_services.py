"""Service layer for cryotherapy: transactional domain logic.

Constants, pure rules, validators, and specs live in
``cryotherapy_domain``; this module keeps the functions that read
and write through the store and re-exports the domain names
existing callers import from here.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.cryotherapy_domain import (
    BOOKING_STATUSES,
    CHAMBER_SPEC,
    MAX_DIASTOLIC,
    MAX_SYSTOLIC,
    MIN_OXYGEN_BASIS_POINTS,
    NITROGEN_ML_PER_MINUTE,
    NITROGEN_SPEC,
    OXYGEN_SPEC,
    SCREENING_SPEC,
    SCREENING_VALID_DAYS,
    SESSION_GAP_MINUTES,
    SESSION_SPEC,
    SPECS,
    _chamber,
    fee_cents,
    max_duration_seconds,
    ml_from_litres,
    nitrogen_ml,
    refund_cents,
    screening_clears,
)
from rinkline.dates import parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Record, Store

__all__ = (
    "BOOKING_STATUSES",
    "CHAMBER_SPEC",
    "MAX_DIASTOLIC",
    "MAX_SYSTOLIC",
    "MIN_OXYGEN_BASIS_POINTS",
    "NITROGEN_ML_PER_MINUTE",
    "NITROGEN_SPEC",
    "OXYGEN_SPEC",
    "SCREENING_SPEC",
    "SCREENING_VALID_DAYS",
    "SESSION_GAP_MINUTES",
    "SESSION_SPEC",
    "SPECS",
    "book_session",
    "cancel_session",
    "chamber_position",
    "client_history",
    "cryo_summary",
    "fee_cents",
    "max_duration_seconds",
    "ml_from_litres",
    "nitrogen_ml",
    "quote_session",
    "record_oxygen_check",
    "record_screening",
    "refund_cents",
    "screening_clears",
    "screening_expiring",
)


def record_screening(
    store: Store,
    client_email: str,
    screened_at: str,
    systolic: int,
    diastolic: int,
    screener_name: str,
) -> Record:
    """Record a screening; clearance derives from the pressure ceilings."""
    cleared = screening_clears(systolic, diastolic)
    row = store.add(
        "cryo_screenings",
        client_email=client_email,
        screened_at=screened_at,
        systolic=systolic,
        diastolic=diastolic,
        cleared=1 if cleared else 0,
        screener_name=screener_name,
    )
    row["valid_until"] = (parse_ts(screened_at) + timedelta(days=SCREENING_VALID_DAYS)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    return row


def book_session(
    store: Store,
    chamber_id: int,
    client_name: str,
    client_email: str,
    starts_at: str,
    duration_seconds: int,
    temp_c: int,
    booked_at: str,
) -> Record:
    """Book a session; screening, caps, capacity, and fee are computed."""
    chamber = _chamber(store, chamber_id)
    row = store.add(
        "cryo_sessions",
        chamber_id=chamber_id,
        client_name=client_name,
        client_email=client_email,
        starts_at=starts_at,
        duration_seconds=duration_seconds,
        temp_c=temp_c,
        fee_cents=fee_cents(int(chamber["minute_cents"]), duration_seconds),
        booked_at=booked_at,
    )
    row["chamber_label"] = chamber["label"]
    row["nitrogen_ml"] = nitrogen_ml(duration_seconds, 1)
    return row


def cancel_session(store: Store, session_id: int, cancelled_at: str) -> Record:
    """Cancel on the refund ladder, exact cents recorded on the row."""
    session = store.get_in("cryo_sessions", session_id, ("booked",), "session")
    refund = refund_cents(int(session["fee_cents"]), str(session["starts_at"]), cancelled_at)
    row = store.transition("cryo_sessions", session_id, "cancelled", {"refunded_cents": refund})
    row["kept_cents"] = int(session["fee_cents"]) - refund
    return row


def record_oxygen_check(
    store: Store, chamber_id: int, checked_at: str, oxygen_basis_points: int, checker_name: str
) -> Record:
    """Record room oxygen; the verdict derives from the floor."""
    passed = oxygen_basis_points >= MIN_OXYGEN_BASIS_POINTS
    row = store.add(
        "cryo_oxygen_checks",
        chamber_id=chamber_id,
        checked_at=checked_at,
        oxygen_basis_points=oxygen_basis_points,
        passed=1 if passed else 0,
        checker_name=checker_name,
    )
    row["room_open"] = passed
    return row


def screening_expiring(store: Store, at: datetime, days: int) -> list[Record]:
    """Cleared screenings lapsing inside a horizon at an explicit date."""
    if not 0 <= days <= 365:
        raise ValidationError(f"days must be 0-365: {days}")
    latest: dict[str, Record] = {}
    for row in store.list("cryo_screenings", where={"status": "recorded"}):
        key = str(row["client_email"]).lower()
        if key not in latest or parse_ts(str(row["screened_at"])) > parse_ts(
            str(latest[key]["screened_at"])
        ):
            latest[key] = row
    rows: list[Record] = []
    for row in latest.values():
        if not int(row["cleared"]):
            continue
        lapses = parse_ts(str(row["screened_at"])) + timedelta(days=SCREENING_VALID_DAYS)
        if at <= lapses <= at + timedelta(days=days):
            rows.append(
                {
                    "client_email": row["client_email"],
                    "screened_at": row["screened_at"],
                    "lapses_at": lapses.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "days_left": (lapses - at).days,
                }
            )
    return sorted(rows, key=lambda item: str(item["lapses_at"]))


def chamber_position(store: Store, chamber_id: int) -> Record:
    """Sessions, money, nitrogen, and oxygen failures for one chamber."""
    chamber = _chamber(store, chamber_id)
    sessions = store.list("cryo_sessions", where={"chamber_id": chamber_id})
    live = [row for row in sessions if row["status"] in ("booked", "completed")]
    nitrogen = store.list("cryo_nitrogen", where={"chamber_id": chamber_id, "status": "recorded"})
    checks = store.list(
        "cryo_oxygen_checks", where={"chamber_id": chamber_id, "status": "recorded"}
    )
    return {
        "chamber_id": chamber_id,
        "label": chamber["label"],
        "status": chamber["status"],
        "sessions": len(sessions),
        "exposure_seconds": commands.total_cents(live, "duration_seconds"),
        "fees_cents": commands.total_cents(live, "fee_cents"),
        "refunded_cents": commands.total_cents(sessions, "refunded_cents"),
        "nitrogen_delivered_ml": commands.total_cents(nitrogen, "volume_ml"),
        "nitrogen_cost_cents": commands.total_cents(nitrogen, "cost_cents"),
        "oxygen_failures": sum(1 for row in checks if not int(row["passed"])),
    }


def cryo_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Sessions, screenings, nitrogen, and oxygen checks in a window."""
    sessions = store.between("cryo_sessions", "starts_at", start, end)
    live = [row for row in sessions if row["status"] in ("booked", "completed")]
    screenings = store.between("cryo_screenings", "screened_at", start, end)
    nitrogen = store.between("cryo_nitrogen", "delivered_at", start, end)
    checks = store.between("cryo_oxygen_checks", "checked_at", start, end)
    return {
        "sessions": len(sessions),
        "sessions_by_status": commands.counts_by(sessions, "status", BOOKING_STATUSES),
        "fees_cents": commands.total_cents(live, "fee_cents"),
        "refunded_cents": commands.total_cents(sessions, "refunded_cents"),
        "screenings": len(screenings),
        "screenings_cleared": sum(1 for row in screenings if int(row["cleared"])),
        "nitrogen_cost_cents": commands.total_cents(nitrogen, "cost_cents"),
        "oxygen_failures": sum(
            1 for row in checks if row["status"] == "recorded" and not int(row["passed"])
        ),
    }


def quote_session(minute_cents: int, duration_seconds: int, temp_c: int) -> Record:
    """Fee, cap, and nitrogen for a planned session (viewer-safe)."""
    cap = max_duration_seconds(temp_c)
    if duration_seconds > cap:
        raise ValidationError(f"{duration_seconds} seconds exceeds the {cap}-second cap")
    return {
        "duration_seconds": duration_seconds,
        "temp_c": temp_c,
        "max_duration_seconds": cap,
        "fee_cents": fee_cents(minute_cents, duration_seconds),
        "nitrogen_ml": nitrogen_ml(duration_seconds, 1),
    }


def client_history(store: Store, client_email: str) -> list[Record]:
    """One client's screenings and sessions, oldest first."""
    rows: list[Record] = []
    for screening in store.list("cryo_screenings", order="screened_at"):
        if str(screening["client_email"]).lower() != client_email.lower():
            continue
        rows.append(
            {
                "kind": "screening",
                "at": screening["screened_at"],
                "status": "cleared" if int(screening["cleared"]) else "refused",
                "fee_cents": 0,
            }
        )
    for session in store.list("cryo_sessions", order="starts_at"):
        if str(session["client_email"]).lower() != client_email.lower():
            continue
        rows.append(
            {
                "kind": "session",
                "at": session["starts_at"],
                "status": session["status"],
                "fee_cents": session["fee_cents"],
            }
        )
    return sorted(rows, key=lambda row: str(row["at"]))
