"""Service layer for esports_arena: transactional domain logic.

Constants, pure rules, validators, and specs live in
``esports_arena_domain``; this module keeps the functions that read
and write through the store and re-exports the domain names
existing callers import from here. Station bookings, tournament entries, and results run here.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import minutes_between, parse_ts
from rinkline.esports_arena_domain import (
    BOOKING_SPEC,
    BOOKING_STATUSES,
    CIRCUIT_CAP_WATTS,
    ENTRY_SPEC,
    MAX_BOOKING_MINUTES,
    MIN_BOOKING_MINUTES,
    PRIZE_SHARE_BASIS_POINTS,
    RESULT_SPEC,
    SPECS,
    STATION_KINDS,
    STATION_SPEC,
    TOURNAMENT_SPEC,
    _concurrent_watts,
    _prize_pool,
    _station,
    circuit_load_basis_points,
    fee_cents,
    mbps_from_gbps,
    prize_cents,
    refund_cents,
)
from rinkline.store import Record, Store

__all__ = (
    "BOOKING_SPEC",
    "BOOKING_STATUSES",
    "CIRCUIT_CAP_WATTS",
    "ENTRY_SPEC",
    "MAX_BOOKING_MINUTES",
    "MIN_BOOKING_MINUTES",
    "PRIZE_SHARE_BASIS_POINTS",
    "RESULT_SPEC",
    "SPECS",
    "STATION_KINDS",
    "STATION_SPEC",
    "TOURNAMENT_SPEC",
    "book_station",
    "cancel_booking",
    "circuit_load_basis_points",
    "enter_tournament",
    "esports_summary",
    "fee_cents",
    "mbps_from_gbps",
    "player_history",
    "prize_cents",
    "quote_station",
    "record_result",
    "refund_cents",
    "station_position",
    "tournament_position",
)


def book_station(
    store: Store,
    station_id: int,
    player_name: str,
    player_email: str,
    starts_at: str,
    ends_at: str,
    youngest_age: int,
    booked_at: str,
) -> Record:
    """Book a station; fee, age, overlap, and circuit load are computed."""
    station = _station(store, station_id)
    minutes = int(minutes_between(parse_ts(starts_at), parse_ts(ends_at)))
    row = store.add(
        "esports_bookings",
        station_id=station_id,
        player_name=player_name,
        player_email=player_email,
        starts_at=starts_at,
        ends_at=ends_at,
        minutes=minutes,
        youngest_age=youngest_age,
        fee_cents=fee_cents(int(station["hourly_cents"]), minutes),
        booked_at=booked_at,
    )
    row["station_label"] = station["label"]
    row["circuit_load_basis_points"] = circuit_load_basis_points(
        _concurrent_watts(store, parse_ts(starts_at), parse_ts(ends_at))
    )
    return row


def cancel_booking(store: Store, booking_id: int, cancelled_at: str) -> Record:
    """Cancel on the refund ladder, exact cents recorded on the row."""
    booking = store.get_in("esports_bookings", booking_id, ("booked",), "booking")
    refund = refund_cents(int(booking["fee_cents"]), str(booking["starts_at"]), cancelled_at)
    row = store.transition("esports_bookings", booking_id, "cancelled", {"refunded_cents": refund})
    row["kept_cents"] = int(booking["fee_cents"]) - refund
    return row


def enter_tournament(
    store: Store,
    tournament_id: int,
    player_name: str,
    player_email: str,
    seed: int,
    entered_at: str,
) -> Record:
    """Enter a player; the entry fee is taken from the tournament."""
    tournament = store.get("esports_tournaments", tournament_id)
    row = store.add(
        "esports_entries",
        tournament_id=tournament_id,
        player_name=player_name,
        player_email=player_email,
        seed=seed,
        paid_cents=int(tournament["entry_cents"]),
        entered_at=entered_at,
    )
    row["prize_pool_cents"] = _prize_pool(store, tournament_id)
    return row


def record_result(
    store: Store, tournament_id: int, player_name: str, place: int, recorded_at: str
) -> Record:
    """Record a podium place; the prize derives from the entry pool."""
    pool = _prize_pool(store, tournament_id)
    row = store.add(
        "esports_results",
        tournament_id=tournament_id,
        player_name=player_name,
        place=place,
        prize_cents=prize_cents(pool, place),
        recorded_at=recorded_at,
    )
    row["prize_pool_cents"] = pool
    return row


def tournament_position(store: Store, tournament_id: int) -> Record:
    """Entries, pool, prizes paid, and places left for one tournament."""
    tournament = store.get("esports_tournaments", tournament_id)
    entries = store.list("esports_entries", where={"tournament_id": tournament_id})
    entered = [row for row in entries if row["status"] == "entered"]
    results = store.list(
        "esports_results", where={"tournament_id": tournament_id, "status": "recorded"}
    )
    pool = _prize_pool(store, tournament_id)
    return {
        "tournament_id": tournament_id,
        "name": tournament["name"],
        "game": tournament["game"],
        "status": tournament["status"],
        "entries": len(entered),
        "places_left": int(tournament["max_players"]) - len(entered),
        "prize_pool_cents": pool,
        "prizes_paid_cents": commands.total_cents(results, "prize_cents"),
        "pool_remaining_cents": pool - commands.total_cents(results, "prize_cents"),
        "results_recorded": len(results),
    }


def station_position(store: Store, station_id: int) -> Record:
    """Bookings, minutes, and money for one station."""
    station = _station(store, station_id)
    bookings = store.list("esports_bookings", where={"station_id": station_id})
    live = [row for row in bookings if row["status"] in ("booked", "checked_in", "completed")]
    return {
        "station_id": station_id,
        "label": station["label"],
        "kind": station["kind"],
        "status": station["status"],
        "bookings": len(bookings),
        "minutes_booked": commands.total_cents(live, "minutes"),
        "fees_cents": commands.total_cents(live, "fee_cents"),
        "refunded_cents": commands.total_cents(bookings, "refunded_cents"),
        "power_watts": station["power_watts"],
    }


def esports_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Station money, entries, and prizes over a window."""
    bookings = store.between("esports_bookings", "starts_at", start, end)
    live = [row for row in bookings if row["status"] in ("booked", "checked_in", "completed")]
    entries = store.between("esports_entries", "entered_at", start, end)
    results = store.between("esports_results", "recorded_at", start, end)
    return {
        "bookings": len(bookings),
        "bookings_by_status": commands.counts_by(bookings, "status", BOOKING_STATUSES),
        "minutes_booked": commands.total_cents(live, "minutes"),
        "fees_cents": commands.total_cents(live, "fee_cents"),
        "refunded_cents": commands.total_cents(bookings, "refunded_cents"),
        "entries": len([row for row in entries if row["status"] == "entered"]),
        "entry_cents": commands.total_cents(entries, "paid_cents"),
        "prizes_paid_cents": commands.total_cents(results, "prize_cents"),
    }


def quote_station(hourly_cents: int, minutes: int, power_watts: int) -> Record:
    """Fee and circuit share for a station booking (viewer-safe)."""
    return {
        "minutes": minutes,
        "fee_cents": fee_cents(hourly_cents, minutes),
        "power_watts": power_watts,
        "circuit_load_basis_points": circuit_load_basis_points(power_watts),
    }


def player_history(store: Store, player_email: str) -> list[Record]:
    """One player's station bookings and tournament entries."""
    rows: list[Record] = []
    for booking in store.list("esports_bookings", order="starts_at"):
        if str(booking["player_email"]).lower() != player_email.lower():
            continue
        rows.append(
            {
                "kind": "station",
                "starts_at": booking["starts_at"],
                "status": booking["status"],
                "minutes": booking["minutes"],
                "fee_cents": booking["fee_cents"],
            }
        )
    for entry in store.list("esports_entries", order="entered_at"):
        if str(entry["player_email"]).lower() != player_email.lower():
            continue
        rows.append(
            {
                "kind": "tournament",
                "starts_at": entry["entered_at"],
                "status": entry["status"],
                "minutes": 0,
                "fee_cents": entry["paid_cents"],
            }
        )
    return sorted(rows, key=lambda row: str(row["starts_at"]))
