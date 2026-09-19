"""Sessions slice: area capacity, overlap, category pricing, refunds."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from rinkline import sessions
from rinkline.commands import Context
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store

START = "2026-12-26T18:00:00Z"
END = "2026-12-26T20:00:00Z"


def add(ctx_factory: Callable[[str], Context], sheet: Record, **over: str) -> Record:
    args = {
        "sheet_id": str(sheet["id"]),
        "title": "Public skate",
        "starts_at": START,
        "ends_at": END,
        "base_price_cents": "1200",
    }
    args.update(over)
    return sessions.add_session(ctx_factory("manager"), args)


def test_capacity_derived_from_area(ctx_factory: Callable[[str], Context], sheet: Record) -> None:
    assert sessions.capacity_for_area(1800.0) == 225
    session = add(ctx_factory, sheet)
    assert session["capacity"] == 225


def test_capacity_above_safe_ceiling_rejected(
    ctx_factory: Callable[[str], Context], sheet: Record
) -> None:
    with pytest.raises(ValidationError, match="exceeds safe capacity 225"):
        add(ctx_factory, sheet, capacity="226")
    pinned = add(ctx_factory, sheet, capacity="100")
    assert pinned["capacity"] == 100


def test_overlap_rejected_but_back_to_back_ok(
    ctx_factory: Callable[[str], Context], sheet: Record
) -> None:
    add(ctx_factory, sheet)
    with pytest.raises(ConflictError, match="overlaps session"):
        add(ctx_factory, sheet, starts_at="2026-12-26T19:00:00Z", ends_at="2026-12-26T21:00:00Z")
    later = add(ctx_factory, sheet, starts_at=END, ends_at="2026-12-26T22:00:00Z")
    assert later["starts_at"] == END


def test_duration_bounds(ctx_factory: Callable[[str], Context], sheet: Record) -> None:
    with pytest.raises(ValidationError, match="30-240 minutes"):
        add(ctx_factory, sheet, ends_at="2026-12-26T18:15:00Z")
    with pytest.raises(ValidationError, match="30-240 minutes"):
        add(ctx_factory, sheet, ends_at="2026-12-26T23:30:00Z")
    with pytest.raises(ValidationError, match="end after it starts"):
        add(ctx_factory, sheet, ends_at=START)


def test_category_pricing_exact() -> None:
    assert sessions.admission_price_cents(1200, "adult") == 1200
    assert sessions.admission_price_cents(1200, "child") == 720
    assert sessions.admission_price_cents(1200, "concession") == 900
    assert sessions.admission_price_cents(999, "child") == 599  # 599.4 rounds down
    with pytest.raises(ValidationError, match="unknown admission category"):
        sessions.admission_price_cents(1200, "vip")


def test_admission_capacity_and_full_session(
    ctx_factory: Callable[[str], Context], sheet: Record
) -> None:
    session = add(ctx_factory, sheet, capacity="2")
    for name in ("Sam", "Jo"):
        admission = sessions.admit(
            ctx_factory("operator"),
            {"session_id": str(session["id"]), "skater_name": name, "category": "child"},
        )
        assert admission["price_cents"] == 720
    with pytest.raises(ConflictError, match="is full"):
        sessions.admit(
            ctx_factory("operator"), {"session_id": str(session["id"]), "skater_name": "Late"}
        )
    listed = sessions.list_sessions(ctx_factory("viewer"), {})
    assert listed[0]["places_left"] == 0


def test_cancelled_session_takes_no_admissions(
    ctx_factory: Callable[[str], Context], sheet: Record
) -> None:
    session = add(ctx_factory, sheet)
    sessions.cancel_session(ctx_factory("manager"), {"id": str(session["id"])})
    with pytest.raises(ConflictError, match="is cancelled"):
        sessions.admit(
            ctx_factory("operator"), {"session_id": str(session["id"]), "skater_name": "Sam"}
        )


def test_refund_only_before_start(
    ctx_factory: Callable[[str], Context], sheet: Record, store: Store
) -> None:
    future = add(
        ctx_factory,
        sheet,
        starts_at="2027-01-02T18:00:00Z",
        ends_at="2027-01-02T20:00:00Z",
    )
    admission = sessions.admit(
        ctx_factory("operator"),
        {"session_id": str(future["id"]), "skater_name": "Sam"},
    )
    # The refund is judged at the operator's explicit --at, never
    # the wall clock: the same admission refuses once --at reaches
    # the start, and a missing --at refuses outright.
    with pytest.raises(ValidationError, match="--at is required"):
        sessions.refund(ctx_factory("manager"), {"id": str(admission["id"])})
    refunded = sessions.refund(
        ctx_factory("manager"), {"id": str(admission["id"]), "at": "2027-01-02T17:59:00Z"}
    )
    assert refunded["status"] == "refunded"

    live = add(
        ctx_factory,
        sheet,
        starts_at="2027-01-03T18:00:00Z",
        ends_at="2027-01-03T20:00:00Z",
        title="Already running",
    )
    live_admission = sessions.admit(
        ctx_factory("operator"),
        {"session_id": str(live["id"]), "skater_name": "Jo"},
    )
    with pytest.raises(ConflictError, match="after the session has started"):
        sessions.refund(
            ctx_factory("manager"), {"id": str(live_admission["id"]), "at": "2027-01-03T18:00:00Z"}
        )
    assert store.get("admissions", int(live_admission["id"]))["status"] == "admitted"


def test_waitlist_position_counts_rows_ahead_in_sql(
    ctx_factory: Callable[[str], Context], sheet: Record, store: Store
) -> None:
    session = add(ctx_factory, sheet, capacity="1")
    sessions.admit(
        ctx_factory("operator"),
        {"session_id": str(session["id"]), "skater_name": "Sam", "category": "adult"},
    )
    session_id = int(session["id"])
    first = sessions.join_waitlist(store, session_id, "Jo", "adult", "2026-12-26T10:00:00Z")
    assert first["position"] == 1
    # Same joined_at as Jo: the later row queues behind her.
    tied = sessions.join_waitlist(store, session_id, "Kim", "adult", "2026-12-26T10:00:00Z")
    assert tied["position"] == 2
    # An earlier joined_at jumps ahead of both waiting rows.
    early = sessions.join_waitlist(store, session_id, "Ash", "adult", "2026-12-26T09:00:00Z")
    assert early["position"] == 1
