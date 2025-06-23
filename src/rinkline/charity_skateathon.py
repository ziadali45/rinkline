"""Charity skateathons: sponsored laps with capped pledges.

Rules unique to this slice:
- An event is one explicit window on one sheet label with a lap
  length in whole metres and a fundraising target in exact cents.
  The window must hold at least one full hour of skating and at
  most twelve, because lap counters work shifts, not marathons
  without end.
- A skater pledges a lap count before the start. Verified laps
  are recorded when they finish and may pass the pledge by at
  most half again: sponsors budgeted around the pledge, and the
  cap below is the second lock on what they can owe.
- A sponsor pledges per lap with a hard cap in cents. What they
  owe is the smaller of per-lap times verified laps and the cap,
  computed here and nowhere else, so the collection desk and the
  summary cannot disagree by a cent. A skater may not sponsor
  themselves; charity begins at home, but not on this ledger.
- Gift aid is a basis-point uplift on the amount owed, claimed
  only on pledges where the sponsor declared it, floored to the
  cent so the claim never rounds in the rink's favour.
- Collections are recorded against a pledge and may not pass the
  amount owed: overpayment is refused rather than banked, and a
  pledge is settled exactly when collections reach what is owed.
  Waiving a pledge is a manager decision with the row kept.
- Completing an event needs its window over and every skater
  finished or withdrawn, so nobody is still circling the ice
  while the total is announced.
- Sponsor and skater emails are sensitive: pledge lists, skater
  positions, and the summary need a manager; the event list and
  catalogue stay viewer-safe.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, flag, ref, spec, stamp, status, text
from rinkline.store_spec import recorded_spec, specs_of

MIN_EVENT_MINUTES = 60
MAX_EVENT_MINUTES = 720
MIN_LAP_METRES = 50
MAX_LAP_METRES = 400
MAX_PLEDGED_LAPS = 500
OVER_PLEDGE_BASIS_POINTS = 5_000
DEFAULT_GIFT_AID_BASIS_POINTS = 2_500
MAX_GIFT_AID_BASIS_POINTS = 5_000
EVENT_STATUSES = ("planned", "open", "completed", "cancelled")
SKATER_STATUSES = ("registered", "skating", "finished", "withdrawn")
PLEDGE_STATUSES = ("pledged", "settled", "waived")


def pledge_due_cents(per_lap_cents: int, verified_laps: int, cap_cents: int) -> int:
    """What a sponsor owes: per-lap times laps, stopped at the cap."""
    if per_lap_cents <= 0:
        raise ValidationError("per_lap_cents must be positive")
    if cap_cents < per_lap_cents:
        raise ValidationError("cap_cents cannot sit below one lap of sponsorship")
    if verified_laps < 0:
        raise ValidationError("verified_laps cannot be negative")
    return min(cap_cents, per_lap_cents * verified_laps)


def gift_aid_cents(due_cents: int, basis_points: int, declared: bool) -> int:
    """The tax uplift on an owed amount, floored, only if declared."""
    if due_cents < 0:
        raise ValidationError("due_cents cannot be negative")
    if not 0 <= basis_points <= MAX_GIFT_AID_BASIS_POINTS:
        raise ValidationError(f"gift aid basis points must be 0-{MAX_GIFT_AID_BASIS_POINTS}")
    if not declared:
        return 0
    return due_cents * basis_points // 10_000


def verified_ceiling(pledged_laps: int) -> int:
    """Most laps that count: the pledge plus half again, rounded up."""
    if pledged_laps <= 0:
        raise ValidationError("pledged_laps must be positive")
    return pledged_laps + -(-pledged_laps * OVER_PLEDGE_BASIS_POINTS // 10_000)


def distance_metres(verified_laps: int, lap_metres: int) -> int:
    """Exact metres skated, for the announcement nobody argues with."""
    if verified_laps < 0 or lap_metres <= 0:
        raise ValidationError("laps cannot be negative and lap_metres must be positive")
    return verified_laps * lap_metres


def _check_event(_store: Store, values: Record) -> None:
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    minutes = (ends - starts).total_seconds() / 60
    if minutes < MIN_EVENT_MINUTES:
        raise ValidationError(f"a skateathon runs at least {MIN_EVENT_MINUTES} minutes")
    if minutes > MAX_EVENT_MINUTES:
        raise ValidationError(f"a skateathon runs at most {MAX_EVENT_MINUTES} minutes")


def _check_skater(store: Store, values: Record) -> None:
    event = store.get("skateathons", int(values["event_id"]))
    if event["status"] in ("completed", "cancelled"):
        raise ConflictError(f"skateathon {event['name']!r} is {event['status']}")
    for other in store.list("skateathon_skaters", where={"event_id": event["id"]}):
        same = str(other["skater_email"]).lower() == str(values["skater_email"]).lower()
        if same and other["id"] != values.get("id") and other["status"] != "withdrawn":
            raise ConflictError(f"{values['skater_email']} is already skating this event")


def _check_pledge(store: Store, values: Record) -> None:
    skater = store.get("skateathon_skaters", int(values["skater_id"]))
    if skater["status"] == "withdrawn":
        raise ConflictError(f"{skater['skater_name']!r} has withdrawn; pledges are closed")
    if str(skater["skater_email"]).lower() == str(values["sponsor_email"]).lower():
        raise ValidationError("a skater cannot sponsor their own laps")
    pledge_due_cents(int(values["per_lap_cents"]), 1, int(values["cap_cents"]))


EVENT_SPEC = spec(
    "skateathons",
    name=text(max_length=100),
    charity_name=text(max_length=100),
    sheet_label=text(max_length=60),
    starts_at=stamp(),
    ends_at=stamp(),
    lap_metres=count(minimum=MIN_LAP_METRES, maximum=MAX_LAP_METRES),
    target_cents=count(minimum=1, maximum=100_000_000),
    gift_aid_basis_points=count(
        maximum=MAX_GIFT_AID_BASIS_POINTS, default=DEFAULT_GIFT_AID_BASIS_POINTS
    ),
    status=status("planned", EVENT_STATUSES),
    transitions={"planned": ("open", "cancelled"), "open": ("completed", "cancelled")},
    validate=_check_event,
)

SKATER_SPEC = spec(
    "skateathon_skaters",
    event_id=ref(),
    skater_name=text(max_length=80),
    skater_email=email(),
    pledged_laps=count(minimum=1, maximum=MAX_PLEDGED_LAPS),
    verified_laps=count(maximum=MAX_PLEDGED_LAPS * 2, default=0),
    finished_at=stamp(required=False),
    status=status("registered", SKATER_STATUSES),
    transitions={
        "registered": ("skating", "withdrawn"),
        "skating": ("finished", "withdrawn"),
    },
    validate=_check_skater,
)

PLEDGE_SPEC = spec(
    "skateathon_pledges",
    skater_id=ref(),
    sponsor_name=text(max_length=80),
    sponsor_email=email(),
    per_lap_cents=count(minimum=1, maximum=1_000_000),
    cap_cents=count(minimum=1, maximum=10_000_000),
    gift_aid_declared=flag(),
    pledged_at=stamp(),
    status=status("pledged", PLEDGE_STATUSES),
    transitions={"pledged": ("settled", "waived")},
    validate=_check_pledge,
)

COLLECTION_SPEC = recorded_spec(
    "skateathon_collections",
    pledge_id=ref(),
    amount_cents=count(minimum=1, maximum=10_000_000),
    collected_at=stamp(),
    method=text(choices=("card", "transfer", "cash")),
    operator_name=text(max_length=80),
)

SPECS = specs_of(EVENT_SPEC, SKATER_SPEC, PLEDGE_SPEC, COLLECTION_SPEC)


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


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    min_event_minutes=MIN_EVENT_MINUTES,
    max_event_minutes=MAX_EVENT_MINUTES,
    lap_metres_range=(MIN_LAP_METRES, MAX_LAP_METRES),
    over_pledge_basis_points=OVER_PLEDGE_BASIS_POINTS,
    default_gift_aid_basis_points=DEFAULT_GIFT_AID_BASIS_POINTS,
)
list_events = commands.lister("skateathons", order="starts_at", filters=("status",))
create = commands.delegate(
    create_event,
    "name",
    "charity_name",
    "sheet_label",
    "starts_at",
    "ends_at",
    "lap_metres:int",
    "target_cents:int",
)
open_event = commands.transitioner("skateathons", "open")
cancel_event = commands.transitioner("skateathons", "cancelled")
complete = commands.delegate(complete_event, "id:int", "at")
register = commands.delegate(
    register_skater, "event_id:int", "skater_name", "skater_email", "pledged_laps:int"
)
start_skater = commands.transitioner("skateathon_skaters", "skating")
withdraw_skater = commands.transitioner("skateathon_skaters", "withdrawn")
finish = commands.delegate(finish_skater, "id:int", "verified_laps:int", "at")
pledge = commands.delegate(
    add_pledge,
    "skater_id:int",
    "sponsor_name",
    "sponsor_email",
    "per_lap_cents:int",
    "cap_cents:int",
    "gift_aid_declared:flag",
    "pledged_at",
)
list_pledges = commands.lister(
    "skateathon_pledges", order="pledged_at", filters=("status",), int_filters=("skater_id",)
)
position = commands.delegate(pledge_position, "id:int")
collect = commands.delegate(
    collect_pledge, "id:int", "amount_cents:int", "collected_at", "method", "@actor"
)
waive = commands.transitioner("skateathon_pledges", "waived")
summary = commands.delegate(skateathon_summary, "window")

COMMANDS = commands.registry(
    "skateathon",
    ("catalogue", "Skateathon window and pledge rules.", catalogue),
    ("events", "Charity skateathon events.", list_events),
    ("create", "Plan a charity skateathon (manager).", create),
    ("open", "Open a planned skateathon (manager).", open_event),
    ("cancel", "Cancel a skateathon (manager).", cancel_event),
    ("complete", "Complete a finished skateathon (manager).", complete),
    ("register", "Register a skater with a lap pledge.", register),
    ("start-skater", "Send a registered skater onto the ice.", start_skater),
    ("withdraw-skater", "Withdraw a skater.", withdraw_skater),
    ("finish-skater", "Verify a finisher's laps (manager).", finish),
    ("pledge", "Pledge per lap up to a cap.", pledge),
    ("pledges", "Sponsor pledges (manager).", list_pledges),
    ("position", "One pledge's position (manager).", position),
    ("collect", "Collect against a pledge (manager).", collect),
    ("waive", "Waive a pledge (manager).", waive),
    ("summary", "Skateathon summary (manager).", summary),
)
