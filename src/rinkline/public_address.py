"""Public address: zones, announcements, and emergency override.

Rules unique to this slice:
- The building speaks by zones, each with a maximum level in
  decibels. An announcement louder than its zone allows is
  refused, because a concourse at concert level stops being
  information and starts being the incident.
- Emergency announcements override everything: recording one
  mutes every live scheduled announcement in the same zone in
  the same transaction, and the muted rows say why, so nobody
  later asks why the raffle draw vanished from the speakers.
- A scheduled announcement cannot overlap another live one in
  its zone; two voices at once is noise with a timetable. The
  same message in two zones at once is fine and common.
- Voice-alarm tests are measured, not asserted: a test records
  the intelligibility score in basis points at the furthest
  seat, and a zone scoring under the floor is taken out of
  service for announcements until a passing retest, because a
  zone nobody can understand is decoration.
- Sponsor messages are capped per hour per zone in exact
  seconds, so the building does not become a radio station
  that occasionally hosts hockey.
- Operator names on emergency messages are sensitive: zones,
  announcements, tests, and the summary need a manager.
  Scheduling and playing routine messages is operator work;
  the catalogue and the level quote are viewer-safe.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, specs_of

ZONE_KINDS = ("bowl", "concourse", "dressing_rooms", "cafe", "car_park", "plant")
MESSAGE_KINDS = ("routine", "sponsor", "emergency", "evacuation")
ANNOUNCEMENT_STATUSES = ("scheduled", "played", "muted", "cancelled")
ZONE_STATUSES = ("in_service", "out_of_service", "retired")
INTELLIGIBILITY_FLOOR_BASIS_POINTS = 7_000
SPONSOR_SECONDS_PER_HOUR = 120
MAX_MESSAGE_SECONDS = 180


def level_headroom_db(zone_max_db: int, message_db: int) -> int:
    """Decibels of headroom a message leaves under the zone cap."""
    if zone_max_db < 1 or message_db < 1:
        raise ValidationError("levels must be positive decibels")
    return zone_max_db - message_db


def intelligibility_passes(score_basis_points: int) -> bool:
    """A zone passes at or over the intelligibility floor."""
    if not 0 <= score_basis_points <= 10_000:
        raise ValidationError("score_basis_points must be 0-10000")
    return score_basis_points >= INTELLIGIBILITY_FLOOR_BASIS_POINTS


def sponsor_seconds_left(used_seconds: int) -> int:
    """Sponsor seconds left in a zone hour, floored at zero."""
    if used_seconds < 0:
        raise ValidationError("used_seconds must not be negative")
    return max(0, SPONSOR_SECONDS_PER_HOUR - used_seconds)


def _live_in_zone(store: Store, zone_id: int) -> list[Record]:
    return [
        row
        for row in store.list("pa_announcements", where={"zone_id": zone_id})
        if row["status"] == "scheduled"
    ]


def _check_zone(_store: Store, values: Record) -> None:
    if int(values["max_level_db"]) > 110:
        raise ValidationError("a zone cap over 110 dB is a hearing injury with a label")


def _check_announcement(store: Store, values: Record) -> None:
    if not creating(values):
        return
    zone = store.get_in("pa_zones", int(values["zone_id"]), ("in_service",), "PA zone")
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "announcement")
    seconds = int((ends - starts).total_seconds())
    if seconds > MAX_MESSAGE_SECONDS:
        raise ValidationError(
            f"an announcement runs at most {MAX_MESSAGE_SECONDS} seconds, not {seconds}"
        )
    if int(values["level_db"]) > int(zone["max_level_db"]):
        raise ValidationError(
            f"level_db {values['level_db']} passes the zone cap {zone['max_level_db']}"
        )
    if values["kind"] in ("emergency", "evacuation"):
        return
    for other in _live_in_zone(store, int(values["zone_id"])):
        clash = parse_ts(str(other["starts_at"])) < ends and starts < parse_ts(
            str(other["ends_at"])
        )
        if clash:
            raise ConflictError(f"announcement #{other['id']} already speaks in this zone then")
    if values["kind"] == "sponsor":
        hour_start = starts.replace(minute=0, second=0, microsecond=0)
        used = 0
        for other in store.list("pa_announcements", where={"zone_id": values["zone_id"]}):
            if other["kind"] != "sponsor" or other["status"] in ("cancelled", "muted"):
                continue
            other_start = parse_ts(str(other["starts_at"]))
            if hour_start <= other_start < hour_start + timedelta(hours=1):
                used += int((parse_ts(str(other["ends_at"])) - other_start).total_seconds())
        if used + seconds > SPONSOR_SECONDS_PER_HOUR:
            raise ConflictError(
                f"sponsor messages would reach {used + seconds} seconds in that "
                f"zone hour, over the {SPONSOR_SECONDS_PER_HOUR} cap"
            )


def _check_test(store: Store, values: Record) -> None:
    if not creating(values):
        return
    zone = store.get("pa_zones", int(values["zone_id"]))
    if zone["status"] == "retired":
        raise ConflictError(f"zone {zone['label']!r} is retired; it takes no tests")
    expected = 1 if intelligibility_passes(int(values["score_basis_points"])) else 0
    if int(values["passed"]) != expected:
        raise ValidationError(f"passed must be the derived {expected}")


ZONE_SPEC = spec(
    "pa_zones",
    label=text(max_length=60),
    kind=text(choices=ZONE_KINDS),
    max_level_db=count(minimum=40, maximum=120),
    speaker_count=count(minimum=1, maximum=500),
    installed_at=stamp(),
    status=status("in_service", ZONE_STATUSES),
    transitions={
        "in_service": ("out_of_service", "retired"),
        "out_of_service": ("in_service", "retired"),
    },
    unique=("label",),
    validate=_check_zone,
)

ANNOUNCEMENT_SPEC = spec(
    "pa_announcements",
    zone_id=ref(),
    kind=text(choices=MESSAGE_KINDS),
    message_label=text(max_length=100),
    starts_at=stamp(),
    ends_at=stamp(),
    level_db=count(minimum=30, maximum=120),
    operator_name=text(max_length=80),
    status=status("scheduled", ANNOUNCEMENT_STATUSES),
    transitions={"scheduled": ("played", "muted", "cancelled")},
    validate=_check_announcement,
)

TEST_SPEC = recorded_spec(
    "pa_tests",
    zone_id=ref(),
    tested_at=stamp(),
    score_basis_points=count(maximum=10_000),
    passed=count(maximum=1, default=0),
    tester_name=text(max_length=80),
    validate=_check_test,
)

FAULT_SPEC = spec(
    "pa_faults",
    zone_id=ref(),
    reported_at=stamp(),
    description=text(max_length=300),
    speakers_affected=count(minimum=1, maximum=500),
    status=status("open", ("open", "repaired", "written_off")),
    transitions={"open": ("repaired", "written_off")},
)

SPECS = specs_of(ZONE_SPEC, ANNOUNCEMENT_SPEC, TEST_SPEC, FAULT_SPEC)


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


catalogue = commands.catalogue_of(
    zone_kinds=ZONE_KINDS,
    message_kinds=MESSAGE_KINDS,
    intelligibility_floor_basis_points=INTELLIGIBILITY_FLOOR_BASIS_POINTS,
    sponsor_seconds_per_hour=SPONSOR_SECONDS_PER_HOUR,
)
quote = commands.calculator(quote_level, "zone_max_db:int", "message_db:int")
list_zones = commands.lister("pa_zones", order="label", filters=("kind", "status"))
add_zone = commands.creator(
    "pa_zones", ("label", "kind", "max_level_db", "speaker_count", "installed_at")
)
retire_zone = commands.transitioner("pa_zones", "retired")
schedule = commands.delegate(
    schedule_announcement,
    "zone_id:int",
    "kind",
    "message_label",
    "starts_at:datestr",
    "ends_at:datestr",
    "level_db:int",
    "@actor",
)
list_announcements = commands.lister(
    "pa_announcements", order="starts_at", filters=("kind", "status"), int_filters=("zone_id",)
)
play = commands.transitioner("pa_announcements", "played")
cancel = commands.transitioner("pa_announcements", "cancelled")
test = commands.delegate(
    record_test, "zone_id:int", "tested_at:datestr", "score_basis_points:int", "@actor"
)
fault = commands.delegate(
    report_fault, "zone_id:int", "reported_at:datestr", "description", "speakers_affected:int"
)
list_faults = commands.lister(
    "pa_faults", order="reported_at", filters=("status",), int_filters=("zone_id",)
)
repair = commands.transitioner("pa_faults", "repaired")
emergencies = commands.delegate(emergency_log, "window")
position = commands.delegate(zone_position, "zone_id:int", "window")
kind_position_cmd = commands.delegate(kind_position, "kind", "window")
summary = commands.delegate(pa_summary, "window")

COMMANDS = commands.registry(
    "pasystem",
    ("catalogue", "Zone and message kinds, floors, caps.", catalogue),
    ("quote", "Level headroom by zone cap and message.", quote),
    ("zones", "PA zone register (manager).", list_zones),
    ("zone-add", "Register a PA zone (manager).", add_zone),
    ("zone-retire", "Retire a PA zone (manager).", retire_zone),
    ("schedule", "Schedule an announcement.", schedule),
    ("announcements", "Announcement register (manager).", list_announcements),
    ("play", "Mark an announcement played.", play),
    ("cancel", "Cancel an announcement.", cancel),
    ("test", "Record an intelligibility test (manager).", test),
    ("fault", "Report dead speakers.", fault),
    ("faults", "Fault register (manager).", list_faults),
    ("repair", "Mark a fault repaired.", repair),
    ("emergencies", "Emergency messages in a window (manager).", emergencies),
    ("position", "One zone's messages and tests (manager).", position),
    ("kind-position", "Zones of one kind in a window (manager).", kind_position_cmd),
    ("summary", "PA summary over a window (manager).", summary),
)
