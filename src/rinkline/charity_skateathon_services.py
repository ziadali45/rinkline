"""Service layer for charity_skateathon: transactional logic over ``charity_skateathon_domain``.

Split from ``charity_skateathon`` (charity skateathons: sponsored laps with capped pledges) so the
declarative and transactional half reads separately from the CLI
wiring; ``charity_skateathon`` re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline.charity_skateathon_domain import COLLECTION_SPEC as COLLECTION_SPEC
from rinkline.charity_skateathon_domain import (
    DEFAULT_GIFT_AID_BASIS_POINTS as DEFAULT_GIFT_AID_BASIS_POINTS,
)
from rinkline.charity_skateathon_domain import EVENT_SPEC as EVENT_SPEC
from rinkline.charity_skateathon_domain import EVENT_STATUSES as EVENT_STATUSES
from rinkline.charity_skateathon_domain import MAX_EVENT_MINUTES as MAX_EVENT_MINUTES
from rinkline.charity_skateathon_domain import (
    MAX_GIFT_AID_BASIS_POINTS as MAX_GIFT_AID_BASIS_POINTS,
)
from rinkline.charity_skateathon_domain import MAX_LAP_METRES as MAX_LAP_METRES
from rinkline.charity_skateathon_domain import MAX_PLEDGED_LAPS as MAX_PLEDGED_LAPS
from rinkline.charity_skateathon_domain import MIN_EVENT_MINUTES as MIN_EVENT_MINUTES
from rinkline.charity_skateathon_domain import MIN_LAP_METRES as MIN_LAP_METRES
from rinkline.charity_skateathon_domain import OVER_PLEDGE_BASIS_POINTS as OVER_PLEDGE_BASIS_POINTS
from rinkline.charity_skateathon_domain import PLEDGE_SPEC as PLEDGE_SPEC
from rinkline.charity_skateathon_domain import PLEDGE_STATUSES as PLEDGE_STATUSES
from rinkline.charity_skateathon_domain import SKATER_SPEC as SKATER_SPEC
from rinkline.charity_skateathon_domain import SKATER_STATUSES as SKATER_STATUSES
from rinkline.charity_skateathon_domain import SPECS as SPECS
from rinkline.charity_skateathon_domain import _check_event as _check_event
from rinkline.charity_skateathon_domain import _check_pledge as _check_pledge
from rinkline.charity_skateathon_domain import _check_skater as _check_skater
from rinkline.charity_skateathon_domain import distance_metres as distance_metres
from rinkline.charity_skateathon_domain import gift_aid_cents as gift_aid_cents
from rinkline.charity_skateathon_domain import pledge_due_cents as pledge_due_cents
from rinkline.charity_skateathon_domain import verified_ceiling as verified_ceiling
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store


def create_event(
    store: Store,
    name: str,
    charity_name: str,
    sheet_label: str,
    starts_at: str,
    ends_at: str,
    lap_metres: int,
    target_cents: int,
) -> Record:
    """Plan an event; the spec hook pins the window length."""
    return store.add(
        "skateathons",
        name=name,
        charity_name=charity_name,
        sheet_label=sheet_label,
        starts_at=starts_at,
        ends_at=ends_at,
        lap_metres=lap_metres,
        target_cents=target_cents,
    )


def register_skater(
    store: Store, event_id: int, skater_name: str, skater_email: str, pledged_laps: int
) -> Record:
    """Register a skater against a live event with a lap pledge."""
    store.get_in("skateathons", event_id, ("planned", "open"), "skateathon")
    return store.add(
        "skateathon_skaters",
        event_id=event_id,
        skater_name=skater_name,
        skater_email=skater_email,
        pledged_laps=pledged_laps,
    )


def add_pledge(
    store: Store,
    skater_id: int,
    sponsor_name: str,
    sponsor_email: str,
    per_lap_cents: int,
    cap_cents: int,
    gift_aid_declared: bool,
    pledged_at: str,
) -> Record:
    """Record a capped per-lap pledge; self-sponsorship is refused."""
    parse_ts(pledged_at, "pledged_at")
    return store.add(
        "skateathon_pledges",
        skater_id=skater_id,
        sponsor_name=sponsor_name,
        sponsor_email=sponsor_email,
        per_lap_cents=per_lap_cents,
        cap_cents=cap_cents,
        gift_aid_declared=gift_aid_declared,
        pledged_at=pledged_at,
    )


def finish_skater(store: Store, skater_id: int, verified_laps: int, at: str) -> Record:
    """Verify a finisher's laps, bounded by the over-pledge ceiling."""
    skater = store.get_in("skateathon_skaters", skater_id, ("skating",), "skater")
    ceiling = verified_ceiling(int(skater["pledged_laps"]))
    if verified_laps > ceiling:
        raise ValidationError(
            f"{verified_laps} laps passes the {ceiling} ceiling on a "
            f"{skater['pledged_laps']}-lap pledge"
        )
    event = store.get("skateathons", int(skater["event_id"]))
    finished = parse_ts(at, "at")
    if finished > parse_ts(str(event["ends_at"]), "ends_at") + timedelta(hours=1):
        raise ValidationError("laps cannot be verified more than an hour after the event")
    return store.transition(
        "skateathon_skaters",
        skater_id,
        "finished",
        {"verified_laps": verified_laps, "finished_at": at},
    )


def pledge_position(store: Store, pledge_id: int) -> Record:
    """One pledge: owed, gift aid, collected, and still outstanding."""
    pledge = store.get("skateathon_pledges", pledge_id)
    skater = store.get("skateathon_skaters", int(pledge["skater_id"]))
    event = store.get("skateathons", int(skater["event_id"]))
    due = pledge_due_cents(
        int(pledge["per_lap_cents"]), int(skater["verified_laps"]), int(pledge["cap_cents"])
    )
    collected = store.sum_field(
        "skateathon_collections", "amount_cents", {"pledge_id": pledge_id, "status": "recorded"}
    )
    return {
        "pledge_id": pledge_id,
        "status": pledge["status"],
        "skater_name": skater["skater_name"],
        "verified_laps": skater["verified_laps"],
        "due_cents": due,
        "gift_aid_cents": gift_aid_cents(
            due, int(event["gift_aid_basis_points"]), bool(pledge["gift_aid_declared"])
        ),
        "collected_cents": collected,
        "outstanding_cents": due - collected if pledge["status"] == "pledged" else 0,
        "capped": int(pledge["per_lap_cents"]) * int(skater["verified_laps"])
        > int(pledge["cap_cents"]),
    }


def collect_pledge(
    store: Store, pledge_id: int, amount_cents: int, collected_at: str, method: str, operator: str
) -> Record:
    """Collect against a pledge; settled exactly at the amount owed."""
    store.get_in("skateathon_pledges", pledge_id, ("pledged",), "pledge")
    position = pledge_position(store, pledge_id)
    if int(position["due_cents"]) == 0:
        raise ConflictError("nothing is owed until the skater's laps are verified")
    if amount_cents > int(position["outstanding_cents"]):
        raise ValidationError(
            f"collection passes the {position['outstanding_cents']} cents outstanding"
        )
    row = store.add(
        "skateathon_collections",
        pledge_id=pledge_id,
        amount_cents=amount_cents,
        collected_at=collected_at,
        method=method,
        operator_name=operator,
    )
    if amount_cents == int(position["outstanding_cents"]):
        store.transition("skateathon_pledges", pledge_id, "settled")
    return row


def complete_event(store: Store, event_id: int, at: str) -> Record:
    """Complete an event once its window and its skaters are done."""
    event = store.get_in("skateathons", event_id, ("open",), "skateathon")
    if parse_ts(at, "at") < parse_ts(str(event["ends_at"]), "ends_at"):
        raise ConflictError(f"skateathon runs until {event['ends_at']}")
    still_out = [
        row["skater_name"]
        for row in store.list("skateathon_skaters", where={"event_id": event_id})
        if row["status"] in ("registered", "skating")
    ]
    if still_out:
        raise ConflictError(f"skaters still on the ice: {', '.join(map(str, still_out))}")
    return store.transition("skateathons", event_id, "completed")


def skateathon_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Events, laps, money owed and collected over a window."""
    w = store.window(start, end)
    events = w.rows("skateathons", "starts_at")
    pledges = w.rows("skateathon_pledges", "pledged_at")
    due = 0
    aid = 0
    for pledge in pledges:
        if pledge["status"] == "waived":
            continue
        position = pledge_position(store, int(pledge["id"]))
        due += int(position["due_cents"])
        aid += int(position["gift_aid_cents"])
    return {
        "events": len(events),
        "events_by_status": w.groups("skateathons", "status", EVENT_STATUSES),
        "skaters": w.count("skateathon_skaters", "created_at"),
        "verified_laps": sum(
            int(row["verified_laps"])
            for row in store.list("skateathon_skaters", where={"status": "finished"})
        ),
        "target_cents": sum(int(row["target_cents"]) for row in events),
        "pledged_due_cents": due,
        "gift_aid_cents": aid,
        "collected_cents": w.total("skateathon_collections", "amount_cents", "collected_at"),
        "pledges_settled": w.count("skateathon_pledges", "pledged_at", status="settled"),
        "pledges_waived": w.count("skateathon_pledges", "pledged_at", status="waived"),
    }
