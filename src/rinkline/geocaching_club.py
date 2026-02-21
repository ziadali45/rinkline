"""Geocaching club: hides, find logs, maintenance, travel bugs.

Rules unique to this slice:
- Difficulty and terrain are tenths in half steps, coordinates
  are integer microdegrees, and a new hide keeps the separation
  rule from every live neighbour, checked against a bound
  latitude/longitude box in SQL inside the hiding transaction.
- A find earns exact points from the two ratings; the first
  finder takes a bonus counted in the logging transaction, the
  owner never finds their own cache, and nobody finds twice.
- Three DNFs in a row or 180 days without a visit makes
  maintenance due; a visit reopens a disabled hide, and a hide
  archives only once no travel bug still sits inside it.
- Owner, finder, and holder names make the registers
  manager-only; hiding, logging, maintenance, and bug moves
  are operator work; catalogue and quote name nobody.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.geocaching_club_domain import (
    BUG_SPEC,
    CACHE_KINDS,
    CONTAINER_SIZES,
    HIDE_SPEC,
    LOG_KINDS,
    LOG_SPEC,
    MAINTENANCE_SPEC,
    SPECS,
    cache_age_days,
    find_points,
    find_rate_bp,
    format_microdegrees,
    maintenance_verdict,
    quote_geocaching,
    rating_label,
    too_close,
)
from rinkline.geocaching_club_services import (
    archive_cache,
    cache_position,
    finder_position,
    hide_cache,
    log_cache,
    maintain_cache,
    move_bug,
    release_bug,
)
from rinkline.store import Record, Store

__all__ = [
    "BUG_SPEC",
    "CACHE_KINDS",
    "COMMANDS",
    "CONTAINER_SIZES",
    "HIDE_SPEC",
    "LOG_KINDS",
    "LOG_SPEC",
    "MAINTENANCE_SPEC",
    "SPECS",
    "archive_cache",
    "cache_age_days",
    "cache_position",
    "find_points",
    "find_rate_bp",
    "finder_position",
    "format_microdegrees",
    "geocaching_summary",
    "hide_cache",
    "log_cache",
    "maintain_cache",
    "maintenance_verdict",
    "move_bug",
    "quote_geocaching",
    "rating_label",
    "release_bug",
    "too_close",
]


def geocaching_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Hides, logs, points, and maintenance in an explicit window."""
    window = store.window(start, end)
    return {
        "hides_by_kind": store.group_counts("geocache_hides", "cache_kind", choices=CACHE_KINDS),
        "hidden": window.count("geocache_hides", "hidden_at"),
        "logs_by_kind": window.groups("geocache_logs", "log_kind", LOG_KINDS, "logged_at"),
        "points_awarded": window.total("geocache_logs", "points", "logged_at"),
        "first_to_finds": window.count(
            "geocache_logs", "logged_at", log_kind="found", first_to_find=1
        ),
        "maintenance_visits": window.count("geocache_maintenance", "visited_at"),
        "bugs_travelling": store.count("geocache_bugs", {"status": "travelling"}),
        "bugs_lost": store.count("geocache_bugs", {"status": "lost"}),
    }


catalogue = commands.catalogue_of(
    cache_kinds=CACHE_KINDS, container_sizes=CONTAINER_SIZES, log_kinds=LOG_KINDS
)
list_hides = commands.lister("geocache_hides", order="code", filters=("cache_kind", "status"))
list_logs = commands.lister(
    "geocache_logs",
    order="logged_at",
    filters=("log_kind", "status"),
    int_filters=("cache_id",),
)
list_bugs = commands.lister("geocache_bugs", order="code", filters=("status",))
hide = commands.delegate(
    hide_cache,
    "code",
    "owner_name",
    "cache_kind",
    "container_size",
    "difficulty_tenths:int",
    "terrain_tenths:int",
    "latitude_microdeg:int",
    "longitude_microdeg:int",
    "hidden_at",
)
disable = commands.transitioner("geocache_hides", "disabled")
archive = commands.delegate(archive_cache, "id:int")
log = commands.delegate(log_cache, "cache_id:int", "finder_name", "log_kind", "logged_at")
maintain = commands.delegate(
    maintain_cache, "cache_id:int", "maintainer_name", "visited_at", "action"
)
bug_release = commands.delegate(release_bug, "code", "owner_name", "goal", "cache_id:int")
bug_pickup = commands.delegate(move_bug, "id:int", "holder_name")
bug_drop = commands.delegate(move_bug, "id:int", "holder_name?", "cache_id:int")
bug_lost = commands.transitioner("geocache_bugs", "lost")
position = commands.delegate(cache_position, "id:int", "at")
quote = commands.calculator(quote_geocaching, "difficulty_tenths:int", "terrain_tenths:int")
finder = commands.delegate(finder_position, "finder_name")
summary = commands.delegate(geocaching_summary, "window")

COMMANDS = commands.registry(
    "geocaching",
    ("catalogue", "Cache kinds, container sizes, and log kinds.", catalogue),
    ("quote", "Points a find earns at these ratings.", quote),
    ("hides", "Hides with owner names (manager).", list_hides),
    ("logs", "Find logs with finder names (manager).", list_logs),
    ("bugs", "Travel bugs with owner names (manager).", list_bugs),
    ("position", "Hide standing and maintenance verdict (manager).", position),
    ("finder", "Finder standing by name (manager).", finder),
    ("summary", "Geocaching summary (manager).", summary),
    ("hide", "Hide a cache clear of live neighbours.", hide),
    ("disable", "Disable a hide pending maintenance.", disable),
    ("archive", "Archive a hide holding no travel bugs.", archive),
    ("log", "Log a find, DNF, or note.", log),
    ("maintain", "Record a maintenance visit.", maintain),
    ("bug-release", "Release a travel bug into a cache.", bug_release),
    ("bug-pickup", "Pick a travel bug up by name.", bug_pickup),
    ("bug-drop", "Drop a carried bug into a cache.", bug_drop),
    ("bug-lost", "Mark a travel bug lost.", bug_lost),
)
