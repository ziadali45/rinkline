"""Service layer for public address: transactional domain logic.

Constants, pure rules, validators, and specs live in
``public_address_domain``; this module keeps the functions that read
and write through the store and re-exports the domain names
existing callers import from here.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ValidationError
from rinkline.public_address_domain import ANNOUNCEMENT_SPEC as ANNOUNCEMENT_SPEC
from rinkline.public_address_domain import ANNOUNCEMENT_STATUSES as ANNOUNCEMENT_STATUSES
from rinkline.public_address_domain import FAULT_SPEC as FAULT_SPEC
from rinkline.public_address_domain import (
    INTELLIGIBILITY_FLOOR_BASIS_POINTS as INTELLIGIBILITY_FLOOR_BASIS_POINTS,
)
from rinkline.public_address_domain import MAX_MESSAGE_SECONDS as MAX_MESSAGE_SECONDS
from rinkline.public_address_domain import MESSAGE_KINDS as MESSAGE_KINDS
from rinkline.public_address_domain import SPECS as SPECS
from rinkline.public_address_domain import SPONSOR_SECONDS_PER_HOUR as SPONSOR_SECONDS_PER_HOUR
from rinkline.public_address_domain import TEST_SPEC as TEST_SPEC
from rinkline.public_address_domain import ZONE_KINDS as ZONE_KINDS
from rinkline.public_address_domain import ZONE_SPEC as ZONE_SPEC
from rinkline.public_address_domain import ZONE_STATUSES as ZONE_STATUSES
from rinkline.public_address_domain import _live_in_zone
from rinkline.public_address_domain import intelligibility_passes as intelligibility_passes
from rinkline.public_address_domain import level_headroom_db as level_headroom_db
from rinkline.public_address_domain import sponsor_seconds_left as sponsor_seconds_left
from rinkline.store import Record, Store


def schedule_announcement(
    store: Store,
    zone_id: int,
    kind: str,
    message_label: str,
    starts_at: str,
    ends_at: str,
    level_db: int,
    operator_name: str,
) -> Record:
    """Schedule a message; emergencies mute the zone's live queue."""
    muted = 0
    with store.transaction():
        row = store.add(
            "pa_announcements",
            zone_id=zone_id,
            kind=kind,
            message_label=message_label,
            starts_at=starts_at,
            ends_at=ends_at,
            level_db=level_db,
            operator_name=operator_name,
        )
        if kind in ("emergency", "evacuation"):
            starts = parse_ts(starts_at, "starts_at")
            ends = parse_ts(ends_at, "ends_at")
            for other in _live_in_zone(store, zone_id):
                if int(other["id"]) == int(row["id"]):
                    continue
                overlap = parse_ts(str(other["starts_at"])) < ends and starts < parse_ts(
                    str(other["ends_at"])
                )
                if overlap and other["kind"] not in ("emergency", "evacuation"):
                    store.transition("pa_announcements", int(other["id"]), "muted")
                    muted += 1
    zone = store.get("pa_zones", zone_id)
    row["muted_announcements"] = muted
    row["headroom_db"] = level_headroom_db(int(zone["max_level_db"]), level_db)
    return row


def record_test(
    store: Store, zone_id: int, tested_at: str, score_basis_points: int, tester_name: str
) -> Record:
    """Record an intelligibility test; failure sidelines the zone."""
    zone = store.get("pa_zones", zone_id)
    passed = intelligibility_passes(score_basis_points)
    with store.transaction():
        row = store.add(
            "pa_tests",
            zone_id=zone_id,
            tested_at=tested_at,
            score_basis_points=score_basis_points,
            passed=1 if passed else 0,
            tester_name=tester_name,
        )
        if not passed and zone["status"] == "in_service":
            store.transition("pa_zones", zone_id, "out_of_service")
        elif passed and zone["status"] == "out_of_service":
            store.transition("pa_zones", zone_id, "in_service")
    row["zone_status"] = store.get("pa_zones", zone_id)["status"]
    return row


def report_fault(
    store: Store,
    zone_id: int,
    reported_at: str,
    description: str,
    speakers_affected: int,
) -> Record:
    """Report dead speakers; a zone cannot lose more than it has."""
    zone = store.get("pa_zones", zone_id)
    if speakers_affected > int(zone["speaker_count"]):
        raise ValidationError(
            f"{speakers_affected} speakers affected passes the zone's "
            f"{zone['speaker_count']} speakers"
        )
    row = store.add(
        "pa_faults",
        zone_id=zone_id,
        reported_at=reported_at,
        description=description,
        speakers_affected=speakers_affected,
    )
    row["speakers_left"] = int(zone["speaker_count"]) - speakers_affected
    return row


def zone_position(store: Store, zone_id: int, start: datetime, end: datetime) -> Record:
    """Messages, sponsor seconds, and tests for one zone."""
    zone = store.get("pa_zones", zone_id)
    messages = store.between(
        "pa_announcements", "starts_at", start, end, where={"zone_id": zone_id}
    )
    sponsor_seconds = sum(
        int((parse_ts(str(row["ends_at"])) - parse_ts(str(row["starts_at"]))).total_seconds())
        for row in messages
        if row["kind"] == "sponsor" and row["status"] not in ("cancelled", "muted")
    )
    tests = store.between(
        "pa_tests", "tested_at", start, end, where={"zone_id": zone_id, "status": "recorded"}
    )
    faults = store.list("pa_faults", where={"zone_id": zone_id, "status": "open"})
    return {
        "zone_id": zone_id,
        "label": zone["label"],
        "kind": zone["kind"],
        "status": zone["status"],
        "announcements": len(messages),
        "emergencies": sum(1 for row in messages if row["kind"] in ("emergency", "evacuation")),
        "muted": commands.count_where(messages, "status", "muted"),
        "sponsor_seconds": sponsor_seconds,
        "tests": len(tests),
        "tests_passed": sum(int(row["passed"]) for row in tests),
        "open_faults": len(faults),
        "speakers_affected": commands.total_cents(faults, "speakers_affected"),
    }


def pa_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Zones, messages by kind, and test outcomes over a window."""
    messages = store.between("pa_announcements", "starts_at", start, end)
    tests = store.between("pa_tests", "tested_at", start, end, where={"status": "recorded"})
    zones = store.list("pa_zones")
    return {
        "zones": len(zones),
        "zones_by_status": commands.counts_by(zones, "status", ZONE_STATUSES),
        "announcements": len(messages),
        "announcements_by_kind": commands.counts_by(messages, "kind", MESSAGE_KINDS),
        "muted": commands.count_where(messages, "status", "muted"),
        "tests": len(tests),
        "tests_failed": len(tests) - sum(int(row["passed"]) for row in tests),
        "open_faults": store.count("pa_faults", {"status": "open"}),
    }


def quote_level(zone_max_db: int, message_db: int) -> Record:
    """Headroom answer for a message level in a zone (viewer)."""
    headroom = level_headroom_db(zone_max_db, message_db)
    return {
        "zone_max_db": zone_max_db,
        "message_db": message_db,
        "headroom_db": headroom,
        "within_cap": headroom >= 0,
    }


def emergency_log(store: Store, start: datetime, end: datetime) -> list[Record]:
    """Emergency and evacuation messages in a window, by zone.

    After an incident the first question is what the building
    actually said and where; this answers from the rows, with
    the operator named, rather than from memory.
    """
    rows: list[Record] = []
    messages = store.between("pa_announcements", "starts_at", start, end)
    for message in messages:
        if message["kind"] not in ("emergency", "evacuation"):
            continue
        zone = store.get("pa_zones", int(message["zone_id"]))
        rows.append(
            {
                "announcement_id": message["id"],
                "zone_label": zone["label"],
                "kind": message["kind"],
                "message_label": message["message_label"],
                "starts_at": message["starts_at"],
                "level_db": message["level_db"],
                "operator_name": message["operator_name"],
                "status": message["status"],
            }
        )
    return rows


def kind_position(store: Store, kind: str, start: datetime, end: datetime) -> Record:
    """Zones of one kind: messages, tests, and open faults.

    The bowl and the car park fail differently; grouping by
    zone kind shows whether intelligibility money belongs on
    horns outside or speakers over the ice.
    """
    if kind not in ZONE_KINDS:
        raise ValidationError(f"unknown zone kind {kind!r}")
    zones = store.list("pa_zones", where={"kind": kind})
    zone_ids = {int(row["id"]) for row in zones}
    messages = [
        row
        for row in store.between("pa_announcements", "starts_at", start, end)
        if int(row["zone_id"]) in zone_ids
    ]
    tests = [
        row
        for row in store.between("pa_tests", "tested_at", start, end, where={"status": "recorded"})
        if int(row["zone_id"]) in zone_ids
    ]
    faults = [
        row
        for row in store.list("pa_faults", where={"status": "open"})
        if int(row["zone_id"]) in zone_ids
    ]
    return {
        "kind": kind,
        "zones": len(zones),
        "zones_out_of_service": commands.count_where(zones, "status", "out_of_service"),
        "announcements": len(messages),
        "emergencies": sum(1 for row in messages if row["kind"] in ("emergency", "evacuation")),
        "tests": len(tests),
        "tests_failed": len(tests) - sum(int(row["passed"]) for row in tests),
        "open_faults": len(faults),
    }
