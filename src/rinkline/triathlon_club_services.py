"""Service layer for triathlon_club: transactional domain logic.

Classes, wetsuit lines, fees, and specs live in
``triathlon_club_domain``; this module keeps entries, splits,
penalties, and results, with wave capacity counted in SQL
inside the entry transaction.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store
from rinkline.triathlon_club_domain import (
    AGE_GROUPS,
    CLASS_METRES,
    DISTANCE_CLASSES,
    LEGS,
    age_group,
    entry_fee_cents,
    finish_clock,
    pace_seconds_per_km,
    penalty_seconds,
    wave_for_swim,
    wetsuit_verdict,
    withdrawal_refund_cents,
)


def add_race(
    store: Store,
    code: str,
    name: str,
    distance_class: str,
    starts_at: str,
    wave_capacity: int,
    water_temp_tenths_c: int,
) -> Record:
    """Plan a race; leg distances come from its class, not typing."""
    parse_ts(starts_at, "starts_at")
    if distance_class not in CLASS_METRES:
        raise ValidationError(f"distance_class must be one of {', '.join(DISTANCE_CLASSES)}")
    swim_m, bike_m, run_m = CLASS_METRES[distance_class]
    row = store.add(
        "triathlon_races",
        code=code,
        name=name,
        distance_class=distance_class,
        starts_at=starts_at,
        swim_m=swim_m,
        bike_m=bike_m,
        run_m=run_m,
        wave_capacity=wave_capacity,
        water_temp_tenths_c=water_temp_tenths_c,
    )
    row["wetsuit"] = wetsuit_verdict(water_temp_tenths_c)
    return row


def enter_race(
    store: Store,
    race_id: int,
    athlete_name: str,
    birth_year: int,
    predicted_swim_seconds: int,
) -> Record:
    """Enter an athlete; wave, age group, and fee are all derived."""
    with store.transaction():
        race = store.get("triathlon_races", race_id)
        group = age_group(birth_year, parse_ts(str(race["starts_at"])).year)
        wave = wave_for_swim(predicted_swim_seconds, int(race["swim_m"]))
        in_wave = store.count(
            "triathlon_entries",
            {"race_id": race_id, "wave": wave, "status": ("entered", "finished")},
        )
        if in_wave >= int(race["wave_capacity"]):
            raise ConflictError(f"wave {wave} of {race['code']} is full")
        row = store.add(
            "triathlon_entries",
            race_id=race_id,
            athlete_name=athlete_name,
            age_group=group,
            wave=wave,
            fee_cents=entry_fee_cents(str(race["distance_class"]), group),
        )
    row["wave_places_left"] = int(race["wave_capacity"]) - in_wave - 1
    return row


def withdraw_entry(store: Store, entry_id: int, withdrawn_at: str) -> Record:
    """Withdraw an entry for its notice-ladder refund."""
    parse_ts(withdrawn_at, "withdrawn_at")
    with store.transaction():
        entry = store.get("triathlon_entries", entry_id)
        if entry["status"] != "entered":
            raise ConflictError(f"entry #{entry_id} is {entry['status']}")
        race = store.get("triathlon_races", int(entry["race_id"]))
        refund = withdrawal_refund_cents(
            int(entry["fee_cents"]), str(race["starts_at"]), withdrawn_at
        )
        return store.transition(
            "triathlon_entries", entry_id, "withdrawn", {"refund_cents": refund}
        )


def record_split(store: Store, entry_id: int, leg: str, seconds: int, recorded_at: str) -> Record:
    """Record one leg split in race order, pace checked on entry."""
    parse_ts(recorded_at, "recorded_at")
    with store.transaction():
        entry = store.get("triathlon_entries", entry_id)
        if entry["status"] != "entered":
            raise ConflictError(f"entry #{entry_id} is {entry['status']}")
        race = store.get("triathlon_races", int(entry["race_id"]))
        row = store.add(
            "triathlon_splits",
            entry_id=entry_id,
            leg=leg,
            seconds=seconds,
            recorded_at=recorded_at,
        )
        if leg in ("swim", "bike", "run"):
            row["pace_seconds_per_km"] = pace_seconds_per_km(
                leg, seconds, str(race["distance_class"])
            )
    return row


def issue_penalty(
    store: Store, entry_id: int, kind: str, official_name: str, issued_at: str
) -> Record:
    """Issue a penalty; its seconds come from the kind, not typing."""
    parse_ts(issued_at, "issued_at")
    with store.transaction():
        entry = store.get("triathlon_entries", entry_id)
        if entry["status"] not in ("entered", "finished"):
            raise ConflictError(f"entry #{entry_id} is {entry['status']}")
        return store.add(
            "triathlon_penalties",
            entry_id=entry_id,
            kind=kind,
            seconds=penalty_seconds(kind),
            official_name=official_name,
            issued_at=issued_at,
        )


def finish_entry(store: Store, entry_id: int) -> Record:
    """Finish an entry once all five legs are on the mats."""
    with store.transaction():
        entry = store.get("triathlon_entries", entry_id)
        if entry["status"] != "entered":
            raise ConflictError(f"entry #{entry_id} is {entry['status']}")
        legs = store.count(
            "triathlon_splits",
            {"entry_id": entry_id, "leg": LEGS, "status": "recorded"},
        )
        if legs != len(LEGS):
            raise ConflictError(f"entry #{entry_id} has {legs} of {len(LEGS)} legs recorded")
        split_seconds = store.sum_field(
            "triathlon_splits", "seconds", {"entry_id": entry_id, "status": "recorded"}
        )
        penalty = store.sum_field(
            "triathlon_penalties",
            "seconds",
            {"entry_id": entry_id, "status": ("issued", "served")},
        )
        row = store.transition(
            "triathlon_entries",
            entry_id,
            "finished",
            {"total_seconds": split_seconds + penalty},
        )
    row["split_seconds"] = split_seconds
    row["penalty_seconds"] = penalty
    return row


def race_results(store: Store, race_id: int) -> list[Record]:
    """Finished athletes fastest first, totals already settled."""
    race = store.get("triathlon_races", race_id)
    rows = store.list(
        "triathlon_entries",
        where={"race_id": race_id, "status": "finished"},
        order="total_seconds",
    )
    group_ranks: dict[str, int] = {}
    for place, row in enumerate(rows, start=1):
        row["place"] = place
        group = str(row["age_group"])
        group_ranks[group] = group_ranks.get(group, 0) + 1
        row["age_group_place"] = group_ranks[group]
        row["race_code"] = race["code"]
    return rows


def race_position(store: Store, race_id: int) -> Record:
    """One race's standing: waves, fees, and the wetsuit verdict."""
    race = store.get("triathlon_races", race_id)
    return {
        "race": race,
        "wetsuit": wetsuit_verdict(int(race["water_temp_tenths_c"])),
        "entered": store.count("triathlon_entries", {"race_id": race_id, "status": "entered"}),
        "finished": store.count("triathlon_entries", {"race_id": race_id, "status": "finished"}),
        "fees_cents": store.sum_field(
            "triathlon_entries",
            "fee_cents",
            {"race_id": race_id, "status": ("entered", "finished")},
        ),
        "refunds_cents": store.sum_field(
            "triathlon_entries",
            "refund_cents",
            {"race_id": race_id, "status": "withdrawn"},
        ),
        "entries_by_age_group": store.group_counts(
            "triathlon_entries",
            "age_group",
            {"race_id": race_id},
            choices=AGE_GROUPS,
        ),
    }


def triathlon_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Races, entries, fees, and penalties in an explicit window."""
    window = store.window(start, end)
    if end <= start:
        raise ValidationError("summary window end must sit after its start")
    return {
        "races_by_class": store.group_counts(
            "triathlon_races", "distance_class", choices=DISTANCE_CLASSES
        ),
        "races": window.count("triathlon_races", "starts_at"),
        "finishers": store.count("triathlon_entries", {"status": "finished"}),
        "fees_cents": store.sum_field(
            "triathlon_entries", "fee_cents", {"status": ("entered", "finished")}
        ),
        "penalties_issued": window.count("triathlon_penalties", "issued_at"),
        "penalty_seconds": window.total(
            "triathlon_penalties", "seconds", "issued_at", status=("issued", "served")
        ),
        "splits_recorded": window.count("triathlon_splits", "recorded_at"),
    }


def entry_position(store: Store, entry_id: int) -> Record:
    """One entry's splits, penalties, and clock, summed in SQL."""
    entry = store.get("triathlon_entries", entry_id)
    splits = store.list(
        "triathlon_splits",
        where={"entry_id": entry_id, "status": "recorded"},
        order="id",
    )
    penalty = store.sum_field(
        "triathlon_penalties",
        "seconds",
        {"entry_id": entry_id, "status": ("issued", "served")},
    )
    total = int(entry["total_seconds"])
    return {
        "entry": entry,
        "legs_recorded": len(splits),
        "splits": {str(row["leg"]): int(row["seconds"]) for row in splits},
        "penalty_seconds": penalty,
        "finish_clock": finish_clock(total) if total else None,
    }
