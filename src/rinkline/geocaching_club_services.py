"""Service layer for geocaching_club: transactional domain logic.

Ratings, coordinates, points, and specs live in
``geocaching_club_domain``; this module keeps the writes, with
the separation scan and first-to-find settled inside the same
transaction that stores the row.
"""

from __future__ import annotations

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.geocaching_club_domain import (
    MIN_SEPARATION_MICRODEG,
    find_points,
    find_rate_bp,
    format_microdegrees,
    maintenance_verdict,
    too_close,
)
from rinkline.store import Record, Store


def hide_cache(
    store: Store,
    code: str,
    owner_name: str,
    cache_kind: str,
    container_size: str,
    difficulty_tenths: int,
    terrain_tenths: int,
    latitude_microdeg: int,
    longitude_microdeg: int,
    hidden_at: str,
) -> Record:
    """Hide a cache clear of every live neighbour."""
    parse_ts(hidden_at, "hidden_at")
    with store.transaction():
        span = MIN_SEPARATION_MICRODEG
        candidates = store.conn.execute(
            "SELECT code, latitude_microdeg, longitude_microdeg"
            " FROM geocache_hides WHERE status IN (?, ?)"
            " AND latitude_microdeg BETWEEN ? AND ?"
            " AND longitude_microdeg BETWEEN ? AND ?",
            (
                "active",
                "disabled",
                latitude_microdeg - span,
                latitude_microdeg + span,
                longitude_microdeg - span,
                longitude_microdeg + span,
            ),
        ).fetchall()
        for other in candidates:
            if too_close(
                latitude_microdeg,
                longitude_microdeg,
                int(other["latitude_microdeg"]),
                int(other["longitude_microdeg"]),
            ):
                raise ConflictError(f"too close to cache {other['code']}")
        row = store.add(
            "geocache_hides",
            code=code,
            owner_name=owner_name,
            cache_kind=cache_kind,
            container_size=container_size,
            difficulty_tenths=difficulty_tenths,
            terrain_tenths=terrain_tenths,
            latitude_microdeg=latitude_microdeg,
            longitude_microdeg=longitude_microdeg,
            hidden_at=hidden_at,
        )
    row["latitude"] = format_microdegrees(latitude_microdeg, "latitude")
    row["longitude"] = format_microdegrees(longitude_microdeg, "longitude")
    return row


def log_cache(
    store: Store, cache_id: int, finder_name: str, log_kind: str, logged_at: str
) -> Record:
    """Log a find, DNF, or note; first find takes the bonus."""
    parse_ts(logged_at, "logged_at")
    with store.transaction():
        cache = store.get("geocache_hides", cache_id)
        first = False
        points = 0
        if log_kind == "found":
            prior = store.count(
                "geocache_logs",
                {"cache_id": cache_id, "log_kind": "found", "status": "recorded"},
            )
            first = prior == 0
            points = find_points(
                int(cache["difficulty_tenths"]), int(cache["terrain_tenths"]), first
            )
        return store.add(
            "geocache_logs",
            cache_id=cache_id,
            finder_name=finder_name,
            log_kind=log_kind,
            logged_at=logged_at,
            first_to_find=1 if first else 0,
            points=points,
        )


def maintain_cache(
    store: Store, cache_id: int, maintainer_name: str, visited_at: str, action: str
) -> Record:
    """Record a maintenance visit; a disabled cache reopens."""
    parse_ts(visited_at, "visited_at")
    with store.transaction():
        cache = store.get("geocache_hides", cache_id)
        if cache["status"] == "archived":
            raise ConflictError(f"cache {cache['code']} is archived")
        row = store.add(
            "geocache_maintenance",
            cache_id=cache_id,
            maintainer_name=maintainer_name,
            visited_at=visited_at,
            action=action,
        )
        if cache["status"] == "disabled":
            store.transition("geocache_hides", cache_id, "active")
            row["cache_status"] = "active"
        else:
            row["cache_status"] = cache["status"]
    return row


def archive_cache(store: Store, cache_id: int) -> Record:
    """Archive a hide once no travel bug still sits inside it."""
    with store.transaction():
        cache = store.get("geocache_hides", cache_id)
        if cache["status"] == "archived":
            raise ConflictError(f"cache {cache['code']} is already archived")
        bugs = store.count("geocache_bugs", {"cache_id": cache_id, "status": "in_cache"})
        if bugs:
            raise ConflictError(f"cache {cache['code']} still holds {bugs} travel bugs")
        return store.transition("geocache_hides", cache_id, "archived")


def release_bug(store: Store, code: str, owner_name: str, goal: str, cache_id: int) -> Record:
    """Release a travel bug into an active cache."""
    with store.transaction():
        cache = store.get("geocache_hides", cache_id)
        if cache["status"] != "active":
            raise ConflictError(f"cache {cache['code']} is {cache['status']}")
        return store.add(
            "geocache_bugs",
            code=code,
            owner_name=owner_name,
            goal=goal,
            cache_id=cache_id,
            status="in_cache",
        )


def move_bug(store: Store, bug_id: int, holder_name: str, cache_id: int | None = None) -> Record:
    """Pick a bug up, or drop a carried bug into a named cache."""
    if not holder_name.strip() and cache_id is None:
        raise ValidationError("a pickup names its holder")
    with store.transaction():
        bug = store.get("geocache_bugs", bug_id)
        if cache_id is None:
            if bug["status"] != "in_cache":
                raise ConflictError(f"bug {bug['code']} is {bug['status']}")
            return store.transition(
                "geocache_bugs",
                bug_id,
                "travelling",
                {"holder_name": holder_name, "cache_id": None},
            )
        if bug["status"] != "travelling":
            raise ConflictError(f"bug {bug['code']} is {bug['status']}")
        cache = store.get("geocache_hides", cache_id)
        if cache["status"] != "active":
            raise ConflictError(f"cache {cache['code']} is {cache['status']}")
        return store.transition(
            "geocache_bugs",
            bug_id,
            "in_cache",
            {"holder_name": "", "cache_id": cache_id},
        )


def cache_position(store: Store, cache_id: int, at: str) -> Record:
    """One hide's standing at an explicit moment, counted in SQL."""
    parse_ts(at, "at")
    cache = store.get("geocache_hides", cache_id)
    recent = store.list(
        "geocache_logs",
        where={"cache_id": cache_id, "status": "recorded"},
        order="logged_at",
        limit=10,
        descending=True,
    )
    streak = 0
    for row in recent:
        if row["log_kind"] != "dnf":
            break
        streak += 1
    last_visit = store.latest(
        "geocache_maintenance",
        where={"cache_id": cache_id, "status": "recorded"},
        order="visited_at",
    )
    clock_from = str(last_visit["visited_at"]) if last_visit else str(cache["hidden_at"])
    return {
        "cache": cache,
        "latitude": format_microdegrees(int(cache["latitude_microdeg"]), "latitude"),
        "longitude": format_microdegrees(int(cache["longitude_microdeg"]), "longitude"),
        "finds": store.count(
            "geocache_logs",
            {"cache_id": cache_id, "log_kind": "found", "status": "recorded"},
        ),
        "dnfs": store.count(
            "geocache_logs",
            {"cache_id": cache_id, "log_kind": "dnf", "status": "recorded"},
        ),
        "points_awarded": store.sum_field(
            "geocache_logs", "points", {"cache_id": cache_id, "status": "recorded"}
        ),
        "consecutive_dnfs": streak,
        "maintenance": maintenance_verdict(streak, clock_from, at),
        "bugs_inside": store.count("geocache_bugs", {"cache_id": cache_id, "status": "in_cache"}),
    }


def finder_position(store: Store, finder_name: str) -> Record:
    """One finder's standing, counted in SQL by bound name."""
    finds = store.count(
        "geocache_logs",
        {"finder_name": finder_name, "log_kind": "found", "status": "recorded"},
    )
    dnfs = store.count(
        "geocache_logs",
        {"finder_name": finder_name, "log_kind": "dnf", "status": "recorded"},
    )
    return {
        "finder_name": finder_name,
        "finds": finds,
        "dnfs": dnfs,
        "first_to_finds": store.count(
            "geocache_logs",
            {
                "finder_name": finder_name,
                "log_kind": "found",
                "first_to_find": 1,
                "status": "recorded",
            },
        ),
        "points": store.sum_field(
            "geocache_logs",
            "points",
            {"finder_name": finder_name, "status": "recorded"},
        ),
        "find_rate_bp": find_rate_bp(finds, dnfs),
        "bugs_held": store.count(
            "geocache_bugs", {"holder_name": finder_name, "status": "travelling"}
        ),
    }
