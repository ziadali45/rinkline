"""Public address: zone caps, emergency override, intelligibility.

An announcement over its zone level is refused, an emergency
mutes the live queue in its zone, sponsor seconds are capped
per zone hour, and a failed intelligibility test sidelines
the zone until a passing retest.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import public_address as pa
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Record, Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
MAR = datetime(2027, 3, 1, tzinfo=UTC)


def _zone(store: Store, label: str = "Bowl", max_db: int = 95) -> Record:
    return store.create(
        "pa_zones",
        {
            "label": label,
            "kind": "bowl",
            "max_level_db": max_db,
            "speaker_count": 24,
            "installed_at": "2027-01-01T09:00:00Z",
        },
    )


def _schedule(
    store: Store,
    zone_id: int,
    kind: str = "routine",
    starts: str = "2027-02-01T19:00:00Z",
    ends: str = "2027-02-01T19:01:00Z",
    level: int = 85,
) -> Record:
    return pa.schedule_announcement(
        store, zone_id, kind, f"{kind} message", starts, ends, level, "operator-one"
    )


def test_headroom_and_intelligibility_floor() -> None:
    assert pa.level_headroom_db(95, 85) == 10
    assert pa.quote_level(95, 96)["within_cap"] is False
    assert pa.intelligibility_passes(7_000) is True
    assert pa.intelligibility_passes(6_999) is False
    assert pa.sponsor_seconds_left(200) == 0
    assert pa.sponsor_seconds_left(45) == 75
    with pytest.raises(ValidationError, match="0-10000"):
        pa.intelligibility_passes(10_001)


def test_level_over_zone_cap_refused(store: Store) -> None:
    zone = _zone(store)
    with pytest.raises(ValidationError, match="passes the zone cap"):
        _schedule(store, int(zone["id"]), level=96)
    ok = _schedule(store, int(zone["id"]), level=95)
    assert ok["headroom_db"] == 0


def test_overlapping_routine_messages_refused(store: Store) -> None:
    zone = _zone(store)
    zid = int(zone["id"])
    _schedule(store, zid)
    with pytest.raises(ConflictError, match="already speaks"):
        _schedule(store, zid, starts="2027-02-01T19:00:30Z", ends="2027-02-01T19:01:30Z")
    other = _zone(store, "Concourse", 85)
    same_time = _schedule(store, int(other["id"]), level=80)
    assert same_time["status"] == "scheduled"


def test_emergency_mutes_live_queue(store: Store) -> None:
    zone = _zone(store)
    zid = int(zone["id"])
    routine = _schedule(store, zid)
    later = _schedule(store, zid, starts="2027-02-01T20:00:00Z", ends="2027-02-01T20:01:00Z")
    emergency = _schedule(
        store,
        zid,
        kind="evacuation",
        starts="2027-02-01T19:00:30Z",
        ends="2027-02-01T19:02:00Z",
        level=95,
    )
    assert emergency["muted_announcements"] == 1
    assert store.get("pa_announcements", int(routine["id"]))["status"] == "muted"
    assert store.get("pa_announcements", int(later["id"]))["status"] == "scheduled"


def test_sponsor_seconds_capped_per_zone_hour(store: Store) -> None:
    zone = _zone(store)
    zid = int(zone["id"])
    _schedule(
        store, zid, kind="sponsor", starts="2027-02-01T19:00:00Z", ends="2027-02-01T19:01:30Z"
    )
    with pytest.raises(ConflictError, match="over the 120 cap"):
        _schedule(
            store,
            zid,
            kind="sponsor",
            starts="2027-02-01T19:30:00Z",
            ends="2027-02-01T19:31:00Z",
        )
    next_hour = _schedule(
        store, zid, kind="sponsor", starts="2027-02-01T20:00:00Z", ends="2027-02-01T20:01:00Z"
    )
    assert next_hour["status"] == "scheduled"


def test_message_length_cap(store: Store) -> None:
    zone = _zone(store)
    with pytest.raises(ValidationError, match="at most 180 seconds"):
        _schedule(
            store, int(zone["id"]), starts="2027-02-01T19:00:00Z", ends="2027-02-01T19:03:01Z"
        )


def test_failed_test_sidelines_zone_until_retest(store: Store) -> None:
    zone = _zone(store)
    zid = int(zone["id"])
    failed = pa.record_test(store, zid, "2027-02-01T09:00:00Z", 6_500, "manager-one")
    assert failed["passed"] == 0
    assert failed["zone_status"] == "out_of_service"
    with pytest.raises(ConflictError):
        _schedule(store, zid)
    passed = pa.record_test(store, zid, "2027-02-02T09:00:00Z", 7_400, "manager-one")
    assert passed["passed"] == 1
    assert passed["zone_status"] == "in_service"
    assert _schedule(store, zid)["status"] == "scheduled"


def test_fault_cannot_exceed_speaker_count(store: Store) -> None:
    zone = _zone(store)
    zid = int(zone["id"])
    fault = pa.report_fault(store, zid, "2027-02-01T09:00:00Z", "North bank silent", 6)
    assert fault["speakers_left"] == 18
    with pytest.raises(ValidationError, match="passes the zone's"):
        pa.report_fault(store, zid, "2027-02-02T09:00:00Z", "Everything silent", 25)


def test_zone_position_and_summary(store: Store) -> None:
    zone = _zone(store)
    zid = int(zone["id"])
    _schedule(
        store, zid, kind="sponsor", starts="2027-02-01T19:00:00Z", ends="2027-02-01T19:01:00Z"
    )
    _schedule(
        store, zid, kind="emergency", starts="2027-02-01T20:00:00Z", ends="2027-02-01T20:01:00Z"
    )
    pa.record_test(store, zid, "2027-02-01T09:00:00Z", 8_000, "manager-one")
    pa.report_fault(store, zid, "2027-02-01T10:00:00Z", "One horn crackles", 1)
    position = pa.zone_position(store, zid, JAN, MAR)
    assert position["announcements"] == 2
    assert position["emergencies"] == 1
    assert position["sponsor_seconds"] == 60
    assert position["tests_passed"] == 1
    assert position["open_faults"] == 1
    summary = pa.pa_summary(store, JAN, MAR)
    assert summary["zones"] == 1
    assert summary["announcements_by_kind"]["sponsor"] == 1
    assert summary["tests_failed"] == 0


def test_pa_permissions(ctx_factory: Ctx) -> None:
    require_permission(ctx_factory("viewer").actor, "pasystem quote")
    require_permission(ctx_factory("operator").actor, "pasystem schedule")
    for command in ("pasystem zones", "pasystem test", "pasystem summary"):
        with pytest.raises(PermissionDeniedError):
            require_permission(ctx_factory("operator").actor, command)
        require_permission(ctx_factory("manager").actor, command)


def test_emergency_log_names_zone_and_operator(store: Store) -> None:
    zone = _zone(store)
    zid = int(zone["id"])
    _schedule(store, zid)
    _schedule(
        store,
        zid,
        kind="evacuation",
        starts="2027-02-01T20:00:00Z",
        ends="2027-02-01T20:01:00Z",
        level=95,
    )
    log = pa.emergency_log(store, JAN, MAR)
    assert len(log) == 1
    assert log[0]["zone_label"] == "Bowl"
    assert log[0]["kind"] == "evacuation"
    assert log[0]["operator_name"] == "operator-one"
    assert log[0]["level_db"] == 95


def test_kind_position_groups_zones(store: Store) -> None:
    zone = _zone(store)
    zid = int(zone["id"])
    _schedule(store, zid)
    pa.record_test(store, zid, "2027-02-01T09:00:00Z", 6_000, "manager-one")
    position = pa.kind_position(store, "bowl", JAN, MAR)
    assert position["zones"] == 1
    assert position["zones_out_of_service"] == 1
    assert position["announcements"] == 1
    assert position["tests_failed"] == 1
    with pytest.raises(ValidationError, match="unknown zone kind"):
        pa.kind_position(store, "roof", JAN, MAR)
