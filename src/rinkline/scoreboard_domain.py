"""Domain layer for scoreboard.

Constants and rules: display and slot validators, fault rules, and specs.

Split from ``scoreboard`` so the declarative half reads separately
from the service and CLI half; ``scoreboard`` re-exports these
names so existing callers keep importing from one place.
"""

from __future__ import annotations

from rinkline.dates import minutes_between, overlaps, parse_ts, record_window, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, ref, stamp, status, text

DISPLAY_KINDS = ("centre_hung", "rink_side", "concourse", "box_office")
BRIGHTNESS_CAP_NITS = {
    "centre_hung": 6_000,
    "rink_side": 4_000,
    "concourse": 1_500,
    "box_office": 800,
}
CONTENT_KINDS = ("score", "sponsor", "fixture_list", "safety", "replay", "announcement")
MAX_SLOT_MINUTES = {
    "score": 240,
    "sponsor": 5,
    "fixture_list": 120,
    "safety": 60,
    "replay": 10,
    "announcement": 15,
}


def _validate_display(_store: Store, values: Record) -> None:
    cap = BRIGHTNESS_CAP_NITS[str(values["kind"])]
    if int(values["brightness_nits"]) > cap:
        raise ValidationError(
            f"a {values['kind']} display caps at {cap} nits: {values['brightness_nits']}"
        )
    powered_from = int(values["powered_from_hour"])
    powered_to = int(values["powered_to_hour"])
    if not 0 <= powered_from < powered_to <= 24:
        raise ValidationError("powered window must be hours 0-24, from before to")


def _validate_slot(store: Store, values: Record) -> None:
    display = store.get("displays", int(values["display_id"]))
    if values["status"] == "scheduled" and display["status"] != "online":
        raise ConflictError(f"display {display['code']} is {display['status']}")
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "content slot")
    span = minutes_between(starts, ends)
    limit = MAX_SLOT_MINUTES[str(values["kind"])]
    if span > limit:
        raise ValidationError(f"a {values['kind']} slot runs at most {limit} minutes")
    if starts.hour < int(display["powered_from_hour"]) or (
        ends.hour > int(display["powered_to_hour"])
        or (ends.hour == int(display["powered_to_hour"]) and ends.minute > 0)
    ):
        raise ValidationError("slot sits outside the display's powered window")
    override = values.get("brightness_override_nits")
    if override is not None and int(override) > BRIGHTNESS_CAP_NITS[str(display["kind"])]:
        raise ValidationError("brightness override passes the display cap")
    for other in store.list("content_slots", where={"display_id": display["id"]}):
        if other["status"] != "scheduled" or values.get("id") == other["id"]:
            continue
        other_start, other_end = record_window(other)
        if overlaps(starts, ends, other_start, other_end):
            if str(values["kind"]) == "safety" and str(other["kind"]) != "safety":
                continue  # safety pre-empts ordinary content
            raise ConflictError(f"overlaps slot #{other['id']} ({other['kind']})")


DISPLAY_SPEC = Spec(
    table="displays",
    fields=(
        text("code", max_length=24),
        text("kind", choices=DISPLAY_KINDS),
        count("width_mm", minimum=100, maximum=30_000),
        count("height_mm", minimum=100, maximum=15_000),
        count("brightness_nits", minimum=1, maximum=20_000),
        count("powered_from_hour", maximum=23, default=6),
        count("powered_to_hour", minimum=1, maximum=24, default=23),
        status("online", ("online", "dark", "retired")),
    ),
    unique=("code",),
    transitions={"online": ("dark", "retired"), "dark": ("online", "retired")},
    validate=_validate_display,
)

SLOT_SPEC = Spec(
    table="content_slots",
    fields=(
        ref("display_id"),
        text("kind", choices=CONTENT_KINDS),
        text("title", max_length=80),
        stamp("starts_at"),
        stamp("ends_at"),
        count("brightness_override_nits", minimum=1, maximum=20_000, required=False),
        status("scheduled", ("scheduled", "aired", "cancelled")),
    ),
    transitions={"scheduled": ("aired", "cancelled")},
    validate=_validate_slot,
)

FAULT_SPEC = Spec(
    table="display_faults",
    fields=(
        ref("display_id"),
        stamp("reported_at"),
        text("symptom", max_length=120),
        stamp("restored_at", required=False),
        status("open", ("open", "restored")),
    ),
    transitions={"open": ("restored",)},
)

SPECS = {spec.table: spec for spec in (DISPLAY_SPEC, SLOT_SPEC, FAULT_SPEC)}
