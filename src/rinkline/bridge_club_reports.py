"""Reports for the bridge club: due lists and standings.

Sessions due, session standings, pair position, the window
summary, and the quote, split from the transactional
services in ``bridge_club_services`` so scoring reads stay
apart from entries and results being recorded."""

from __future__ import annotations

from datetime import datetime

from rinkline.bridge_club_domain import (
    DECK_STATUSES,
    DIRECTIONS,
    ENTRY_STATUSES,
    GRADES,
    MOVEMENTS,
    SESSION_STATUSES,
    contract_score,
    imps_for_difference,
    matchpoints_x2,
    percentage_bp,
    session_fee_cents,
)
from rinkline.store import Record, Store


def sessions_due(store: Store, at: datetime, within_days: int) -> list[Record]:
    """Scheduled sessions starting inside a stated horizon."""
    rows = store.list_due(
        "bridge_sessions", "starts_at", at, within_days, where={"status": "scheduled"}
    )
    for row in rows:
        row["pairs_entered"] = store.count(
            "bridge_entries",
            {"session_id": int(row["id"]), "status": ("entered", "checked_in")},
        )
    return rows


def session_standings(store: Store, session_id: int) -> list[Record]:
    """Matchpoint ranking for a session, percentage of the top.

    Each board's results are matchpointed among themselves;
    east-west pairs take the complement of the north-south
    matchpoints on every board they played.
    """
    store.get("bridge_sessions", session_id)
    deals = store.list("bridge_deals", where={"session_id": session_id}, order="board_number")
    totals: dict[int, list[int]] = {}
    for deal in deals:
        results = store.list(
            "bridge_results", where={"deal_id": int(deal["id"]), "status": "recorded"}
        )
        if len(results) < 2:
            continue
        scores = [int(result["score_ns"]) for result in results]
        top = 2 * (len(results) - 1)
        for result in results:
            ns_mp = matchpoints_x2(scores, int(result["score_ns"]))
            for pair_id, mp in (
                (int(result["ns_pair_id"]), ns_mp),
                (int(result["ew_pair_id"]), top - ns_mp),
            ):
                entry = totals.setdefault(pair_id, [0, 0, 0])
                entry[0] += mp
                entry[1] += top
                entry[2] += 1
    table: list[Record] = []
    for pair_id, (mp, top, boards) in totals.items():
        pair = store.get("bridge_pairs", pair_id)
        table.append(
            {
                "pair_id": pair_id,
                "code": pair["code"],
                "boards": boards,
                "matchpoints_x2": mp,
                "top_x2": top,
                "percentage_bp": percentage_bp(mp, top),
            }
        )
    table.sort(key=lambda row: (-int(row["percentage_bp"]), str(row["code"])))
    for rank, row in enumerate(table, start=1):
        row["rank"] = rank
    return table


def pair_position(store: Store, pair_id: int) -> Record:
    """Entries, boards, and average score for one pair."""
    pair = store.get("bridge_pairs", pair_id)
    ns_results = store.list("bridge_results", where={"ns_pair_id": pair_id, "status": "recorded"})
    ew_results = store.list("bridge_results", where={"ew_pair_id": pair_id, "status": "recorded"})
    signed = [int(row["score_ns"]) for row in ns_results] + [
        -int(row["score_ns"]) for row in ew_results
    ]
    return {
        "pair_id": pair_id,
        "code": pair["code"],
        "status": pair["status"],
        "first_member": store.get("bridge_members", int(pair["first_member_id"]))["name"],
        "second_member": store.get("bridge_members", int(pair["second_member_id"]))["name"],
        "sessions_entered": store.count("bridge_entries", {"pair_id": pair_id}),
        "boards_played": len(signed),
        "average_score": sum(signed) // len(signed) if signed else None,
        "best_score": max(signed) if signed else None,
    }


def bridge_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Members, sessions, entries, results, and decks in a window."""
    window = store.window(start, end)
    return {
        **store.grouped(
            (
                ("members_by_grade", "bridge_members", "grade", GRADES),
                ("sessions_by_status", "bridge_sessions", "status", SESSION_STATUSES),
                ("sessions_by_movement", "bridge_sessions", "movement", MOVEMENTS),
                ("entries_by_direction", "bridge_entries", "direction", DIRECTIONS),
                ("entries_by_status", "bridge_entries", "status", ENTRY_STATUSES),
                ("decks_by_status", "bridge_decks", "status", DECK_STATUSES),
            )
        ),
        "sessions": window.count("bridge_sessions", "starts_at"),
        "results": store.count("bridge_results", {"status": "recorded"}),
        "fees_cents": window.total("bridge_sessions", "fee_cents", "starts_at"),
    }


def quote_bridge(
    level: int, strain: str, double_state: str, tricks_taken: int, vulnerable: bool
) -> Record:
    """Contract score and IMP swing for a stated result."""
    score = contract_score(level, strain, double_state, tricks_taken, vulnerable)
    return {
        "score": score,
        "imps_vs_zero": imps_for_difference(score),
        "session_fee_cents": session_fee_cents("mitchell", 24),
    }
