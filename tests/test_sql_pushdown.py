"""SQL pushdown fixes: identical results, bounded queries.

The 135k grade found air latest/exposure, refrigeration
previous-reading, and refrigeration alerts loading whole tables
to filter in Python. These tests pin the exact results the old
Python filtering produced — boundaries included — against the
SQL versions, and pin the database chmod failure surfacing as a
logged warning instead of silence.
"""

from __future__ import annotations

import logging
import os
import stat
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

from rinkline import air_quality as air
from rinkline import angling_club as angling
from rinkline import chess_club as chess
from rinkline import choir, group_bookings, subject_access
from rinkline import refrigeration as refrig
from rinkline.commands import Context
from rinkline.db import connect
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store
from rinkline.units import notice_refund_cents

Ctx = Callable[[str], Context]


def _air(
    store: Store,
    sheet_id: int,
    at: str,
    co: float,
    *,
    no2: float = 0.1,
    co2: int = 600,
    vent: bool = True,
) -> Record:
    return store.create(
        "air_readings",
        {
            "sheet_id": sheet_id,
            "measured_at": at,
            "co_ppm": co,
            "no2_ppm": no2,
            "co2_ppm": co2,
            "ventilation_on": vent,
        },
    )


def _second_sheet(store: Store) -> Record:
    return store.create(
        "ice_sheets",
        {"name": "Second rink", "length_m": 40, "width_m": 20, "current_thickness_mm": 30},
    )


def test_air_latest_picks_newest_per_sheet_with_id_tiebreak(
    store: Store, sheet: Record, ctx_factory: Ctx
) -> None:
    other = _second_sheet(store)
    _air(store, int(sheet["id"]), "2027-01-10T09:00:00Z", 4.0)
    _air(store, int(sheet["id"]), "2027-01-10T11:00:00Z", 12.0)
    # Same stamp as the previous row: the later insert wins, as
    # the old fold-over-ordered-rows implementation resolved it.
    tied = _air(store, int(sheet["id"]), "2027-01-10T11:00:00Z", 8.0)
    _air(store, int(other["id"]), "2027-01-10T08:00:00Z", 3.0)
    rows = air.latest(ctx_factory("viewer"), {})
    assert [row["sheet_id"] for row in rows] == [sheet["id"], other["id"]]
    assert rows[0]["id"] == tied["id"]
    assert rows[0]["co_ppm"] == 8.0
    assert rows[1]["co_ppm"] == 3.0


def test_air_exposure_window_boundaries_exact(
    store: Store, sheet: Record, ctx_factory: Ctx
) -> None:
    sid = int(sheet["id"])
    _air(store, sid, "2027-01-10T08:59:00Z", 50.0)  # before window
    _air(store, sid, "2027-01-10T09:00:00Z", 20.0)  # at start: in
    _air(store, sid, "2027-01-10T09:30:00Z", 5.0)
    _air(store, sid, "2027-01-10T10:00:00Z", 40.0)  # at end: out (half-open)
    report = air.exposure(
        ctx_factory("viewer"),
        {"sheet_id": str(sid), "from": "2027-01-10T09:00:00Z", "to": "2027-01-10T10:00:00Z"},
    )
    assert report["readings"] == 2
    assert report["covered_minutes"] == 30.0
    assert report["co_twa_ppm"] == 20.0
    assert report["warning_minutes"] == {"co": 30.0, "no2": 0.0, "co2": 0.0}
    assert report["peak_co_ppm"] == 20.0
    empty = air.exposure(
        ctx_factory("viewer"),
        {"sheet_id": str(sid), "from": "2027-02-01T00:00:00Z", "to": "2027-02-02T00:00:00Z"},
    )
    assert empty["readings"] == 0
    assert empty["co_twa_ppm"] is None
    assert empty["peak_co_ppm"] is None


def test_air_summary_counts_in_sql(store: Store, sheet: Record, ctx_factory: Ctx) -> None:
    sid = int(sheet["id"])
    _air(store, sid, "2027-01-10T09:00:00Z", 4.0)
    _air(store, sid, "2027-01-10T10:00:00Z", 15.0, vent=False)  # warning, alert
    _air(store, sid, "2027-01-10T11:00:00Z", 35.0)  # alarm, recorded
    _air(store, sid, "2027-03-10T11:00:00Z", 35.0, vent=False)  # outside window
    summary = air.summary(
        ctx_factory("viewer"),
        {"from": "2027-01-01T00:00:00Z", "to": "2027-02-01T00:00:00Z"},
    )
    assert summary == {
        "readings": 3,
        "by_level": {"ok": 1, "warning": 1, "alarm": 1},
        "alerts_open": 1,
        "ventilation_off_share": 0.3333,
    }
    empty = air.summary(
        ctx_factory("viewer"),
        {"from": "2028-01-01T00:00:00Z", "to": "2028-02-01T00:00:00Z"},
    )
    assert empty == {
        "readings": 0,
        "by_level": {},
        "alerts_open": 0,
        "ventilation_off_share": None,
    }


def _energy(store: Store, sheet_id: int, at: str, meter: float, *, brine: float = -12.0) -> Record:
    return store.create(
        "energy_readings",
        {
            "sheet_id": sheet_id,
            "recorded_at": at,
            "brine_temp_c": brine,
            "ice_temp_c": -4.0,
            "ambient_temp_c": 2.0,
            "compressor_load_pct": 60.0,
            "meter_kwh": meter,
        },
    )


def test_refrigeration_previous_reading_still_guards_inserts(store: Store, sheet: Record) -> None:
    sid = int(sheet["id"])
    _energy(store, sid, "2027-01-10T09:00:00Z", 1_000.0)
    _energy(store, sid, "2027-01-10T10:00:00Z", 1_100.0)
    with pytest.raises(ValidationError, match="must be after the previous"):
        _energy(store, sid, "2027-01-10T10:00:00Z", 1_200.0)
    with pytest.raises(ValidationError, match="went backwards"):
        _energy(store, sid, "2027-01-10T11:00:00Z", 1_050.0)
    # Another sheet has no predecessor, so its meter starts free.
    other = _second_sheet(store)
    row = _energy(store, int(other["id"]), "2027-01-10T09:30:00Z", 10.0)
    assert row["status"] == "ok"


def test_refrigeration_alerts_latest_per_sheet_ack_aware(
    store: Store, sheet: Record, ctx_factory: Ctx
) -> None:
    sid = int(sheet["id"])
    other = _second_sheet(store)
    _energy(store, sid, "2027-01-10T09:00:00Z", 1_000.0, brine=-6.0)  # warning, superseded
    latest_bad = _energy(store, sid, "2027-01-10T10:00:00Z", 1_100.0, brine=-4.0)  # critical
    _energy(store, int(other["id"]), "2027-01-10T09:00:00Z", 500.0, brine=-7.0)  # warning
    _energy(store, int(other["id"]), "2027-01-10T10:00:00Z", 560.0)  # recovered: no alert
    rows = refrig.alerts(ctx_factory("viewer"), {})
    assert [row["id"] for row in rows] == [latest_bad["id"]]
    assert rows[0]["acknowledged"] is False
    assert rows[0]["acknowledged_by"] is None
    refrig.acknowledge(
        ctx_factory("operator"),
        {"reading_id": str(latest_bad["id"]), "acknowledged_at": "2027-01-10T10:05:00Z"},
    )
    rows = refrig.alerts(ctx_factory("viewer"), {"sheet_id": str(sid)})
    assert rows[0]["acknowledged"] is True
    assert rows[0]["acknowledged_by"] == "operator-one"
    assert refrig.alerts(ctx_factory("viewer"), {"sheet_id": str(other["id"])}) == []
    with pytest.raises(ConflictError, match="already acknowledged"):
        refrig.acknowledge(
            ctx_factory("operator"),
            {"reading_id": str(latest_bad["id"]), "acknowledged_at": "2027-01-10T10:06:00Z"},
        )


def test_refrigeration_window_inclusive_and_forecast_basis(
    store: Store, sheet: Record, ctx_factory: Ctx
) -> None:
    sid = int(sheet["id"])
    _energy(store, sid, "2027-01-10T09:00:00Z", 1_000.0)
    _energy(store, sid, "2027-01-10T21:00:00Z", 1_120.0)
    _energy(store, sid, "2027-01-11T09:00:00Z", 1_240.0)
    # Inclusive end: the 21:00 reading at --to is inside.
    report = refrig.efficiency(
        ctx_factory("viewer"),
        {"sheet_id": str(sid), "from": "2027-01-10T09:00:00Z", "to": "2027-01-10T21:00:00Z"},
    )
    assert report["readings"] == 2
    assert report["energy_kwh"] == 120.0
    assert report["hours"] == 12.0
    forecast = refrig.forecast_report(
        ctx_factory("viewer"),
        {"sheet_id": str(sid), "days": "10", "cents_per_kwh": "30"},
    )
    assert forecast["basis_readings"] == 3
    assert forecast["observed_kwh_per_day"] == 240.0
    assert forecast["projected_kwh"] == 2_400.0
    assert forecast["projected_cost_cents"] == 72_000


def test_db_chmod_failure_warns_instead_of_silence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def refuse(_path: object, _mode: int) -> None:
        raise OSError("read-only filesystem")

    monkeypatch.setattr(os, "chmod", refuse)
    with caplog.at_level(logging.WARNING, logger="rinkline.db"):
        conn = connect(tmp_path / "warned.db")
    conn.close()
    warnings = [record for record in caplog.records if record.levelno == logging.WARNING]
    assert warnings
    assert "could not restrict database permissions to 0600" in warnings[0].getMessage()
    assert "read-only filesystem" in warnings[0].getMessage()


def test_db_file_stays_owner_only(tmp_path: Path) -> None:
    path = tmp_path / "private.db"
    conn = connect(path)
    conn.close()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


# -- 165k grade: whole-table/N+1 pushdown equivalence -----------------


def test_group_summary_sql_aggregates_empty_and_live_only(
    store: Store, sheet: Record, ctx_factory: Ctx
) -> None:
    empty = group_bookings.group_summary(
        ctx_factory("manager"), {"from": "2027-02-01T00:00:00Z", "to": "2027-03-01T00:00:00Z"}
    )
    assert empty == {
        "bookings": 0,
        "by_status": {},
        "skaters_booked": 0,
        "skaters_checked_in": 0,
        "booked_total_cents": 0,
        "collected_cents": 0,
        "outstanding_cents": 0,
    }
    # Direct rows: live booked/confirmed/completed plus a cancelled
    # row inside the window and a live row outside it.
    rows = [
        ("booked", 20, 0, 18_000, 4_500, "2027-02-10T18:00:00Z"),
        ("confirmed", 30, 12, 24_300, 24_300, "2027-02-11T18:00:00Z"),
        ("completed", 10, 10, 9_000, 9_000, "2027-02-12T18:00:00Z"),
        ("cancelled", 40, 0, 28_800, 7_200, "2027-02-13T18:00:00Z"),
        ("booked", 50, 0, 36_000, 0, "2027-03-05T18:00:00Z"),
    ]
    for status_name, skaters, checked, price, paid, starts in rows:
        store.conn.execute(
            "INSERT INTO group_bookings (organiser_name, contact_email, sheet_id,"
            " starts_at, ends_at, skaters, price_cents, deposit_cents, paid_cents,"
            " checked_in, status, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?)",
            (
                "Org",
                "org@example.org",
                sheet["id"],
                starts,
                starts,
                skaters,
                price,
                paid,
                checked,
                status_name,
                starts,
                starts,
            ),
        )
    store.conn.commit()
    summary = group_bookings.group_summary(
        ctx_factory("manager"), {"from": "2027-02-01T00:00:00Z", "to": "2027-03-01T00:00:00Z"}
    )
    assert summary == {
        "bookings": 4,
        "by_status": {"booked": 1, "confirmed": 1, "completed": 1, "cancelled": 1},
        "skaters_booked": 60,
        "skaters_checked_in": 22,
        "booked_total_cents": 51_300,
        "collected_cents": 37_800,
        "outstanding_cents": 13_500,
    }


def test_subject_overdue_sql_filter_grouping_and_empty(store: Store) -> None:
    at = datetime(2027, 2, 15, 9, tzinfo=UTC)
    assert subject_access.overdue_requests(store, at) == []
    late = subject_access.lodge_request(store, "Late One", "access", "2027-01-01T09:00:00Z")
    progress = subject_access.lodge_request(store, "Mid One", "erasure", "2026-12-20T09:00:00Z")
    subject_access.verify_identity(store, int(progress["id"]), "2026-12-21T09:00:00Z")
    subject_access.lodge_request(store, "Fresh One", "portability", "2027-02-20T09:00:00Z")
    done = subject_access.lodge_request(store, "Done One", "access", "2026-12-01T09:00:00Z")
    subject_access.verify_identity(store, int(done["id"]), "2026-12-02T09:00:00Z")
    subject_access.fulfil_request(store, int(done["id"]), "2027-01-20T09:00:00Z", 3, "email", "Op")
    overdue = subject_access.overdue_requests(store, at)
    # Received group first even though the in-progress deadline is
    # earlier: the old per-status loop's exact order.
    assert [row["request_id"] for row in overdue] == [late["id"], progress["id"]]
    assert [row["days_overdue"] for row in overdue] == [15, 27]


def test_chess_standings_bound_in_and_empty_night(store: Store) -> None:
    night = store.create(
        "chess_nights",
        {
            "title": "Pushdown night",
            "starts_at": "2027-01-16T19:00:00Z",
            "ends_at": "2027-01-16T22:00:00Z",
            "boards": 4,
            "fee_cents": 300,
        },
    )
    assert chess.night_standings(store, int(night["id"])) == []
    white = store.create(
        "chess_players",
        {
            "name": "White Wren",
            "email": "wren@example.org",
            "rating": 1_600,
            "member_until": "2027-12-31T00:00:00Z",
        },
    )
    black = store.create(
        "chess_players",
        {
            "name": "Black Bex",
            "email": "bex@example.org",
            "rating": 1_500,
            "member_until": "2027-12-31T00:00:00Z",
        },
    )
    chess.record_game(
        store,
        int(night["id"]),
        int(white["id"]),
        int(black["id"]),
        1,
        "caro_kann",
        "white_win",
        37,
        "2027-01-16T20:00:00Z",
    )
    standings = chess.night_standings(store, int(night["id"]))
    assert [
        (row["name"], row["points_bp"], row["average_opponent_rating"]) for row in standings
    ] == [
        ("White Wren", 10_000, 1_485),
        ("Black Bex", 0, 1_614),
    ]
    assert store.get_many("chess_players", []) == {}
    assert set(store.get_many("chess_players", [white["id"], white["id"]])) == {white["id"]}


def test_angling_standings_bound_in_and_empty_match(store: Store) -> None:
    water = store.create(
        "angling_waters",
        {"code": "LAKE-1", "name": "Mill Lake", "kind": "lake", "pegs_count": 10},
    )
    match = angling.schedule_match(
        store, int(water["id"]), "Round 1", "2027-01-10T09:00:00Z", "2027-01-10T15:00:00Z", 1_000
    )
    assert angling.match_standings(store, int(match["id"])) == []
    ann = store.create(
        "angling_members",
        {
            "name": "Angler Ann",
            "email": "ann@example.org",
            "category": "adult",
            "joined_at": "2026-09-01T09:00:00Z",
        },
    )
    bob = store.create(
        "angling_members",
        {
            "name": "Angler Bob",
            "email": "bob@example.org",
            "category": "adult",
            "joined_at": "2026-09-01T09:00:00Z",
        },
    )
    ann_entry = angling.enter_match(store, int(match["id"]), int(ann["id"]), 3)
    bob_entry = angling.enter_match(store, int(match["id"]), int(bob["id"]), 5)
    angling.check_in_entry(store, int(ann_entry["id"]))
    angling.check_in_entry(store, int(bob_entry["id"]))
    angling.start_match(store, int(match["id"]))
    angling.record_catch(
        store, int(ann_entry["id"]), "carp", 9_500, 700, "2027-01-10T10:00:00Z", True
    )
    angling.record_catch(
        store, int(bob_entry["id"]), "pike", 7_200, 900, "2027-01-10T10:30:00Z", True
    )
    table = angling.match_standings(store, int(match["id"]))
    assert [
        (row["member_name"], row["weight_grams"], row["fish"], row["rank"]) for row in table
    ] == [
        ("Angler Ann", 9_500, 1, 1),
        ("Angler Bob", 7_200, 1, 2),
    ]


def test_choir_position_bound_in_and_empty_programme(store: Store) -> None:
    performance = store.create(
        "choir_performances",
        {
            "title": "Winter concert",
            "starts_at": "2027-01-31T19:30:00Z",
            "venue_label": "Hall",
            "base_ticket_cents": 1_000,
            "interval": 1,
        },
    )
    with pytest.raises(ValidationError, match="no programme pieces"):
        choir.performance_position(store, int(performance["id"]))
    singer = choir.register_singer(
        store, "Singer Sue", "sue@example.org", "soprano", 20, 6_000, "2026-09-01T19:00:00Z"
    )
    piece = store.create(
        "choir_pieces",
        {
            "title": "O Salutaris",
            "composer": "Elgar",
            "language": "latin",
            "duration_seconds": 300,
            "difficulty": 2,
            "copies": 5,
        },
    )
    choir.add_programme_piece(store, int(performance["id"]), int(piece["id"]), 1)
    choir.issue_copy(store, int(piece["id"]), int(singer["id"]), "2027-01-10T19:00:00Z")
    position = choir.performance_position(store, int(performance["id"]))
    assert position["pieces"] == 1
    assert position["music_seconds"] == 300
    assert position["copies_issued"] == 1


def test_notice_refund_both_call_shapes_one_home() -> None:
    start, cancel = "2027-02-10T18:00:00Z", "2027-01-20T18:00:00Z"
    # Day shape: full at 14+ days, half (rounded down) at 7-13, else 0.
    assert (
        notice_refund_cents(10_001, start, cancel, full_notice_days=14, half_notice_days=7)
        == 10_001
    )
    assert (
        notice_refund_cents(
            10_001, start, "2027-02-01T18:00:00Z", full_notice_days=14, half_notice_days=7
        )
        == 5_000
    )
    assert (
        notice_refund_cents(
            10_001, start, "2027-02-08T18:00:00Z", full_notice_days=14, half_notice_days=7
        )
        == 0
    )
    # Ladder shape: identical money at the equivalent tiers.
    tiers = ((14 * 24, 10_000), (7 * 24, 5_000))
    assert notice_refund_cents(10_001, start, cancel, tiers) == 10_001
    assert notice_refund_cents(10_001, start, "2027-02-01T18:00:00Z", tiers) == 5_000
    assert notice_refund_cents(10_001, start, "2027-02-08T18:00:00Z", tiers) == 0
    with pytest.raises(ValidationError, match="paid_cents"):
        notice_refund_cents(-1, start, cancel, full_notice_days=14, half_notice_days=7)
    with pytest.raises(ValidationError, match="fee_cents"):
        notice_refund_cents(-1, start, cancel, tiers)
    with pytest.raises(ValidationError, match="half < full"):
        notice_refund_cents(100, start, cancel, full_notice_days=7, half_notice_days=7)
    with pytest.raises(ValidationError, match="not both"):
        notice_refund_cents(100, start, cancel, tiers, full_notice_days=14, half_notice_days=7)
    with pytest.raises(ValidationError, match="needs tiers"):
        notice_refund_cents(100, start, cancel)


def test_identifier_regex_one_home() -> None:
    from rinkline import db, migrations_sql, store_spec

    assert db.__dict__["IDENTIFIER_RE"] is store_spec.IDENTIFIER_RE
    assert migrations_sql.__dict__["IDENTIFIER_RE"] is store_spec.IDENTIFIER_RE
    assert db.quote_identifier("group_bookings") == '"group_bookings"'
    with pytest.raises(Exception, match="unsafe SQL identifier"):
        db.quote_identifier("x; DROP TABLE y")
