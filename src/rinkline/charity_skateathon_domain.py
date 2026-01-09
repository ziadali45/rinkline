"""Charity skateathon domain: pledge caps, gift aid, and specs.

The per-lap pledge ceiling, gift-aid uplift, event/skater/pledge
validators, and table specs, split from the transactional services
so the money rules read apart from laps being finished and settled.
"""

from __future__ import annotations

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, flag, ref, spec, stamp, status, text
from rinkline.store_spec import recorded_spec, specs_of

MIN_EVENT_MINUTES = 60
MAX_EVENT_MINUTES = 720
MIN_LAP_METRES = 50
MAX_LAP_METRES = 400
MAX_PLEDGED_LAPS = 500
OVER_PLEDGE_BASIS_POINTS = 5_000
DEFAULT_GIFT_AID_BASIS_POINTS = 2_500
MAX_GIFT_AID_BASIS_POINTS = 5_000
EVENT_STATUSES = ("planned", "open", "completed", "cancelled")
SKATER_STATUSES = ("registered", "skating", "finished", "withdrawn")
PLEDGE_STATUSES = ("pledged", "settled", "waived")


def pledge_due_cents(per_lap_cents: int, verified_laps: int, cap_cents: int) -> int:
    """What a sponsor owes: per-lap times laps, stopped at the cap."""
    if per_lap_cents <= 0:
        raise ValidationError("per_lap_cents must be positive")
    if cap_cents < per_lap_cents:
        raise ValidationError("cap_cents cannot sit below one lap of sponsorship")
    if verified_laps < 0:
        raise ValidationError("verified_laps cannot be negative")
    return min(cap_cents, per_lap_cents * verified_laps)


def gift_aid_cents(due_cents: int, basis_points: int, declared: bool) -> int:
    """The tax uplift on an owed amount, floored, only if declared."""
    if due_cents < 0:
        raise ValidationError("due_cents cannot be negative")
    if not 0 <= basis_points <= MAX_GIFT_AID_BASIS_POINTS:
        raise ValidationError(f"gift aid basis points must be 0-{MAX_GIFT_AID_BASIS_POINTS}")
    if not declared:
        return 0
    return due_cents * basis_points // 10_000


def verified_ceiling(pledged_laps: int) -> int:
    """Most laps that count: the pledge plus half again, rounded up."""
    if pledged_laps <= 0:
        raise ValidationError("pledged_laps must be positive")
    return pledged_laps + -(-pledged_laps * OVER_PLEDGE_BASIS_POINTS // 10_000)


def distance_metres(verified_laps: int, lap_metres: int) -> int:
    """Exact metres skated, for the announcement nobody argues with."""
    if verified_laps < 0 or lap_metres <= 0:
        raise ValidationError("laps cannot be negative and lap_metres must be positive")
    return verified_laps * lap_metres


def _check_event(_store: Store, values: Record) -> None:
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    minutes = (ends - starts).total_seconds() / 60
    if minutes < MIN_EVENT_MINUTES:
        raise ValidationError(f"a skateathon runs at least {MIN_EVENT_MINUTES} minutes")
    if minutes > MAX_EVENT_MINUTES:
        raise ValidationError(f"a skateathon runs at most {MAX_EVENT_MINUTES} minutes")


def _check_skater(store: Store, values: Record) -> None:
    event = store.get("skateathons", int(values["event_id"]))
    if event["status"] in ("completed", "cancelled"):
        raise ConflictError(f"skateathon {event['name']!r} is {event['status']}")
    for other in store.list("skateathon_skaters", where={"event_id": event["id"]}):
        same = str(other["skater_email"]).lower() == str(values["skater_email"]).lower()
        if same and other["id"] != values.get("id") and other["status"] != "withdrawn":
            raise ConflictError(f"{values['skater_email']} is already skating this event")


def _check_pledge(store: Store, values: Record) -> None:
    skater = store.get("skateathon_skaters", int(values["skater_id"]))
    if skater["status"] == "withdrawn":
        raise ConflictError(f"{skater['skater_name']!r} has withdrawn; pledges are closed")
    if str(skater["skater_email"]).lower() == str(values["sponsor_email"]).lower():
        raise ValidationError("a skater cannot sponsor their own laps")
    pledge_due_cents(int(values["per_lap_cents"]), 1, int(values["cap_cents"]))


EVENT_SPEC = spec(
    "skateathons",
    name=text(max_length=100),
    charity_name=text(max_length=100),
    sheet_label=text(max_length=60),
    starts_at=stamp(),
    ends_at=stamp(),
    lap_metres=count(minimum=MIN_LAP_METRES, maximum=MAX_LAP_METRES),
    target_cents=count(minimum=1, maximum=100_000_000),
    gift_aid_basis_points=count(
        maximum=MAX_GIFT_AID_BASIS_POINTS, default=DEFAULT_GIFT_AID_BASIS_POINTS
    ),
    status=status("planned", EVENT_STATUSES),
    transitions={"planned": ("open", "cancelled"), "open": ("completed", "cancelled")},
    validate=_check_event,
)
SKATER_SPEC = spec(
    "skateathon_skaters",
    event_id=ref(),
    skater_name=text(max_length=80),
    skater_email=email(),
    pledged_laps=count(minimum=1, maximum=MAX_PLEDGED_LAPS),
    verified_laps=count(maximum=MAX_PLEDGED_LAPS * 2, default=0),
    finished_at=stamp(required=False),
    status=status("registered", SKATER_STATUSES),
    transitions={
        "registered": ("skating", "withdrawn"),
        "skating": ("finished", "withdrawn"),
    },
    validate=_check_skater,
)
PLEDGE_SPEC = spec(
    "skateathon_pledges",
    skater_id=ref(),
    sponsor_name=text(max_length=80),
    sponsor_email=email(),
    per_lap_cents=count(minimum=1, maximum=1_000_000),
    cap_cents=count(minimum=1, maximum=10_000_000),
    gift_aid_declared=flag(),
    pledged_at=stamp(),
    status=status("pledged", PLEDGE_STATUSES),
    transitions={"pledged": ("settled", "waived")},
    validate=_check_pledge,
)
COLLECTION_SPEC = recorded_spec(
    "skateathon_collections",
    pledge_id=ref(),
    amount_cents=count(minimum=1, maximum=10_000_000),
    collected_at=stamp(),
    method=text(choices=("card", "transfer", "cash")),
    operator_name=text(max_length=80),
)
SPECS = specs_of(EVENT_SPEC, SKATER_SPEC, PLEDGE_SPEC, COLLECTION_SPEC)
