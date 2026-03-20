"""Domain layer for birdwatching_club.

Constants and rules: habitats and hide capacities, dawn
walks timed against a stated sunrise, optics maths in exact
tenths, rarity points for sightings, walk fees by member
share, validators, and specs. The transactional half lives
in ``birdwatching_club_services``.
"""

from __future__ import annotations

from math import isqrt

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, require_computed, specs_of
from rinkline.units import notice_refund_cents

HABITATS = ("wetland", "woodland", "moorland", "coast", "farmland")
WALK_KINDS = ("dawn", "day", "dusk", "night")
MEMBER_KINDS = ("member", "guest", "junior")
RARITIES = ("common", "uncommon", "scarce", "rare")
RARITY_POINTS = {"common": 1, "uncommon": 3, "scarce": 8, "rare": 20}
# Walk fee by kind before the member share, exact cents.
WALK_FEE_CENTS = {"dawn": 1_200, "day": 800, "dusk": 1_000, "night": 1_500}
MEMBER_BP = {"member": 10_000, "guest": 15_000, "junior": 5_000}
REFUND_TIERS = ((24 * 7, 9_000), (24 * 2, 5_000), (12, 2_500))
# One leader watches at most this many walkers on a path.
WALKERS_PER_LEADER = 12
# A dawn walk starts no earlier than an hour before the stated
# sunrise and no later than half an hour after it.
DAWN_EARLIEST_MINUTES = -60
DAWN_LATEST_MINUTES = 30


def walk_fee_cents(walk_kind: str, member_kind: str) -> int:
    """Exact walk fee: kind base at the member kind's share."""
    if walk_kind not in WALK_FEE_CENTS:
        raise ValidationError(f"walk_kind must be one of {', '.join(WALK_KINDS)}")
    if member_kind not in MEMBER_BP:
        raise ValidationError(f"member_kind must be one of {', '.join(MEMBER_KINDS)}")
    return WALK_FEE_CENTS[walk_kind] * MEMBER_BP[member_kind] // 10_000


def dawn_offset_minutes(starts_at: str, sunrise_at: str) -> int:
    """Signed minutes a walk starts from the stated sunrise."""
    starts = parse_ts(starts_at, "starts_at")
    sunrise = parse_ts(sunrise_at, "sunrise_at")
    return int((starts - sunrise).total_seconds()) // 60


def dawn_window_ok(starts_at: str, sunrise_at: str) -> bool:
    """Whether a dawn start sits inside the chorus window."""
    offset = dawn_offset_minutes(starts_at, sunrise_at)
    return DAWN_EARLIEST_MINUTES <= offset <= DAWN_LATEST_MINUTES


def exit_pupil_tenths(magnification: int, objective_mm: int) -> int:
    """Exit pupil in tenths of a millimetre, exact division."""
    if magnification < 1 or objective_mm < 1:
        raise ValidationError("magnification and objective must be positive")
    return objective_mm * 10 // magnification


def twilight_factor(magnification: int, objective_mm: int) -> int:
    """Twilight factor: square root of magnification by objective."""
    if magnification < 1 or objective_mm < 1:
        raise ValidationError("magnification and objective must be positive")
    return isqrt(magnification * objective_mm)


def optics_verdict(magnification: int, objective_mm: int) -> str:
    """``bright``, ``balanced``, or ``dim`` from the exit pupil."""
    pupil = exit_pupil_tenths(magnification, objective_mm)
    if pupil >= 50:
        return "bright"
    return "balanced" if pupil >= 35 else "dim"


def sighting_points(rarity: str, birds_count: int) -> int:
    """Rarity points plus a capped bonus for a larger flock."""
    if rarity not in RARITY_POINTS:
        raise ValidationError(f"rarity must be one of {', '.join(RARITIES)}")
    if birds_count < 1:
        raise ValidationError("birds_count must be positive")
    return RARITY_POINTS[rarity] + min(birds_count - 1, 18) // 2


def leaders_needed(places: int) -> int:
    """Leaders a walk of stated places must field, rounded up."""
    if places < 1:
        raise ValidationError("places must be positive")
    return -(-places // WALKERS_PER_LEADER)


def cancellation_refund_cents(fee: int, starts_at: str, cancelled_at: str) -> int:
    """Notice-ladder refund for a cancelled booking, exact cents."""
    return notice_refund_cents(fee, starts_at, cancelled_at, REFUND_TIERS)


def _check_walk(store: Store, values: Record) -> None:
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    minutes = int((ends - starts).total_seconds()) // 60
    if minutes < 30 or minutes > 600:
        raise ValidationError("a walk runs thirty minutes to ten hours")
    if int(values["leaders"]) < leaders_needed(int(values["places"])):
        raise ValidationError(
            f"{values['places']} places need {leaders_needed(int(values['places']))} leaders"
        )
    if values["walk_kind"] == "dawn" and not dawn_window_ok(
        str(values["starts_at"]), str(values["sunrise_at"])
    ):
        raise ValidationError("a dawn walk starts inside the chorus window")
    if creating(values):
        site = store.get("birding_sites", int(values["site_id"]))
        if site["status"] != "open":
            raise ConflictError(f"site {site['code']} is {site['status']}")
        if int(values["places"]) > int(site["hide_capacity"]) and values["walk_kind"] != "day":
            raise ValidationError("places exceed the hide capacity for a seated walk")


def _check_walk_booking(store: Store, values: Record) -> None:
    walk = store.get("birding_walks", int(values["walk_id"]))
    fee = walk_fee_cents(str(walk["walk_kind"]), str(values["member_kind"]))
    require_computed(values, "fee_cents", fee)
    if not creating(values):
        return
    if walk["status"] != "planned":
        raise ConflictError(f"walk #{walk['id']} is {walk['status']}")
    booked = store.count(
        "birding_bookings", {"walk_id": int(values["walk_id"]), "status": "booked"}
    )
    if booked >= int(walk["places"]):
        raise ConflictError("that walk is fully booked")
    same = store.count(
        "birding_bookings",
        {
            "walk_id": int(values["walk_id"]),
            "member_name": values["member_name"],
            "status": "booked",
        },
    )
    if same:
        raise ConflictError(f"{values['member_name']} already booked that walk")


def _check_sighting(store: Store, values: Record) -> None:
    points = sighting_points(str(values["rarity"]), int(values["birds_count"]))
    require_computed(values, "points", points)
    if not creating(values):
        return
    walk = store.get("birding_walks", int(values["walk_id"]))
    if walk["status"] == "cancelled":
        raise ConflictError("a cancelled walk records no sightings")
    seen_at = parse_ts(str(values["seen_at"]), "seen_at")
    if seen_at < parse_ts(str(walk["starts_at"])) or seen_at > parse_ts(str(walk["ends_at"])):
        raise ValidationError("a sighting sits inside its walk window")
    duplicate = store.count(
        "birding_sightings",
        {
            "walk_id": int(values["walk_id"]),
            "observer_name": values["observer_name"],
            "species": values["species"],
            "status": ("reported", "verified"),
        },
    )
    if duplicate:
        raise ConflictError(f"{values['observer_name']} already logged {values['species']}")


SITE_SPEC = spec(
    "birding_sites",
    code=text(max_length=20),
    name=text(max_length=80),
    habitat=text(choices=HABITATS),
    hide_capacity=count(minimum=1, maximum=200),
    grid_ref=text(max_length=12),
    status=status("open", ("open", "resting", "closed")),
    unique=("code",),
    transitions={"open": ("resting", "closed"), "resting": ("open", "closed")},
)
WALK_SPEC = spec(
    "birding_walks",
    site_id=ref(),
    leader_name=text(max_length=80),
    walk_kind=text(choices=WALK_KINDS),
    starts_at=stamp(),
    ends_at=stamp(),
    sunrise_at=stamp(),
    places=count(minimum=1, maximum=120),
    leaders=count(minimum=1, maximum=20),
    status=status("planned", ("planned", "completed", "cancelled")),
    transitions={"planned": ("completed", "cancelled")},
    validate=_check_walk,
)
BOOKING_SPEC = spec(
    "birding_bookings",
    walk_id=ref(),
    member_name=text(max_length=80),
    member_kind=text(choices=MEMBER_KINDS),
    booked_at=stamp(),
    fee_cents=money(),
    refund_cents=money(default=0),
    status=status("booked", ("booked", "checked_in", "cancelled", "no_show")),
    transitions={"booked": ("checked_in", "cancelled", "no_show")},
    validate=_check_walk_booking,
)
SIGHTING_SPEC = spec(
    "birding_sightings",
    walk_id=ref(),
    observer_name=text(max_length=80),
    species=text(max_length=80),
    rarity=text(choices=RARITIES),
    birds_count=count(minimum=1, maximum=100_000),
    points=count(minimum=0, maximum=1_000),
    seen_at=stamp(),
    status=status("reported", ("reported", "verified", "rejected")),
    transitions={"reported": ("verified", "rejected")},
    validate=_check_sighting,
)


def migration_season(month: int) -> str:
    """Season label a stated month falls in for passage birds."""
    if month < 1 or month > 12:
        raise ValidationError("month runs one to twelve")
    if month in (3, 4, 5):
        return "spring passage"
    if month in (8, 9, 10):
        return "autumn passage"
    return "breeding" if month in (6, 7) else "wintering"


def field_of_view_m(magnification: int, apparent_degrees: int, distance_m: int) -> int:
    """Width of view in metres at a stated distance, exact."""
    if magnification < 1 or apparent_degrees < 1 or distance_m < 1:
        raise ValidationError("optics and distance must be positive")
    return apparent_degrees * distance_m // (magnification * 57)


def quote_birdwatching(
    walk_kind: str, member_kind: str, magnification: int, objective_mm: int
) -> Record:
    """Exact walk fee and optics verdict for stated binoculars."""
    return {
        "walk_kind": walk_kind,
        "fee_cents": walk_fee_cents(walk_kind, member_kind),
        "exit_pupil_tenths": exit_pupil_tenths(magnification, objective_mm),
        "twilight_factor": twilight_factor(magnification, objective_mm),
        "optics": optics_verdict(magnification, objective_mm),
    }


SPECS = specs_of(SITE_SPEC, WALK_SPEC, BOOKING_SPEC, SIGHTING_SPEC)
