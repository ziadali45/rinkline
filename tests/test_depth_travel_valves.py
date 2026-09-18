"""Team travel, mixing valves, and the shared depth helpers.

Driver rest, fuel and carbon arithmetic, the safe blend band,
fail-safe shutoff, and the recorded-spec / window / migration
builders are asserted at the values where they flip or refuse.
"""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import mixing_valves, team_travel
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.migrations import MIGRATIONS
from rinkline.migrations_sql import migration, table
from rinkline.store import Store, recorded_spec, specs_of, stamp, text

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def test_fuel_carbon_and_rest_arithmetic() -> None:
    assert team_travel.fuel_ml_per_km(1250, 340) == 272
    assert team_travel.co2_grams(340) == 91120
    assert team_travel.rest_shortfall_minutes(269, 0) == 0
    assert team_travel.rest_shortfall_minutes(270, 30) == 15
    assert team_travel.rest_shortfall_minutes(270, 45) == 0
    with pytest.raises(ValidationError, match="must be positive"):
        team_travel.fuel_ml_per_km(0, 340)


def test_trip_booking_legs_expenses_and_finish(ctx_factory: Ctx, store: Store) -> None:
    with pytest.raises(ValidationError, match="returns_at must sit after"):
        team_travel.plan_trip(
            store, "U16", "Northgate", "2027-02-01T08:00:00Z", "2027-02-01T08:00:00Z", 24
        )
    trip = team_travel.plan_trip(
        store, "U16", "Northgate", "2027-02-01T08:00:00Z", "2027-02-01T22:00:00Z", 24
    )
    tid = int(trip["id"])
    with pytest.raises(ConflictError, match="is planned"):
        team_travel.record_leg(store, tid, "2027-02-01T08:30:00Z", 1250, 340, 270, 0)
    team_travel.book_coach(
        store, tid, "2027-01-20T09:00:00Z", "CoachCo", "coach", "Driver One", 48000
    )
    leg = team_travel.record_leg(store, tid, "2027-02-01T08:30:00Z", 1250, 340, 270, 0)
    assert leg["fuel_ml_per_km"] == 272
    assert leg["co2_grams"] == 91120
    with pytest.raises(ConflictError, match="still owes 15 minutes"):
        team_travel.record_leg(store, tid, "2027-02-01T13:30:00Z", 400, 110, 120, 30)
    with pytest.raises(ConflictError, match="limit is 270"):
        team_travel.record_leg(store, tid, "2027-02-01T14:00:00Z", 400, 110, 271, 45)
    team_travel.record_leg(store, tid, "2027-02-01T18:00:00Z", 1250, 330, 255, 45)
    team_travel.record_expense(store, tid, "2027-02-01T12:00:00Z", "tolls", 1800, "bridge")
    team_travel.finish_trip(store, tid, "completed", "2027-02-01T22:30:00Z")
    with pytest.raises(ConflictError, match="is completed"):
        team_travel.record_expense(store, tid, "2027-02-02T09:00:00Z", "meals", 900, "")
    report = team_travel.travel_summary(store, JAN, MAR)
    assert report["booking_cost_cents"] == 48000
    assert report["distance_km_tenths"] == 2500
    assert report["fuel_litres_tenths"] == 670
    assert report["co2_grams"] == 179560
    assert report["expenses_cents"] == 1800
    for command in ("travel book", "travel expense", "travel summary"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
    require_permission(ctx_factory("viewer").actor, "travel trips")
    require_permission(ctx_factory("operator").actor, "travel leg")


def test_blend_band_and_fail_safe() -> None:
    assert mixing_valves.blend_hot_bps(600, 100, 400) == 6000
    assert mixing_valves.mixed_in_band(380) is True
    assert mixing_valves.mixed_in_band(430) is True
    assert mixing_valves.mixed_in_band(431) is False
    assert mixing_valves.test_passes(600, 410, 10) is True
    assert mixing_valves.test_passes(600, 410, 11) is False
    assert mixing_valves.test_passes(540, 410, 5) is False
    with pytest.raises(ValidationError, match="between cold and hot"):
        mixing_valves.blend_hot_bps(600, 100, 650)


def test_valve_failure_service_retest_and_retire(ctx_factory: Ctx, store: Store) -> None:
    with pytest.raises(ValidationError, match="inside the safe band"):
        mixing_valves.register_valve(store, "TMV-9", "tmv3", "Showers", 440)
    valve = mixing_valves.register_valve(store, "TMV-1", "tmv3", "Showers", 410)
    vid = int(valve["id"])
    good = mixing_valves.test_valve(
        store, vid, "2027-01-10T09:00:00Z", 600, 100, 410, 6, "operator-one"
    )
    assert good["passed"] == 1
    assert good["blend_hot_bps"] == 6200
    bad = mixing_valves.test_valve(
        store, vid, "2027-02-10T09:00:00Z", 600, 100, 415, 25, "operator-one"
    )
    assert bad["passed"] == 0
    assert store.get("mixing_valves", vid)["status"] == "failed"
    with pytest.raises(ValidationError, match="next_service_at must sit after"):
        mixing_valves.service_valve(
            store, vid, "2027-02-11T09:00:00Z", "cartridge_a", 7500, "2027-02-11T09:00:00Z"
        )
    mixing_valves.service_valve(
        store, vid, "2027-02-11T09:00:00Z", "cartridge_a", 7500, "2028-02-11T09:00:00Z"
    )
    retest = mixing_valves.test_valve(
        store, vid, "2027-02-11T11:00:00Z", 600, 100, 408, 4, "operator-one"
    )
    assert retest["passed"] == 1
    assert store.get("mixing_valves", vid)["status"] == "in_service"
    with pytest.raises(ConflictError, match="isolate the valve"):
        mixing_valves.retire_valve(store, vid, "2027-02-12T09:00:00Z")
    mixing_valves.isolate_valve(store, vid, "2027-02-12T10:00:00Z", "refit", "operator-one")
    retired = mixing_valves.retire_valve(store, vid, "2027-02-13T09:00:00Z")
    assert retired["status"] == "retired"
    report = mixing_valves.valve_summary(store, JAN, MAR)
    assert report["tests"] == 3
    assert report["tests_failed"] == 1
    assert report["cartridge_cost_cents"] == 7500
    assert report["isolations"] == 1
    for command in ("mixingvalves register", "mixingvalves service", "mixingvalves summary"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
    require_permission(ctx_factory("viewer").actor, "mixingvalves valves")


def test_recorded_spec_specs_of_and_window_refusals(store: Store) -> None:
    event = recorded_spec("depth_events", noted_at=stamp(), note=text(max_length=40))
    assert [field.name for field in event.fields] == ["noted_at", "note", "status"]
    assert event.transitions == {"recorded": ("void",), "void": ()}
    with pytest.raises(ValueError, match="must not declare its own status"):
        recorded_spec("depth_bad", status=text())
    with pytest.raises(ValueError, match="declared twice"):
        specs_of(event, event)
    with pytest.raises(ValidationError, match="end must sit after"):
        store.window(MAR, JAN)
    window = store.window(JAN, MAR)
    assert window.count("mixing_valves", "created_at") == 0
    assert window.groups("mixing_valves", "kind", mixing_valves.VALVE_KINDS)["tmv3"] == 0


def test_migration_table_renders_the_shipped_frame() -> None:
    rendered = migration(
        table(
            "depth_widgets",
            "code TEXT NOT NULL UNIQUE",
            "status TEXT NOT NULL DEFAULT 'ready'",
            index=("idx_depth_widgets_status", "status, code"),
        )
    )
    assert rendered == (
        "\n"
        "        CREATE TABLE depth_widgets (\n"
        "            id INTEGER PRIMARY KEY,\n"
        "            code TEXT NOT NULL UNIQUE,\n"
        "            status TEXT NOT NULL DEFAULT 'ready',\n"
        "            created_at TEXT NOT NULL, updated_at TEXT NOT NULL\n"
        "        );\n"
        "        CREATE INDEX idx_depth_widgets_status\n"
        "            ON depth_widgets (status, code);\n"
        "        "
    )
    with pytest.raises(ValueError, match="not a safe SQL identifier"):
        table("Bad Name", "code TEXT NOT NULL")
    with pytest.raises(ValueError, match="not a plain declaration"):
        table("depth_widgets", "code TEXT; DROP TABLE actors")


def test_shipped_migration_sql_matches_pinned_checksums(conn: sqlite3.Connection) -> None:
    """Every shipped row renders to its pinned checksum.

    Checksums are not stored beside the SQL in code; they are
    computed from it and pinned in ``schema_migrations`` when a
    database applies them. So this iterates all of ``MIGRATIONS``,
    recomputes each checksum from the rendered SQL, checks the
    stored row a fresh database recorded, and folds every
    version/name/checksum into one pinned digest. Editing any
    shipped SQL (or renaming/reordering a row) breaks the digest;
    appending a migration must consciously extend the pin.
    """
    stored = {
        int(row["version"]): (str(row["name"]), str(row["checksum"]))
        for row in conn.execute("SELECT version, name, checksum FROM schema_migrations")
    }
    assert len(MIGRATIONS) == 315
    assert len(stored) == len(MIGRATIONS)
    folded = []
    for position, shipped in enumerate(MIGRATIONS, start=1):
        assert shipped.version == position
        rendered = hashlib.sha256(shipped.sql.encode("utf-8")).hexdigest()
        assert rendered == shipped.checksum
        assert stored[shipped.version] == (shipped.name, rendered)
        folded.append(f"{shipped.version}:{shipped.name}:{rendered}")
    digest = hashlib.sha256("\n".join(folded).encode("utf-8")).hexdigest()
    assert digest == "8ebf83121b44c8b1f59e6f1db8d062b5f4834df9cf902ad08839c5fc7189ec6c"
