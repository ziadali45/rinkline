"""Positions for gymnastics_club: standings and summaries.

Split from ``gymnastics_club_reports`` at the read seam so the
transactional services read apart from the bound SQL
aggregates; ``gymnastics_club_reports`` re-exports every name here.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import gymnastics_club_domain as domain
from rinkline.errors import ValidationError
from rinkline.store import Record, Store


def gymnast_position(store: Store, gymnast_id: int) -> Record:
    """One gymnast's entries, best total, and fees, in SQL."""
    gymnast = store.get("gym_gymnasts", gymnast_id)
    entry_ids = tuple(
        int(row["id"]) for row in store.list("gym_entries", where={"gymnast_id": gymnast_id})
    )
    best_total = 0
    if entry_ids:
        ranked = store.list(
            "gym_entries",
            where={"id": entry_ids, "status": "finished"},
            order="total_hundredths",
            descending=True,
            limit=1,
        )
        best_total = int(ranked[0]["total_hundredths"]) if ranked else 0
    return {
        "gymnast": gymnast,
        "entries_finished": store.count(
            "gym_entries", {"gymnast_id": gymnast_id, "status": "finished"}
        ),
        "best_total_hundredths": best_total,
        "routines": store.count("gym_routines", {"entry_id": entry_ids, "status": "recorded"})
        if entry_ids
        else 0,
        "routine_points_hundredths": store.sum_field(
            "gym_routines", "score_hundredths", {"entry_id": entry_ids, "status": "recorded"}
        )
        if entry_ids
        else 0,
        "fees_cents": store.sum_field(
            "gym_entries",
            "fee_cents",
            {"gymnast_id": gymnast_id, "status": ("entered", "finished")},
        ),
    }


def team_position(store: Store, meet_id: int, team_id: int) -> Record:
    """A team's counting total in one meet, best entries in SQL.

    Only the counting entries are loaded, ordered by total in
    the database; the rest of the register stays where it is.
    """
    team = store.get("gym_teams", team_id)
    counting = store.list(
        "gym_entries",
        where={"meet_id": meet_id, "team_id": team_id, "status": "finished"},
        order="total_hundredths",
        descending=True,
        limit=domain.TEAM_COUNTING_ENTRIES,
    )
    totals = tuple(int(row["total_hundredths"]) for row in counting)
    return {
        "team": team,
        "meet_id": meet_id,
        "entries_finished": store.count(
            "gym_entries", {"meet_id": meet_id, "team_id": team_id, "status": "finished"}
        ),
        "counting_totals_hundredths": list(totals),
        "team_total_hundredths": domain.team_total_hundredths(totals),
    }


def meet_position(store: Store, meet_id: int) -> Record:
    """One meet's entries, routines, totals, and fees, in SQL."""
    meet = store.get("gym_meets", meet_id)
    entry_ids = tuple(
        int(row["id"]) for row in store.list("gym_entries", where={"meet_id": meet_id})
    )
    return {
        "meet": meet,
        "entries": store.count("gym_entries", {"meet_id": meet_id}),
        "entries_finished": store.count("gym_entries", {"meet_id": meet_id, "status": "finished"}),
        "routines": store.count("gym_routines", {"entry_id": entry_ids, "status": "recorded"})
        if entry_ids
        else 0,
        "totals_hundredths": store.sum_field(
            "gym_entries", "total_hundredths", {"meet_id": meet_id, "status": "finished"}
        ),
        "fees_cents": store.sum_field(
            "gym_entries",
            "fee_cents",
            {"meet_id": meet_id, "status": ("entered", "finished")},
        ),
    }


def gymnastics_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Apparatus, gymnasts, meets, entries, and routines in a window."""
    window = store.window(start, end)
    return {
        "apparatus_by_kind": store.group_counts(
            "gym_apparatus", "apparatus_kind", choices=domain.APPARATUS
        ),
        "gymnasts_by_level": store.group_counts("gym_gymnasts", "level", choices=domain.LEVELS),
        "meets": window.count("gym_meets", "starts_at"),
        "meets_by_status": store.group_counts("gym_meets", "status", choices=domain.MEET_STATUSES),
        "entries_finished": store.count("gym_entries", {"status": "finished"}),
        "routines": window.count("gym_routines", "performed_at"),
        "routine_points_hundredths": store.sum_field(
            "gym_routines", "score_hundredths", {"status": "recorded"}
        ),
        "fees_cents": store.sum_field(
            "gym_entries", "fee_cents", {"status": ("entered", "finished")}
        ),
        "member_kinds": list(domain.MEMBER_KINDS),
    }


def apparatus_position(store: Store, apparatus: str) -> Record:
    """One apparatus: routines, points, average, and best, in SQL."""
    if apparatus not in domain.APPARATUS:
        raise ValidationError(f"apparatus must be one of {', '.join(domain.APPARATUS)}")
    where = {"apparatus": apparatus, "status": "recorded"}
    routines = store.count("gym_routines", where)
    points = store.sum_field("gym_routines", "score_hundredths", where)
    ranked = store.list(
        "gym_routines", where=where, order="score_hundredths", descending=True, limit=1
    )
    return {
        "apparatus": apparatus,
        "apparatus_in_service": store.count(
            "gym_apparatus", {"apparatus_kind": apparatus, "status": "in_service"}
        ),
        "routines": routines,
        "points_hundredths": points,
        "average_hundredths": points // routines if routines else 0,
        "best_hundredths": int(ranked[0]["score_hundredths"]) if ranked else 0,
    }


def medal_table(store: Store, meet_id: int) -> Record:
    """Finished entries ranked by total, medal band by level.

    Only the top ten finished entries are loaded, ordered in
    SQL; each band is derived from the gymnast's registered
    level rather than stored where it could drift.
    """
    meet = store.get("gym_meets", meet_id)
    ranked = store.list(
        "gym_entries",
        where={"meet_id": meet_id, "status": "finished"},
        order="total_hundredths",
        descending=True,
        limit=10,
    )
    rows: list[Record] = []
    for place, entry in enumerate(ranked, start=1):
        gymnast = store.get("gym_gymnasts", int(entry["gymnast_id"]))
        rows.append(
            {
                "place": place,
                "gymnast_code": gymnast["code"],
                "level": gymnast["level"],
                "total_hundredths": int(entry["total_hundredths"]),
                "medal": domain.medal_band(str(gymnast["level"]), int(entry["total_hundredths"])),
            }
        )
    return {"meet": meet, "medal_table": rows}


def entry_position(store: Store, entry_id: int) -> Record:
    """One entry: routines done, apparatus left, and running total.

    The remaining apparatus are the declared four minus the
    recorded set, so a desk can call the next rotation without
    loading the whole routines register.
    """
    entry = store.get("gym_entries", entry_id)
    recorded = store.list(
        "gym_routines", where={"entry_id": entry_id, "status": "recorded"}, order="id"
    )
    done = [str(row["apparatus"]) for row in recorded]
    return {
        "entry": entry,
        "routines_recorded": len(recorded),
        "apparatus_done": done,
        "apparatus_remaining": [kind for kind in domain.APPARATUS if kind not in done],
        "running_total_hundredths": store.sum_field(
            "gym_routines",
            "score_hundredths",
            {"entry_id": entry_id, "status": "recorded"},
        ),
        "penalties_hundredths": store.sum_field(
            "gym_routines",
            "penalty_hundredths",
            {"entry_id": entry_id, "status": "recorded"},
        ),
    }
