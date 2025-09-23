"""Domain layer for public address: constants, pure rules, validators, specs.

Split from ``public_address_services`` so the declarative half (what the
tables are and which writes refuse) reads separately from the
transactional service functions; the services module re-exports
these names for existing callers.
"""

from __future__ import annotations

from datetime import timedelta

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
