"""Domain layer for geocaching_club.

Constants and rules: hide kinds, difficulty and terrain in
tenths, integer microdegree coordinates, find points, the
maintenance clock, validators, and specs. Transactional work
sits in ``geocaching_club_services``.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, flag, ref, spec, stamp, status, text
from rinkline.store_spec import creating, specs_of

CACHE_KINDS = ("traditional", "multi", "mystery", "earth")
CONTAINER_SIZES = ("micro", "small", "regular", "large")
LOG_KINDS = ("found", "dnf", "note")
MAINTENANCE_ACTIONS = ("replaced_log", "replaced_container", "dried_out", "moved", "checked")
BUG_STATES = ("in_cache", "travelling", "lost", "retired")
# Difficulty and terrain run 1.0 to 5.0 in half steps, as tenths.
MIN_TENTHS = 10
MAX_TENTHS = 50
# Two hides closer than this many microdegrees crowd one another;
# 1_450 microdegrees of latitude is roughly the 161 m rule.
MIN_SEPARATION_MICRODEG = 1_450
# A hide wants a maintenance visit after this many DNFs in a row
# or this many days without one, whichever arrives first.
DNF_LIMIT = 3
MAINTENANCE_DAYS = 180
FIRST_TO_FIND_BONUS = 25
MAX_LATITUDE_MICRODEG = 90_000_000
MAX_LONGITUDE_MICRODEG = 180_000_000


def _tenths(value: int, label: str) -> int:
    if value < MIN_TENTHS or value > MAX_TENTHS or value % 5:
        raise ValidationError(f"{label} must be 10-50 tenths in half steps")
    return value


def find_points(difficulty_tenths: int, terrain_tenths: int, first_to_find: bool) -> int:
    """Points one find earns, exact from the two ratings."""
    difficulty = _tenths(difficulty_tenths, "difficulty_tenths")
    terrain = _tenths(terrain_tenths, "terrain_tenths")
    points = difficulty * terrain // 10
    return points + FIRST_TO_FIND_BONUS if first_to_find else points


def format_microdegrees(microdegrees: int, axis: str) -> str:
    """Render integer microdegrees as signed decimal degrees text.

    The division is exact integer work: the fractional part is
    the remainder padded to six places, so a stored coordinate
    round-trips through its printed form with no float drift.
    """
    limit = MAX_LATITUDE_MICRODEG if axis == "latitude" else MAX_LONGITUDE_MICRODEG
    if axis not in ("latitude", "longitude"):
        raise ValidationError("axis must be latitude or longitude")
    if abs(microdegrees) > limit:
        raise ValidationError(f"{axis} sits outside its microdegree range")
    sign = "-" if microdegrees < 0 else ""
    whole, fraction = divmod(abs(microdegrees), 1_000_000)
    return f"{sign}{whole}.{fraction:06d}"


def separation_squared(lat_a: int, lon_a: int, lat_b: int, lon_b: int) -> int:
    """Squared microdegree distance between two hides, exact."""
    return (lat_a - lat_b) ** 2 + (lon_a - lon_b) ** 2


def too_close(lat_a: int, lon_a: int, lat_b: int, lon_b: int) -> bool:
    """Whether two hides break the separation rule."""
    return separation_squared(lat_a, lon_a, lat_b, lon_b) < MIN_SEPARATION_MICRODEG**2


def maintenance_due_at(last_maintained_at: str) -> str:
    """When the maintenance clock runs out, exact days on."""
    moment = parse_ts(last_maintained_at, "last_maintained_at")
    return format_ts(moment + timedelta(days=MAINTENANCE_DAYS))


def maintenance_verdict(consecutive_dnfs: int, last_maintained_at: str, at: str) -> str:
    """``due`` by DNF streak or by clock, else ``sound``."""
    if consecutive_dnfs < 0:
        raise ValidationError("consecutive_dnfs cannot be negative")
    if consecutive_dnfs >= DNF_LIMIT:
        return "due"
    if parse_ts(at, "at") >= parse_ts(maintenance_due_at(last_maintained_at)):
        return "due"
    return "sound"


def _check_hide(_store: Store, values: Record) -> None:
    _tenths(int(values["difficulty_tenths"]), "difficulty_tenths")
    _tenths(int(values["terrain_tenths"]), "terrain_tenths")
    format_microdegrees(int(values["latitude_microdeg"]), "latitude")
    format_microdegrees(int(values["longitude_microdeg"]), "longitude")
    if values["cache_kind"] == "earth" and values["container_size"] != "micro":
        raise ValidationError("an earth cache has no container larger than micro")


def _check_log(store: Store, values: Record) -> None:
    if not creating(values):
        return
    cache = store.get("geocache_hides", int(values["cache_id"]))
    if cache["status"] == "archived":
        raise ConflictError(f"cache {cache['code']} is archived")
    if values["log_kind"] == "found" and cache["status"] != "active":
        raise ConflictError(f"cache {cache['code']} is {cache['status']}")
    if parse_ts(str(values["logged_at"]), "logged_at") < parse_ts(str(cache["hidden_at"])):
        raise ValidationError("logged_at sits before the cache was hidden")
    if values["log_kind"] == "found":
        if str(values["finder_name"]).strip().lower() == str(cache["owner_name"]).strip().lower():
            raise ValidationError("the owner cannot log a find on their own cache")
        already = store.count(
            "geocache_logs",
            {
                "cache_id": int(values["cache_id"]),
                "finder_name": values["finder_name"],
                "log_kind": "found",
                "status": "recorded",
            },
        )
        if already:
            raise ConflictError(f"{values['finder_name']} already found {cache['code']}")


def _check_bug(store: Store, values: Record) -> None:
    if creating(values) and values["status"] == "in_cache" and not values.get("cache_id"):
        raise ValidationError("a bug in a cache names the cache")
    if values.get("cache_id"):
        cache = store.get("geocache_hides", int(values["cache_id"]))
        if cache["status"] == "archived":
            raise ConflictError(f"cache {cache['code']} is archived")


def rating_label(tenths: int) -> str:
    """Render a difficulty or terrain rating as ``2.5`` text."""
    value = _tenths(tenths, "rating_tenths")
    return f"{value // 10}.{value % 10}"


def find_rate_bp(finds: int, dnfs: int) -> int:
    """Find share of resolved logs in basis points, exact.

    Notes never resolve a hunt, so the rate runs over finds
    plus DNFs only; a cache with neither reports zero rather
    than dividing by an empty register.
    """
    if finds < 0 or dnfs < 0:
        raise ValidationError("finds and dnfs cannot be negative")
    resolved = finds + dnfs
    if resolved == 0:
        return 0
    return finds * 10_000 // resolved


def cache_age_days(hidden_at: str, at: str) -> int:
    """Whole days a hide has stood at an explicit moment."""
    hidden = parse_ts(hidden_at, "hidden_at")
    moment = parse_ts(at, "at")
    if moment < hidden:
        raise ValidationError("at sits before the cache was hidden")
    return (moment - hidden).days


HIDE_SPEC = spec(
    "geocache_hides",
    code=text(max_length=20),
    owner_name=text(max_length=80),
    cache_kind=text(choices=CACHE_KINDS),
    container_size=text(choices=CONTAINER_SIZES),
    difficulty_tenths=count(minimum=MIN_TENTHS, maximum=MAX_TENTHS),
    terrain_tenths=count(minimum=MIN_TENTHS, maximum=MAX_TENTHS),
    latitude_microdeg=count(minimum=-MAX_LATITUDE_MICRODEG, maximum=MAX_LATITUDE_MICRODEG),
    longitude_microdeg=count(minimum=-MAX_LONGITUDE_MICRODEG, maximum=MAX_LONGITUDE_MICRODEG),
    hidden_at=stamp(),
    status=status("active", ("active", "disabled", "archived")),
    unique=("code",),
    transitions={"active": ("disabled", "archived"), "disabled": ("active", "archived")},
    validate=_check_hide,
)
LOG_SPEC = spec(
    "geocache_logs",
    cache_id=ref(),
    finder_name=text(max_length=80),
    log_kind=text(choices=LOG_KINDS),
    logged_at=stamp(),
    first_to_find=flag(),
    points=count(minimum=0, maximum=10_000, default=0),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_log,
)
MAINTENANCE_SPEC = spec(
    "geocache_maintenance",
    cache_id=ref(),
    maintainer_name=text(max_length=80),
    visited_at=stamp(),
    action=text(choices=MAINTENANCE_ACTIONS),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)
BUG_SPEC = spec(
    "geocache_bugs",
    code=text(max_length=20),
    owner_name=text(max_length=80),
    goal=text(max_length=160),
    cache_id=count(minimum=1, required=False),
    holder_name=text(max_length=80, required=False, default=""),
    status=status("travelling", BUG_STATES),
    unique=("code",),
    transitions={
        "in_cache": ("travelling", "lost", "retired"),
        "travelling": ("in_cache", "lost", "retired"),
        "lost": ("in_cache", "travelling", "retired"),
    },
    validate=_check_bug,
)


def quote_geocaching(difficulty_tenths: int, terrain_tenths: int) -> Record:
    """Points a find earns, with and without the first bonus."""
    return {
        "difficulty_tenths": difficulty_tenths,
        "terrain_tenths": terrain_tenths,
        "find_points": find_points(difficulty_tenths, terrain_tenths, False),
        "first_to_find_points": find_points(difficulty_tenths, terrain_tenths, True),
    }


SPECS = specs_of(HIDE_SPEC, LOG_SPEC, MAINTENANCE_SPEC, BUG_SPEC)
