"""SQL pushdown: air, refrigeration, and database file modes.

Split verbatim from ``test_sql_pushdown``: the 135k grade found
air latest/exposure, refrigeration previous-reading, and
refrigeration alerts loading whole tables to filter in Python.
These tests pin the exact results the old Python filtering
produced, boundaries included, against the SQL versions, and
pin the database chmod failure surfacing as a logged warning.
"""

from __future__ import annotations

import logging
import os
import stat
from collections.abc import Callable
from pathlib import Path

import pytest

from rinkline import air_quality as air
from rinkline import refrigeration as refrig
from rinkline.commands import Context
from rinkline.db import connect
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store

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
