"""Service layer for snowshoe_club: transactional domain logic.

Constants, pure rules, validators, and specs live in
``snowshoe_club_domain``; this module keeps the functions that
read and write through the store, with capacity and condition
checks settled inside the writing transaction.
"""

from __future__ import annotations

from datetime import datetime

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.snowshoe_club_domain import (
    CRUST_KINDS,
    GRADES,
    MEMBER_KINDS,
    condition_verdict,
    deposit_cents,
    estimated_minutes,
    fee_cents,
    leaders_required,
    refund_cents,
)
from rinkline.store import Record, Store
from rinkline.units import basis_points


def add_route(
    store: Store,
    code: str,
    name: str,
    grade: str,
    distance_m: int,
    ascent_m: int,
    max_party: int,
) -> Record:
    """Open a route; its duration estimate is derived, never typed."""
    row = store.add(
        "snowshoe_routes",
        code=code,
        name=name,
        grade=grade,
        distance_m=distance_m,
        ascent_m=ascent_m,
        max_party=max_party,
    )
    row["estimated_minutes"] = estimated_minutes(distance_m, ascent_m, grade)
    row["leaders_for_full_party"] = leaders_required(max_party, grade)
    return row


def report_conditions(
    store: Store,
    route_id: int,
    reported_at: str,
    snow_depth_mm: int,
    crust: str,
    reporter_name: str,
) -> Record:
    """Record snow conditions; thin cover rests an open route.

    The verdict is computed from the route's own grade inside the
    same transaction that stores the report, so a route never
    reads open on a report that already closed it.
    """
    parse_ts(reported_at, "reported_at")
    with store.transaction():
        route = store.get("snowshoe_routes", route_id)
        row = store.add(
            "snowshoe_conditions",
            route_id=route_id,
            reported_at=reported_at,
            snow_depth_mm=snow_depth_mm,
            crust=crust,
            reporter_name=reporter_name,
        )
        verdict = condition_verdict(str(route["grade"]), snow_depth_mm, 0)
        if verdict == "thin" and route["status"] == "open":
            store.transition("snowshoe_routes", route_id, "resting")
            row["route_status"] = "resting"
        else:
            row["route_status"] = route["status"]
        row["verdict"] = verdict
    return row


def plan_outing(
    store: Store,
    route_id: int,
    leader_name: str,
    starts_at: str,
    places: int,
    leaders: int,
    snow_depth_mm: int,
    wind_kmh: int,
) -> Record:
    """Plan an outing on an open route in open conditions."""
    parse_ts(starts_at, "starts_at")
    return store.add(
        "snowshoe_outings",
        route_id=route_id,
        leader_name=leader_name,
        starts_at=starts_at,
        places=places,
        leaders=leaders,
        snow_depth_mm=snow_depth_mm,
        wind_kmh=wind_kmh,
    )


def book_place(
    store: Store,
    outing_id: int,
    member_name: str,
    member_kind: str,
    boot_cm: int,
    booked_at: str,
) -> Record:
    """Book one place; capacity is counted in SQL in the transaction."""
    parse_ts(booked_at, "booked_at")
    with store.transaction():
        outing = store.get("snowshoe_outings", outing_id)
        route = store.get("snowshoe_routes", int(outing["route_id"]))
        taken = store.count(
            "snowshoe_bookings",
            {"outing_id": outing_id, "status": ("booked", "checked_in")},
        )
        if taken >= int(outing["places"]):
            raise ConflictError(f"outing #{outing_id} is full at {outing['places']} places")
        row = store.add(
            "snowshoe_bookings",
            outing_id=outing_id,
            member_name=member_name,
            member_kind=member_kind,
            boot_cm=boot_cm,
            booked_at=booked_at,
            fee_cents=fee_cents(member_kind, str(route["grade"])),
            deposit_cents=deposit_cents(member_kind),
        )
    row["places_left"] = int(outing["places"]) - taken - 1
    return row


def cancel_booking(store: Store, booking_id: int, cancelled_at: str) -> Record:
    """Cancel a booking; the refund follows the notice ladder."""
    parse_ts(cancelled_at, "cancelled_at")
    with store.transaction():
        booking = store.get("snowshoe_bookings", booking_id)
        if booking["status"] != "booked":
            raise ConflictError(f"booking #{booking_id} is {booking['status']}")
        outing = store.get("snowshoe_outings", int(booking["outing_id"]))
        refund = refund_cents(int(booking["fee_cents"]), str(outing["starts_at"]), cancelled_at)
        return store.transition(
            "snowshoe_bookings", booking_id, "cancelled", {"refund_cents": refund}
        )


def complete_outing(store: Store, outing_id: int, completed_at: str) -> Record:
    """Complete an outing once every booking is accounted for.

    A booking still merely ``booked`` at completion time is a
    walker nobody checked in or marked absent; the outing stays
    planned until the leader resolves each one explicitly.
    """
    moment = parse_ts(completed_at, "completed_at")
    with store.transaction():
        outing = store.get("snowshoe_outings", outing_id)
        if outing["status"] != "planned":
            raise ConflictError(f"outing #{outing_id} is {outing['status']}")
        if moment < parse_ts(str(outing["starts_at"])):
            raise ValidationError("completed_at sits before the outing starts")
        unresolved = store.count("snowshoe_bookings", {"outing_id": outing_id, "status": "booked"})
        if unresolved:
            raise ConflictError(f"outing #{outing_id} has {unresolved} unresolved bookings")
        walked = store.count("snowshoe_bookings", {"outing_id": outing_id, "status": "checked_in"})
        row = store.transition("snowshoe_outings", outing_id, "completed")
    row["walked"] = walked
    row["no_shows"] = store.count(
        "snowshoe_bookings", {"outing_id": outing_id, "status": "no_show"}
    )
    return row


def route_position(store: Store, route_id: int) -> Record:
    """One route's standing, aggregated in SQL by bound parameters."""
    route = store.get("snowshoe_routes", route_id)
    outing_ids = [
        int(row["id"]) for row in store.list("snowshoe_outings", where={"route_id": route_id})
    ]
    latest = store.latest(
        "snowshoe_conditions",
        where={"route_id": route_id, "status": "recorded"},
        order="reported_at",
    )
    return {
        "route": route,
        "estimated_minutes": estimated_minutes(
            int(route["distance_m"]), int(route["ascent_m"]), str(route["grade"])
        ),
        "outings_planned": store.count(
            "snowshoe_outings", {"route_id": route_id, "status": "planned"}
        ),
        "outings_completed": store.count(
            "snowshoe_outings", {"route_id": route_id, "status": "completed"}
        ),
        "fees_cents": store.sum_field(
            "snowshoe_bookings",
            "fee_cents",
            {"outing_id": tuple(outing_ids), "status": ("checked_in", "booked")},
        ),
        "deposits_held_cents": store.sum_field(
            "snowshoe_bookings",
            "deposit_cents",
            {"outing_id": tuple(outing_ids), "status": "booked"},
        ),
        "latest_snow_depth_mm": int(latest["snow_depth_mm"]) if latest else None,
        "latest_crust": str(latest["crust"]) if latest else None,
    }


def snowshoe_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Outings, fees, refunds, and fill rate in an explicit window."""
    window = store.window(start, end)
    places = window.total("snowshoe_outings", "places", "starts_at", status="completed")
    walked = window.count("snowshoe_bookings", "booked_at", status="checked_in")
    return {
        "routes_by_grade": store.group_counts("snowshoe_routes", "grade", choices=GRADES),
        "outings": window.count("snowshoe_outings", "starts_at"),
        "bookings": window.count("snowshoe_bookings", "booked_at"),
        "fees_cents": window.total(
            "snowshoe_bookings",
            "fee_cents",
            "booked_at",
            status=("booked", "checked_in"),
        ),
        "refunds_cents": window.total(
            "snowshoe_bookings", "refund_cents", "booked_at", status="cancelled"
        ),
        "conditions_by_crust": window.groups(
            "snowshoe_conditions", "crust", CRUST_KINDS, "reported_at"
        ),
        "fill_basis_points": basis_points(walked, places, "completed places") if places else 0,
        "member_kinds": MEMBER_KINDS,
    }


def cancel_outing(store: Store, outing_id: int, cancelled_at: str) -> Record:
    """Cancel a planned outing, refunding every live booking.

    Each booked walker gets the notice-ladder refund for the
    same explicit cancellation moment, settled in the outing's
    transaction so nobody is left booked on a walk that is off.
    """
    parse_ts(cancelled_at, "cancelled_at")
    with store.transaction():
        outing = store.get("snowshoe_outings", outing_id)
        if outing["status"] != "planned":
            raise ConflictError(f"outing #{outing_id} is {outing['status']}")
        live = store.list("snowshoe_bookings", where={"outing_id": outing_id, "status": "booked"})
        refunds = 0
        for booking in live:
            refund = refund_cents(int(booking["fee_cents"]), str(outing["starts_at"]), cancelled_at)
            refunds += refund
            store.transition(
                "snowshoe_bookings",
                int(booking["id"]),
                "cancelled",
                {"refund_cents": refund},
            )
        row = store.transition("snowshoe_outings", outing_id, "cancelled")
    row["bookings_refunded"] = len(live)
    row["refunds_cents"] = refunds
    return row
