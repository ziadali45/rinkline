"""Geocaching services: separation, first find, bugs, summary."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from rinkline import geocaching_club as geo
from rinkline.auth import require_permission
from rinkline.commands import Context
from rinkline.errors import ConflictError, PermissionDeniedError, ValidationError
from rinkline.store import Store

Ctx = Callable[[str], Context]
JAN = datetime(2027, 1, 1, tzinfo=UTC)
FEB = datetime(2027, 2, 1, tzinfo=UTC)
HIDDEN = "2027-01-03T10:00:00Z"


def hide(store: Store, code: str = "GC-1", lat: int = 51_477_200) -> int:
    row = geo.hide_cache(
        store,
        code,
        "Rue Owner",
        "traditional",
        "small",
        25,
        30,
        lat,
        -127_800,
        HIDDEN,
    )
    return int(row["id"])


def test_hide_renders_coordinates_and_refuses_neighbours(store: Store) -> None:
    first = geo.hide_cache(
        store,
        "GC-1",
        "Rue Owner",
        "traditional",
        "small",
        25,
        30,
        51_477_200,
        -127_800,
        HIDDEN,
    )
    assert first["latitude"] == "51.477200"
    assert first["longitude"] == "-0.127800"
    with pytest.raises(ConflictError, match="too close to cache GC-1"):
        hide(store, "GC-2", lat=51_478_200)
    far = hide(store, "GC-3", lat=51_487_200)
    assert store.get("geocache_hides", far)["code"] == "GC-3"
    with pytest.raises(ValidationError, match="earth cache"):
        geo.hide_cache(
            store,
            "GC-4",
            "Rue Owner",
            "earth",
            "regular",
            10,
            10,
            52_000_000,
            0,
            HIDDEN,
        )
    with pytest.raises(ValidationError, match="half steps"):
        geo.hide_cache(
            store,
            "GC-5",
            "Rue Owner",
            "multi",
            "small",
            12,
            30,
            52_000_000,
            0,
            HIDDEN,
        )


def test_first_find_bonus_owner_and_duplicate_rules(store: Store) -> None:
    cache_id = hide(store)
    with pytest.raises(ValidationError, match="owner cannot"):
        geo.log_cache(store, cache_id, "rue owner", "found", "2027-01-04T10:00:00Z")
    with pytest.raises(ValidationError, match="before the cache was hidden"):
        geo.log_cache(store, cache_id, "Sam", "found", "2027-01-02T10:00:00Z")
    first = geo.log_cache(store, cache_id, "Sam", "found", "2027-01-04T10:00:00Z")
    assert first["first_to_find"] == 1
    assert first["points"] == 100
    with pytest.raises(ConflictError, match="already found"):
        geo.log_cache(store, cache_id, "Sam", "found", "2027-01-05T10:00:00Z")
    second = geo.log_cache(store, cache_id, "Jo", "found", "2027-01-05T11:00:00Z")
    assert second["first_to_find"] == 0
    assert second["points"] == 75
    note = geo.log_cache(store, cache_id, "Kim", "note", "2027-01-06T10:00:00Z")
    assert note["points"] == 0


def test_dnf_streak_maintenance_and_reopen(store: Store) -> None:
    cache_id = hide(store)
    geo.log_cache(store, cache_id, "Sam", "found", "2027-01-04T10:00:00Z")
    for day in ("05", "06", "07"):
        geo.log_cache(store, cache_id, "Kim", "dnf", f"2027-01-{day}T10:00:00Z")
    position = geo.cache_position(store, cache_id, "2027-01-08T10:00:00Z")
    assert position["finds"] == 1
    assert position["dnfs"] == 3
    assert position["consecutive_dnfs"] == 3
    assert position["maintenance"] == "due"
    assert position["points_awarded"] == 100
    store.transition("geocache_hides", cache_id, "disabled")
    with pytest.raises(ConflictError, match="is disabled"):
        geo.log_cache(store, cache_id, "Jo", "found", "2027-01-09T10:00:00Z")
    visit = geo.maintain_cache(store, cache_id, "Rue Owner", "2027-01-10T10:00:00Z", "replaced_log")
    assert visit["cache_status"] == "active"
    assert store.get("geocache_hides", cache_id)["status"] == "active"


def test_travel_bug_moves_and_archive_guard(store: Store) -> None:
    first = hide(store)
    second = hide(store, "GC-3", lat=51_487_200)
    bug = geo.release_bug(store, "TB-1", "Sam", "Reach the coast", first)
    bug_id = int(bug["id"])
    assert bug["status"] == "in_cache"
    with pytest.raises(ConflictError, match="still holds 1 travel bugs"):
        geo.archive_cache(store, first)
    with pytest.raises(ConflictError, match="is in_cache"):
        geo.move_bug(store, bug_id, "", second)
    carried = geo.move_bug(store, bug_id, "Jo")
    assert carried["status"] == "travelling"
    assert carried["holder_name"] == "Jo"
    assert carried["cache_id"] is None
    dropped = geo.move_bug(store, bug_id, "", second)
    assert dropped["status"] == "in_cache"
    assert dropped["cache_id"] == second
    archived = geo.archive_cache(store, first)
    assert archived["status"] == "archived"
    with pytest.raises(ConflictError, match="already archived"):
        geo.archive_cache(store, first)
    with pytest.raises(ConflictError, match="is archived"):
        geo.log_cache(store, first, "Kim", "note", "2027-01-12T10:00:00Z")


def test_summary_and_permissions(ctx_factory: Ctx, store: Store) -> None:
    cache_id = hide(store)
    geo.log_cache(store, cache_id, "Sam", "found", "2027-01-04T10:00:00Z")
    geo.log_cache(store, cache_id, "Kim", "dnf", "2027-01-05T10:00:00Z")
    geo.maintain_cache(store, cache_id, "Rue Owner", "2027-01-06T10:00:00Z", "checked")
    bug = geo.release_bug(store, "TB-1", "Sam", "Reach the coast", cache_id)
    geo.move_bug(store, int(bug["id"]), "Jo")
    summary = geo.geocaching_summary(store, JAN, FEB)
    assert summary["hides_by_kind"]["traditional"] == 1
    assert summary["hidden"] == 1
    assert summary["logs_by_kind"] == {"found": 1, "dnf": 1, "note": 0}
    assert summary["points_awarded"] == 100
    assert summary["first_to_finds"] == 1
    assert summary["maintenance_visits"] == 1
    assert summary["bugs_travelling"] == 1
    empty = geo.geocaching_summary(store, FEB, datetime(2027, 3, 1, tzinfo=UTC))
    assert empty["hidden"] == 0
    assert empty["points_awarded"] == 0
    with pytest.raises(PermissionDeniedError):
        require_permission(ctx_factory("operator").actor, "geocaching logs")
    require_permission(ctx_factory("operator").actor, "geocaching log")
    require_permission(ctx_factory("viewer").actor, "geocaching quote")


def test_finder_position_counts_points_and_bugs(store: Store) -> None:
    cache_id = hide(store)
    other = hide(store, "GC-3", lat=51_487_200)
    geo.log_cache(store, cache_id, "Sam", "found", "2027-01-04T10:00:00Z")
    geo.log_cache(store, other, "Sam", "dnf", "2027-01-05T10:00:00Z")
    bug = geo.release_bug(store, "TB-9", "Jo", "Reach the coast", cache_id)
    geo.move_bug(store, int(bug["id"]), "Sam")
    position = geo.finder_position(store, "Sam")
    assert position["finds"] == 1
    assert position["dnfs"] == 1
    assert position["first_to_finds"] == 1
    assert position["points"] == 100
    assert position["find_rate_bp"] == 5_000
    assert position["bugs_held"] == 1
    nobody = geo.finder_position(store, "Nobody")
    assert nobody["finds"] == 0
    assert nobody["find_rate_bp"] == 0


def test_cli_surface(ctx_factory: Ctx, store: Store) -> None:
    manager = ctx_factory("manager")
    operator = ctx_factory("operator")
    catalogue = geo.catalogue(ctx_factory("viewer"), {})
    assert "mystery" in catalogue["cache_kinds"]
    quote = geo.quote(ctx_factory("viewer"), {"difficulty_tenths": "25", "terrain_tenths": "30"})
    assert quote["first_to_find_points"] == 100
    cache = geo.hide(
        operator,
        {
            "code": "GC-CLI",
            "owner_name": "Rue Owner",
            "cache_kind": "traditional",
            "container_size": "small",
            "difficulty_tenths": "25",
            "terrain_tenths": "30",
            "latitude_microdeg": "51477200",
            "longitude_microdeg": "-127800",
            "hidden_at": HIDDEN,
        },
    )
    logged = geo.log(
        operator,
        {
            "cache_id": str(cache["id"]),
            "finder_name": "Sam",
            "log_kind": "found",
            "logged_at": "2027-01-04T10:00:00Z",
        },
    )
    assert logged["points"] == 100
    hides = geo.list_hides(manager, {"cache_kind": "traditional"})
    assert [row["code"] for row in hides] == ["GC-CLI"]
    finder = geo.finder(manager, {"finder_name": "Sam"})
    assert finder["points"] == 100


def test_cli_disable_maintain_bug_and_archive(ctx_factory: Ctx, store: Store) -> None:
    manager = ctx_factory("manager")
    operator = ctx_factory("operator")
    cache = geo.hide(
        operator,
        {
            "code": "GC-LIFE",
            "owner_name": "Rue Owner",
            "cache_kind": "mystery",
            "container_size": "micro",
            "difficulty_tenths": "35",
            "terrain_tenths": "20",
            "latitude_microdeg": "51477200",
            "longitude_microdeg": "-127800",
            "hidden_at": HIDDEN,
        },
    )
    cache_id = str(cache["id"])
    assert geo.disable(operator, {"id": cache_id})["status"] == "disabled"
    visit = geo.maintain(
        operator,
        {
            "cache_id": cache_id,
            "maintainer_name": "Rue Owner",
            "visited_at": "2027-01-06T10:00:00Z",
            "action": "checked",
        },
    )
    assert visit["cache_status"] == "active"
    bug = geo.bug_release(
        operator,
        {
            "code": "TB-LIFE",
            "owner_name": "Sam",
            "goal": "Reach the coast",
            "cache_id": cache_id,
        },
    )
    carried = geo.bug_pickup(operator, {"id": str(bug["id"]), "holder_name": "Jo"})
    assert carried["status"] == "travelling"
    dropped = geo.bug_drop(operator, {"id": str(bug["id"]), "cache_id": cache_id})
    assert dropped["status"] == "in_cache"
    assert geo.bug_lost(operator, {"id": str(bug["id"])})["status"] == "lost"
    position = geo.position(manager, {"id": cache_id, "at": "2027-01-08T10:00:00Z"})
    assert position["maintenance"] == "sound"
    assert geo.archive(operator, {"id": cache_id})["status"] == "archived"
    logs = geo.list_logs(manager, {"cache_id": cache_id})
    assert logs == []
    bugs = geo.list_bugs(manager, {"status": "lost"})
    assert [row["code"] for row in bugs] == ["TB-LIFE"]


def test_archived_neighbour_frees_its_ground(store: Store) -> None:
    first = hide(store)
    geo.archive_cache(store, first)
    # The same ground is free once the old hide is archived.
    replacement = hide(store, "GC-NEW")
    assert store.get("geocache_hides", replacement)["status"] == "active"
    with pytest.raises(ConflictError, match="too close"):
        hide(store, "GC-CLOSE", lat=51_477_700)


def test_maintenance_on_archived_and_bug_release_guards(store: Store) -> None:
    cache_id = hide(store)
    store.transition("geocache_hides", cache_id, "disabled")
    with pytest.raises(ConflictError, match="is disabled"):
        geo.release_bug(store, "TB-X", "Sam", "Reach the coast", cache_id)
    geo.maintain_cache(store, cache_id, "Rue Owner", "2027-01-06T10:00:00Z", "dried_out")
    geo.archive_cache(store, cache_id)
    with pytest.raises(ConflictError, match="is archived"):
        geo.maintain_cache(store, cache_id, "Rue Owner", "2027-01-07T10:00:00Z", "checked")
    position = geo.cache_position(store, cache_id, "2027-01-08T10:00:00Z")
    assert position["bugs_inside"] == 0
    assert position["latitude"] == "51.477200"
