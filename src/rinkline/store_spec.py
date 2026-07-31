"""Record specs: validator and fixture helpers, re-exported.

Split from ``store`` so the declarative half (what a table looks like)
reads separately from the transactional half (how rows are written).
The Field/Spec declarations, factories, and coercion live in
``store_fields`` and are re-exported here under the name slices
already import; the shared validator and fixture helpers slices
call live in this module, and ``store`` re-exports these names again.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from datetime import datetime
from typing import TYPE_CHECKING, Any

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store_fields import EMAIL_PATTERN as EMAIL_PATTERN
from rinkline.store_fields import IDENTIFIER_RE as IDENTIFIER_RE
from rinkline.store_fields import SERVICE_TRANSITIONS as SERVICE_TRANSITIONS
from rinkline.store_fields import Field as Field
from rinkline.store_fields import Hook as Hook
from rinkline.store_fields import Record as Record
from rinkline.store_fields import Spec as Spec
from rinkline.store_fields import TransitionHook as TransitionHook
from rinkline.store_fields import _check_identifier as _check_identifier
from rinkline.store_fields import _coerce as _coerce
from rinkline.store_fields import count as count
from rinkline.store_fields import email as email
from rinkline.store_fields import flag as flag
from rinkline.store_fields import match_spec as match_spec
from rinkline.store_fields import money as money
from rinkline.store_fields import player_spec as player_spec
from rinkline.store_fields import recorded_spec as recorded_spec
from rinkline.store_fields import ref as ref
from rinkline.store_fields import spec as spec
from rinkline.store_fields import specs_of as specs_of
from rinkline.store_fields import stamp as stamp
from rinkline.store_fields import status as status
from rinkline.store_fields import team_spec as team_spec
from rinkline.store_fields import text as text

if TYPE_CHECKING:
    from rinkline.store import Store


def creating(values: Record) -> bool:
    """True when a validate hook runs for a create, not an update.

    The store injects ``id`` into the merged record only on the
    update path (see ``Store._update``), so a hook that must gate
    creation only — a suspended licence refusing new playlists, a
    closed loyalty account refusing new lots — asks this instead
    of spelling the ``"id" not in values`` heuristic inline, where
    it reads like a missing-field check rather than a lifecycle
    rule. Updates of existing rows (voiding, expiring, settling)
    must stay possible after the parent record closes.
    """
    return "id" not in values


def require_computed(values: Record, field: str, expected: int) -> None:
    """Refuse a stored integer that is not the computed value.

    Slices pin derived money and shares on the row so history
    stays explainable, and each validator spelled the same
    compare-and-refuse; the refusal lives here once, naming the
    field and the exact computed value the caller derived.
    """
    if int(values[field]) != expected:
        raise ValidationError(f"{field} must be the computed {expected}")


def require_playing(store: Store, table: str, match_id: int) -> Record:
    """The fixture row, refused unless play is under way.

    Every match slice spelled the same fetch-and-check in its
    validators; the refusal lives here once, naming the match
    and the status that blocks recording against it.
    """
    match = store.get(table, match_id)
    if match["status"] != "playing":
        raise ConflictError(f"match #{match['id']} is {match['status']}")
    return match


def sign_player(
    store: Store,
    player_table: str,
    team_table: str,
    positions: tuple[str, ...],
    code: str,
    name: str,
    email: str,
    team_id: int,
    position: str,
) -> Record:
    """Sign a player to an active squad at a stated position."""
    if position not in positions:
        raise ValidationError(f"position must be one of {', '.join(positions)}")
    with store.transaction():
        team = store.get(team_table, team_id)
        if team["status"] != "active":
            raise ConflictError(f"team {team['code']} is {team['status']}")
        return store.add(
            player_table, code=code, name=name, email=email, team_id=team_id, position=position
        )


def register_team(store: Store, table: str, code: str, name: str, captain_name: str) -> Record:
    """Register a team under its captain."""
    return store.add(table, code=code, name=name, captain_name=captain_name)


def schedule_fixture(
    store: Store,
    match_table: str,
    venue_key: str,
    venue_id: int,
    starts_at: str,
    member_kind: str,
    fee_cents: int,
    home_team_id: int,
    away_team_id: int,
    extra: dict[str, Any] | None = None,
) -> Record:
    """Book a fixture; the validator pins fee, venue, and teams."""
    with store.transaction():
        return store.add(
            match_table,
            **{
                venue_key: venue_id,
                "home_team_id": home_team_id,
                "away_team_id": away_team_id,
                **(extra or {}),
                "starts_at": starts_at,
                "member_kind": member_kind,
                "fee_cents": fee_cents,
            },
        )


def start_fixture(
    store: Store, match_table: str, venue_table: str, venue_key: str, match_id: int
) -> Record:
    """Start a scheduled fixture on an in-service venue."""
    with store.transaction():
        match = store.get(match_table, match_id)
        if match["status"] != "scheduled":
            raise ConflictError(f"match #{match_id} is {match['status']}")
        venue = store.get(venue_table, int(match[venue_key]))
        if venue["status"] != "in_service":
            raise ConflictError(f"venue {venue['code']} is {venue['status']}")
        return store.transition(match_table, match_id, "playing")


def cancel_fixture(
    store: Store,
    match_table: str,
    match_id: int,
    cancelled_at: str,
    refund_cents: Callable[[int, str, str], int],
) -> Record:
    """Cancel a scheduled fixture, refunding by notice."""
    with store.transaction():
        match = store.get(match_table, match_id)
        if match["status"] != "scheduled":
            raise ConflictError(f"match #{match_id} cannot cancel: {match['status']}")
        return store.transition(
            match_table,
            match_id,
            "cancelled",
            {
                "refund_cents": refund_cents(
                    int(match["fee_cents"]), str(match["starts_at"]), cancelled_at
                )
            },
        )


def check_fixture(
    store: Store,
    values: Record,
    venue_table: str,
    venue_key: str,
    team_table: str,
) -> None:
    """Refuse self-play; on create, venue in service, teams active."""
    if int(values["home_team_id"]) == int(values["away_team_id"]):
        raise ValidationError("a team cannot play themselves")
    if not creating(values):
        return
    venue = store.get(venue_table, int(values[venue_key]))
    if venue["status"] != "in_service":
        raise ConflictError(f"venue {venue['code']} is {venue['status']}")
    for key in ("home_team_id", "away_team_id"):
        team = store.get(team_table, int(values[key]))
        if team["status"] != "active":
            raise ConflictError(f"team {team['code']} is {team['status']}")


def recent_rows(
    store: Store,
    table: str,
    order_field: str,
    limit: int,
    limit_max: int,
    fields: tuple[str, ...],
) -> list[Record]:
    """Latest recorded rows, newest first, bounded, fields picked."""
    require_limit(limit, limit_max)
    rows = store.list(
        table,
        where={"status": "recorded"},
        order=order_field,
        descending=True,
        limit=limit,
    )
    return [{field: row[field] for field in fields} for row in rows]


def club_summary(
    store: Store,
    start: datetime,
    end: datetime,
    prefix: str,
    venue_table: str,
    venue_key: str,
    extras: Record,
) -> Record:
    """Window summary shared by club slices, extras stated per slice.

    Venue, team, and player counts are live-status counts; match
    and goal counts are confined to the half-open window in bound
    SQL, and fees sum over fixtures not cancelled.
    """
    window = store.window(start, end)
    return {
        venue_key: store.count(venue_table, {"status": "in_service"}),
        "teams_active": store.count(f"{prefix}_teams", {"status": "active"}),
        "players_active": store.count(f"{prefix}_players", {"status": "active"}),
        "matches": window.count(f"{prefix}_matches", "starts_at"),
        "matches_finished": store.count(f"{prefix}_matches", {"status": "finished"}),
        "goals": window.count(f"{prefix}_goals", "scored_at"),
        **extras,
        "fees_cents": store.sum_field(
            f"{prefix}_matches",
            "fee_cents",
            {"status": ("scheduled", "playing", "finished")},
        ),
    }


def finish_fixture(
    store: Store,
    match_table: str,
    match_id: int,
    totals_of: Callable[[Store, Record], dict[str, int]],
    league_points: Callable[[int, int], int],
    home_key: str,
    away_key: str,
) -> Record:
    """Full time: settle league points from the recorded score."""
    with store.transaction():
        match = store.get(match_table, match_id)
        if match["status"] != "playing":
            raise ConflictError(f"match #{match_id} is {match['status']}")
        totals = totals_of(store, match)
        return store.transition(
            match_table,
            match_id,
            "finished",
            {
                **totals,
                "home_league_points": league_points(totals[home_key], totals[away_key]),
                "away_league_points": league_points(totals[away_key], totals[home_key]),
            },
        )


def matches_by_surface(
    store: Store, venue_table: str, match_table: str, venue_key: str, surfaces: tuple[str, ...]
) -> dict[str, int]:
    """Matches grouped by venue surface, one grouped join in SQL.

    Surfaces with venues but no matches, and surfaces with no
    venue at all, both report zero; the count query is one
    LEFT JOIN however many venues are registered.
    """
    return store.group_counts_joined(match_table, venue_table, venue_key, "surface", surfaces)


def require_choice(
    field: str, value: str, choices: Collection[str], *, show_value: bool = False
) -> None:
    """Refuse a value outside its declared catalogue, named once.

    Club services spelled the same membership check and refusal
    per surface, kind, and outcome; the message is unchanged,
    including the refused value where a slice named it.
    """
    if value not in choices:
        suffix = f": {value!r}" if show_value else ""
        raise ValidationError(f"{field} must be one of {', '.join(choices)}{suffix}")


def require_limit(limit: int, limit_max: int) -> None:
    """Refuse a report limit outside ``1..limit_max``, named once."""
    if not 1 <= limit <= limit_max:
        raise ValidationError(f"limit runs 1-{limit_max}")


def team_registrar(table: str) -> Callable[..., Record]:
    """An ``add_team`` service for one club's team table."""

    def add_team(store: Store, code: str, name: str, captain_name: str) -> Record:
        """Register a team under its captain."""
        return register_team(store, table, code, name, captain_name)

    return add_team


def player_signer(prefix: str, positions: tuple[str, ...]) -> Callable[..., Record]:
    """An ``add_player`` service signing to a club's squads."""

    def add_player(
        store: Store, code: str, name: str, email: str, team_id: int, position: str
    ) -> Record:
        """Sign a player to an active squad at a stated position."""
        return sign_player(
            store,
            f"{prefix}_players",
            f"{prefix}_teams",
            positions,
            code=code,
            name=name,
            email=email,
            team_id=team_id,
            position=position,
        )

    return add_player


def venue_registrar(table: str, surfaces: tuple[str, ...]) -> Callable[..., Record]:
    """An ``add_<venue>`` service registering by surface."""

    def add_venue(store: Store, code: str, name: str, surface: str) -> Record:
        """Register a venue by its surface."""
        require_choice("surface", surface, surfaces)
        return store.add(table, code=code, name=name, surface=surface)

    return add_venue


def fixture_starter(match_table: str, venue_table: str, venue_key: str) -> Callable[..., Record]:
    """A ``start_match`` service for one club's fixtures."""

    def start_match(store: Store, match_id: int) -> Record:
        """Start a scheduled fixture on an in-service venue."""
        return start_fixture(store, match_table, venue_table, venue_key, match_id)

    return start_match


def fixture_canceller(
    match_table: str, refund_cents: Callable[[int, str, str], int]
) -> Callable[..., Record]:
    """A ``cancel_match`` service refunding by notice."""

    def cancel_match(store: Store, match_id: int, cancelled_at: str) -> Record:
        """Cancel a scheduled fixture, refunding by notice."""
        parse_ts(cancelled_at, "cancelled_at")
        return cancel_fixture(store, match_table, match_id, cancelled_at, refund_cents)

    return cancel_match
