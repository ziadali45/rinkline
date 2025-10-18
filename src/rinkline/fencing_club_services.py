"""Service layer for fencing: transactional domain logic.

Constants, pure bout/kit rules, validators, and specs live in
``fencing_club_domain``; this module keeps the functions that
read and write through the store.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline.dates import format_ts, parse_ts
from rinkline.fencing_club_domain import (
    COMPETITION_STATUSES,
    FENCER_STATUSES,
    KIT_CHECK_DAYS,
    WEAPONS,
    bout_winner,
    entry_fee_cents,
    indicator,
    kit_passes,
    ranking_points,
    victory_basis_points,
)
from rinkline.store import Record, Store


def enter_competition(
    store: Store, competition_id: int, fencer_id: int, weapons_entered: int
) -> Record:
    """Enter a fencer; fee computed from the competition base."""
    competition = store.get("fencing_competitions", competition_id)
    fencer = store.get("fencing_fencers", fencer_id)
    fee = entry_fee_cents(int(competition["base_fee_cents"]), weapons_entered)
    row = store.add(
        "fencing_entries",
        competition_id=competition_id,
        fencer_id=fencer_id,
        weapon=str(fencer["weapon"]),
        weapons_entered=weapons_entered,
        fee_cents=fee,
    )
    row["fee_cents"] = fee
    return row


def record_bout(
    store: Store,
    competition_id: int,
    piste_id: int,
    left_id: int,
    right_id: int,
    kind: str,
    left_hits: int,
    right_hits: int,
    yellow_cards: int,
    red_cards: int,
    fenced_at: str,
) -> Record:
    """Record a bout; the winner word is computed from hits."""
    winner = bout_winner(kind, left_hits, right_hits)
    row = store.add(
        "fencing_bouts",
        competition_id=competition_id,
        piste_id=piste_id,
        left_id=left_id,
        right_id=right_id,
        kind=kind,
        left_hits=left_hits,
        right_hits=right_hits,
        yellow_cards=yellow_cards,
        red_cards=red_cards,
        winner=winner,
        fenced_at=fenced_at,
    )
    row["winner"] = winner
    row["winner_id"] = left_id if winner == "left" else right_id if winner == "right" else None
    return row


def check_kit(
    store: Store,
    fencer_id: int,
    checked_at: str,
    checker_name: str,
    weight_grams: int,
    blade_cm: int,
    mask_punch_grams: int,
) -> Record:
    """Check a fencer's kit; the pass word is computed, not chosen."""
    fencer = store.get("fencing_fencers", fencer_id)
    passed = kit_passes(str(fencer["weapon"]), weight_grams, blade_cm, mask_punch_grams)
    row = store.add(
        "fencing_kit_checks",
        fencer_id=fencer_id,
        checked_at=checked_at,
        checker_name=checker_name,
        weight_grams=weight_grams,
        blade_cm=blade_cm,
        mask_punch_grams=mask_punch_grams,
        passed=1 if passed else 0,
    )
    row["passed"] = 1 if passed else 0
    row["due_at"] = format_ts(parse_ts(checked_at) + timedelta(days=KIT_CHECK_DAYS))
    return row


def pool_standings(store: Store, competition_id: int) -> list[Record]:
    """Victories, indicator, and ranking points per fencer.

    Bouts are bounded to the competition in SQL; only that
    competition's rows are tallied into the pool table.
    """
    store.get("fencing_competitions", competition_id)
    bouts = store.list(
        "fencing_bouts", where={"competition_id": competition_id, "status": "recorded"}
    )
    entries = store.count(
        "fencing_entries",
        {"competition_id": competition_id, "status": ("entered", "checked_in")},
    )
    table: dict[int, Record] = {}
    for bout in bouts:
        for fencer_id, scored, received, won in (
            (
                int(bout["left_id"]),
                int(bout["left_hits"]),
                int(bout["right_hits"]),
                bout["winner"] == "left",
            ),
            (
                int(bout["right_id"]),
                int(bout["right_hits"]),
                int(bout["left_hits"]),
                bout["winner"] == "right",
            ),
        ):
            entry = table.setdefault(
                fencer_id,
                {
                    "fencer_id": fencer_id,
                    "name": store.get("fencing_fencers", fencer_id)["name"],
                    "victories": 0,
                    "bouts": 0,
                    "hits_scored": 0,
                    "hits_received": 0,
                },
            )
            entry["victories"] = int(entry["victories"]) + (1 if won else 0)
            entry["bouts"] = int(entry["bouts"]) + 1
            entry["hits_scored"] = int(entry["hits_scored"]) + scored
            entry["hits_received"] = int(entry["hits_received"]) + received
    rows = list(table.values())
    for row in rows:
        row["indicator"] = indicator(int(row["hits_scored"]), int(row["hits_received"]))
        row["victory_basis_points"] = victory_basis_points(int(row["victories"]), int(row["bouts"]))
        row["ranking_points"] = ranking_points(
            int(row["victories"]), int(row["indicator"]), entries
        )
    return sorted(
        rows,
        key=lambda row: (
            -int(row["victory_basis_points"]),
            -int(row["indicator"]),
            str(row["name"]),
        ),
    )


def licences_due(store: Store, at: datetime, within_days: int) -> list[Record]:
    """Active fencers whose licence lapses inside a horizon."""
    return store.list_due(
        "fencing_fencers", "licence_until", at, within_days, where={"status": "active"}
    )


def competition_position(store: Store, competition_id: int) -> Record:
    """Entries, bouts, hits, and fees for one competition."""
    competition = store.get("fencing_competitions", competition_id)
    return {
        "competition_id": competition_id,
        "title": competition["title"],
        "weapon": competition["weapon"],
        "status": competition["status"],
        "capacity": competition["capacity"],
        "entries": store.count(
            "fencing_entries",
            {"competition_id": competition_id, "status": ("entered", "checked_in")},
        ),
        "checked_in": store.count(
            "fencing_entries", {"competition_id": competition_id, "status": "checked_in"}
        ),
        "bouts": store.count(
            "fencing_bouts", {"competition_id": competition_id, "status": "recorded"}
        ),
        "hits_scored": store.sum_field(
            "fencing_bouts", "left_hits", {"competition_id": competition_id, "status": "recorded"}
        )
        + store.sum_field(
            "fencing_bouts",
            "right_hits",
            {"competition_id": competition_id, "status": "recorded"},
        ),
        "red_cards": store.sum_field(
            "fencing_bouts", "red_cards", {"competition_id": competition_id, "status": "recorded"}
        ),
        "fees_cents": store.sum_field(
            "fencing_entries",
            "fee_cents",
            {"competition_id": competition_id, "status": ("entered", "checked_in")},
        ),
    }


def fencing_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Competitions, bouts, kit checks, and fees over a window."""
    window = store.window(start, end)
    return {
        "competitions": window.count("fencing_competitions", "starts_at"),
        "competitions_by_status": store.group_counts(
            "fencing_competitions", "status", choices=COMPETITION_STATUSES
        ),
        "competitions_by_weapon": store.group_counts(
            "fencing_competitions", "weapon", choices=WEAPONS
        ),
        "bouts": window.count("fencing_bouts", "fenced_at", status="recorded"),
        "kit_checks": window.count("fencing_kit_checks", "checked_at", status="recorded"),
        "kit_failures": window.count(
            "fencing_kit_checks", "checked_at", status="recorded", passed=0
        ),
        "fencers_by_status": store.group_counts(
            "fencing_fencers", "status", choices=FENCER_STATUSES
        ),
        "pistes_available": store.count("fencing_pistes", {"status": "available"}),
        "fees_cents": store.sum_field(
            "fencing_entries", "fee_cents", {"status": ("entered", "checked_in")}
        ),
    }


def quote_fencing(base_cents: int, weapons_entered: int, victories: int, bouts: int) -> Record:
    """Entry fee and victory share for a competition shape."""
    return {
        "fee_cents": entry_fee_cents(base_cents, weapons_entered),
        "victory_basis_points": victory_basis_points(victories, bouts) if bouts else 0,
    }
