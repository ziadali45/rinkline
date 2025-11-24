"""Service layer for the bridge club: sessions, results, rankings.

Contract scoring, the vulnerability cycle, validators, and specs
live in ``bridge_club_domain``; this module keeps the functions
that read and write through the store.
"""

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
    dealer_for_board,
    imps_for_difference,
    matchpoints_x2,
    percentage_bp,
    score_for_ns,
    session_fee_cents,
    vulnerability_for_board,
)
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store


def schedule_session(
    store: Store,
    title: str,
    movement: str,
    starts_at: str,
    ends_at: str,
    tables_count: int,
    boards_planned: int,
) -> Record:
    """Schedule a duplicate session; fee follows the movement."""
    fee = session_fee_cents(movement, boards_planned)
    row = store.add(
        "bridge_sessions",
        title=title,
        movement=movement,
        starts_at=starts_at,
        ends_at=ends_at,
        tables_count=tables_count,
        boards_planned=boards_planned,
        fee_cents=fee,
    )
    return row


def enter_pair(
    store: Store, session_id: int, pair_id: int, direction: str, table_number: int
) -> Record:
    """Enter a pair in a direction; fields cap at the table count."""
    session = store.get("bridge_sessions", session_id)
    if table_number > int(session["tables_count"]):
        raise ValidationError("table_number exceeds the session's tables")
    return store.add(
        "bridge_entries",
        session_id=session_id,
        pair_id=pair_id,
        direction=direction,
        table_number=table_number,
    )


def check_in_entry(store: Store, entry_id: int) -> Record:
    """Check an entered pair in at the desk."""
    return store.transition("bridge_entries", entry_id, "checked_in")


def withdraw_entry(store: Store, entry_id: int) -> Record:
    """Withdraw a pair before or after check-in."""
    return store.transition("bridge_entries", entry_id, "withdrawn")


def start_session(store: Store, session_id: int) -> Record:
    """Start a session and lay out its boards with dealer and vuln.

    Every planned board is created in the same transaction, so
    a session in progress always has its full set of deals and
    the cycle-derived dealer and vulnerability on each.
    """
    session = store.get_in("bridge_sessions", session_id, ("scheduled",), "bridge session")
    entered = store.count(
        "bridge_entries", {"session_id": session_id, "status": ("entered", "checked_in")}
    )
    if entered < 2:
        raise ConflictError("a session needs at least two entered pairs")
    with store.transaction():
        row = store.transition("bridge_sessions", session_id, "in_progress")
        for number in range(1, int(session["boards_planned"]) + 1):
            store.add(
                "bridge_deals",
                session_id=session_id,
                board_number=number,
                dealer=dealer_for_board(number),
                vulnerability=vulnerability_for_board(number),
            )
    row["boards"] = int(session["boards_planned"])
    row["pairs_entered"] = entered
    return row


def cancel_session(store: Store, session_id: int) -> Record:
    """Cancel a session that will not be played."""
    return store.transition("bridge_sessions", session_id, "cancelled")


def complete_session(store: Store, session_id: int) -> Record:
    """Complete a session once every table has a result per board."""
    store.get_in("bridge_sessions", session_id, ("in_progress",), "bridge session")
    entered = {"session_id": session_id, "status": ("entered", "checked_in")}
    tables = min(
        store.count("bridge_entries", {**entered, "direction": "north_south"}),
        store.count("bridge_entries", {**entered, "direction": "east_west"}),
    )
    deals = store.list("bridge_deals", where={"session_id": session_id})
    unscored = sum(
        1
        for deal in deals
        if store.count("bridge_results", {"deal_id": int(deal["id"]), "status": "recorded"})
        < tables
    )
    if unscored:
        raise ConflictError(f"{unscored} boards still have no result")
    return store.transition("bridge_sessions", session_id, "completed")


def record_result(
    store: Store,
    deal_id: int,
    ns_pair_id: int,
    ew_pair_id: int,
    contract_level: int,
    strain: str,
    double_state: str,
    declarer_side: str,
    tricks_taken: int,
) -> Record:
    """Record one table's result; the score is derived, not typed."""
    deal = store.get("bridge_deals", deal_id)
    session = store.get("bridge_sessions", int(deal["session_id"]))
    if session["status"] != "in_progress":
        raise ConflictError(f"session is {session['status']}; results need it in progress")
    for pair_id, direction in ((ns_pair_id, "north_south"), (ew_pair_id, "east_west")):
        entered = store.count(
            "bridge_entries",
            {
                "session_id": session["id"],
                "pair_id": pair_id,
                "direction": direction,
                "status": ("entered", "checked_in"),
            },
        )
        if not entered:
            raise ValidationError(f"pair #{pair_id} is not entered {direction}")
    score = score_for_ns(
        contract_level,
        strain,
        double_state,
        tricks_taken,
        declarer_side,
        str(deal["vulnerability"]),
    )
    with store.transaction():
        row = store.add(
            "bridge_results",
            deal_id=deal_id,
            ns_pair_id=ns_pair_id,
            ew_pair_id=ew_pair_id,
            contract_level=contract_level,
            strain=strain,
            double_state=double_state,
            declarer_side=declarer_side,
            tricks_taken=tricks_taken,
            score_ns=score,
        )
        if deal["status"] != "scored":
            store.transition("bridge_deals", deal_id, "scored")
    row["vulnerability"] = deal["vulnerability"]
    return row


def inspect_deck(
    store: Store,
    deck_id: int,
    checked_at: str,
    checker_name: str,
    cards_counted: int,
    marked_cards: int,
) -> Record:
    """Count and check a deck; a short or marked deck quarantines."""
    passed = marked_cards == 0 and cards_counted == 52
    deck = store.get("bridge_decks", deck_id)
    with store.transaction():
        row = store.add(
            "bridge_deck_inspections",
            deck_id=deck_id,
            checked_at=checked_at,
            checker_name=checker_name,
            cards_counted=cards_counted,
            marked_cards=marked_cards,
            passed=1 if passed else 0,
        )
        if not passed and deck["status"] in ("available", "in_use"):
            store.transition("bridge_decks", deck_id, "quarantined")
        if passed and deck["status"] == "quarantined":
            store.transition("bridge_decks", deck_id, "available")
    row["deck_status"] = store.get("bridge_decks", deck_id)["status"]
    return row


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
