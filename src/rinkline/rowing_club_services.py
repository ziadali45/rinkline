"""Service layer for rowing_club: transactional domain logic.

Classes, hull minima, river lines, fees, and specs live in
``rowing_club_domain``; this module keeps boats, outings,
crew seats, erg tests, and the launch gate that a boat only
leaves the raft with every seat filled, counted in SQL
inside the launch transaction.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.rowing_club_domain import (
    BOAT_CLASSES,
    COXED_CLASSES,
    CREW_KINDS,
    ballast_grams,
    cancellation_refund_cents,
    crew_average_grams,
    erg_split_seconds,
    outing_fee_cents,
    river_verdict,
    seats_for,
)
from rinkline.store import Record, Store


def add_boat(
    store: Store,
    code: str,
    name: str,
    boat_class: str,
    weight_grams: int,
    span_mm: int,
) -> Record:
    """Register a boat; seats and ballast derive from its class."""
    return store.add(
        "rowing_boats",
        code=code,
        name=name,
        boat_class=boat_class,
        seats=seats_for(boat_class),
        weight_grams=weight_grams,
        ballast_grams=ballast_grams(boat_class, weight_grams),
        span_mm=span_mm,
    )


def plan_outing(
    store: Store,
    boat_id: int,
    starts_at: str,
    ends_at: str,
    crew_kind: str,
    member_kind: str,
    flow_cm_s: int,
    wind_kmh: int,
) -> Record:
    """Plan an outing; fee and river verdict settle before launch."""
    begin = parse_ts(starts_at, "starts_at")
    finish = parse_ts(ends_at, "ends_at")
    minutes = int((finish - begin).total_seconds()) // 60
    with store.transaction():
        boat = store.get("rowing_boats", boat_id)
        row = store.add(
            "rowing_outings",
            boat_id=boat_id,
            starts_at=starts_at,
            ends_at=ends_at,
            crew_kind=crew_kind,
            member_kind=member_kind,
            flow_cm_s=flow_cm_s,
            wind_kmh=wind_kmh,
            fee_cents=outing_fee_cents(str(boat["boat_class"]), member_kind, minutes),
        )
    row["river"] = river_verdict(flow_cm_s, wind_kmh)
    row["minutes"] = minutes
    return row


def assign_seat(
    store: Store,
    outing_id: int,
    seat_number: int,
    rower_name: str,
    role: str,
    weight_grams: int,
) -> Record:
    """Fill one seat; the spec refuses a second body in it."""
    with store.transaction():
        row = store.add(
            "rowing_crew",
            outing_id=outing_id,
            seat_number=seat_number,
            rower_name=rower_name,
            role=role,
            weight_grams=weight_grams,
        )
        filled = store.count(
            "rowing_crew", {"outing_id": outing_id, "role": "rower", "status": "assigned"}
        )
    row["rower_seats_filled"] = filled
    return row


def launch_outing(store: Store, outing_id: int) -> Record:
    """Launch only with every rowing seat and any cox aboard."""
    with store.transaction():
        outing = store.get("rowing_outings", outing_id)
        if outing["status"] != "planned":
            raise ConflictError(f"outing #{outing_id} is {outing['status']}")
        boat = store.get("rowing_boats", int(outing["boat_id"]))
        rowers = store.count(
            "rowing_crew", {"outing_id": outing_id, "role": "rower", "status": "assigned"}
        )
        if rowers != int(boat["seats"]):
            raise ConflictError(f"{boat['code']} needs {boat['seats']} rowers, has {rowers} aboard")
        if boat["boat_class"] in COXED_CLASSES:
            coxes = store.count(
                "rowing_crew", {"outing_id": outing_id, "role": "cox", "status": "assigned"}
            )
            if coxes != 1:
                raise ConflictError(f"{boat['code']} launches with a cox or not at all")
        return store.transition("rowing_outings", outing_id, "launched")


def cancel_outing(store: Store, outing_id: int, cancelled_at: str) -> Record:
    """Cancel a planned outing for its notice-ladder refund."""
    parse_ts(cancelled_at, "cancelled_at")
    with store.transaction():
        outing = store.get("rowing_outings", outing_id)
        if outing["status"] != "planned":
            raise ConflictError(f"outing #{outing_id} already {outing['status']}")
        refund = cancellation_refund_cents(
            int(outing["fee_cents"]), str(outing["starts_at"]), cancelled_at
        )
        return store.transition("rowing_outings", outing_id, "cancelled", {"refund_cents": refund})


def record_erg(
    store: Store, rower_name: str, distance_m: int, seconds: int, tested_at: str
) -> Record:
    """Record an erg piece; its split derives, never typed."""
    parse_ts(tested_at, "tested_at")
    row = store.add(
        "rowing_erg_tests",
        rower_name=rower_name,
        distance_m=distance_m,
        seconds=seconds,
        split_seconds=erg_split_seconds(distance_m, seconds),
        tested_at=tested_at,
    )
    row["projected_2000m_seconds"] = int(row["split_seconds"]) * 4
    return row


def fastest_ergs(store: Store, distance_m: int) -> list[Record]:
    """Recorded erg pieces at one distance, quickest split first."""
    if distance_m < 100:
        raise ValidationError("distance_m must be at least 100")
    rows = store.list(
        "rowing_erg_tests",
        where={"distance_m": distance_m, "status": "recorded"},
        order="split_seconds",
    )
    for place, row in enumerate(rows, start=1):
        row["place"] = place
    return rows


def boat_position(store: Store, boat_id: int) -> Record:
    """One boat's outings and fees, summed in SQL."""
    boat = store.get("rowing_boats", boat_id)
    return {
        "boat": boat,
        "outings_planned": store.count("rowing_outings", {"boat_id": boat_id, "status": "planned"}),
        "outings_completed": store.count(
            "rowing_outings", {"boat_id": boat_id, "status": "completed"}
        ),
        "fees_cents": store.sum_field(
            "rowing_outings",
            "fee_cents",
            {"boat_id": boat_id, "status": ("planned", "launched", "completed")},
        ),
        "refunds_cents": store.sum_field(
            "rowing_outings", "refund_cents", {"boat_id": boat_id, "status": "cancelled"}
        ),
    }


def outing_position(store: Store, outing_id: int) -> Record:
    """One outing's crew sheet and mean rower weight."""
    outing = store.get("rowing_outings", outing_id)
    boat = store.get("rowing_boats", int(outing["boat_id"]))
    crew = store.list(
        "rowing_crew", where={"outing_id": outing_id, "status": "assigned"}, order="seat_number"
    )
    rowers = store.count(
        "rowing_crew", {"outing_id": outing_id, "role": "rower", "status": "assigned"}
    )
    total = store.sum_field(
        "rowing_crew",
        "weight_grams",
        {"outing_id": outing_id, "role": "rower", "status": "assigned"},
    )
    return {
        "outing": outing,
        "boat_code": boat["code"],
        "river": river_verdict(int(outing["flow_cm_s"]), int(outing["wind_kmh"])),
        "crew": crew,
        "seats_filled": rowers,
        "seats_needed": int(boat["seats"]),
        "average_rower_grams": crew_average_grams(total, rowers) if rowers else None,
    }


def rowing_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Boats, outings, fees, and erg pieces in an explicit window."""
    window = store.window(start, end)
    return {
        "boats_by_class": store.group_counts("rowing_boats", "boat_class", choices=BOAT_CLASSES),
        "outings": window.count("rowing_outings", "starts_at"),
        "outings_by_crew": store.group_counts("rowing_outings", "crew_kind", choices=CREW_KINDS),
        "fees_cents": store.sum_field(
            "rowing_outings", "fee_cents", {"status": ("planned", "launched", "completed")}
        ),
        "erg_tests": window.count("rowing_erg_tests", "tested_at"),
        "crew_assigned": store.count("rowing_crew", {"status": "assigned"}),
    }


def erg_personal_best(store: Store, rower_name: str, distance_m: int) -> Record:
    """One rower's quickest recorded erg piece at a distance."""
    if distance_m < 100:
        raise ValidationError("distance_m must be at least 100")
    rows = store.list(
        "rowing_erg_tests",
        where={"rower_name": rower_name, "distance_m": distance_m, "status": "recorded"},
        order="split_seconds",
        limit=1,
    )
    if not rows:
        raise ConflictError(f"{rower_name} has no recorded {distance_m} m erg piece")
    best = rows[0]
    best["pieces_recorded"] = store.count(
        "rowing_erg_tests",
        {"rower_name": rower_name, "distance_m": distance_m, "status": "recorded"},
    )
    return best
