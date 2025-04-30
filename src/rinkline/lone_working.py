"""Lone working: night plant checks with a human safety net.

Rules unique to this slice:
- A lone shift states its worker, area, start, planned end,
  and check-in interval in exact minutes. Check-ins are due
  every interval; a check-in more than 15 minutes late is
  recorded late, and the escalation list names every shift
  whose next check-in is overdue at a stated ``--at``.
- A shift cannot be closed with an unacknowledged escalation:
  the escalation must be acknowledged by a named supervisor
  first, in its own transaction, so a missed check-in is never
  tidied away by closing the shift over it.
- Plant-room lone work needs a second named contact on call;
  a shift for the ammonia plant or roof without one is refused
  at planning, not discovered at 3 a.m.
- Worker names are sensitive: the register is manager-only
  past the catalogue, and every date is explicit.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, minutes_between, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, ref, spec, stamp, status, text
from rinkline.store_spec import recorded_spec, specs_of

LONE_AREAS = ("plant_room", "ammonia_plant", "roof", "ice_hall", "car_park", "offices")
SECOND_CONTACT_AREAS = ("ammonia_plant", "roof")
LATE_GRACE_MINUTES = 15
MIN_INTERVAL_MINUTES = 15
MAX_INTERVAL_MINUTES = 240


def checkins_due(starts_at: str, ends_at: str, interval_minutes: int) -> int:
    """Check-ins owed across a shift at the stated interval."""
    if not MIN_INTERVAL_MINUTES <= interval_minutes <= MAX_INTERVAL_MINUTES:
        raise ValidationError(
            f"interval_minutes must be {MIN_INTERVAL_MINUTES}-{MAX_INTERVAL_MINUTES}"
        )
    length = minutes_between(parse_ts(starts_at, "starts_at"), parse_ts(ends_at, "ends_at"))
    if length <= 0:
        raise ValidationError("ends_at must sit after starts_at")
    return int(length // interval_minutes)


def is_late(due_at: str, checked_at: str) -> bool:
    """True when a check-in lands past the grace minutes."""
    return minutes_between(parse_ts(due_at, "due_at"), parse_ts(checked_at, "checked_at")) > (
        LATE_GRACE_MINUTES
    )


SHIFT_SPEC = spec(
    "lone_shifts",
    worker_name=text(max_length=80),
    area=text(choices=LONE_AREAS),
    starts_at=stamp(),
    ends_at=stamp(),
    interval_minutes=count(minimum=MIN_INTERVAL_MINUTES, maximum=MAX_INTERVAL_MINUTES),
    second_contact=text(max_length=80, required=False, default=""),
    closed_at=stamp(required=False),
    status=status("planned", ("planned", "active", "closed", "escalated")),
    transitions={
        "planned": ("active", "closed"),
        "active": ("closed", "escalated"),
        "escalated": ("active", "closed"),
    },
)

CHECKIN_SPEC = recorded_spec(
    "lone_checkins",
    shift_id=ref(),
    due_at=stamp(),
    checked_at=stamp(),
    late=count(maximum=1, default=0),
    note=text(max_length=160, required=False, default=""),
)

ESCALATION_SPEC = spec(
    "lone_escalations",
    shift_id=ref(),
    raised_at=stamp(),
    reason=text(max_length=160),
    acknowledged_by=text(max_length=80, required=False, default=""),
    acknowledged_at=stamp(required=False),
    status=status("open", ("open", "acknowledged")),
    transitions={"open": ("acknowledged",)},
)

SPECS = specs_of(SHIFT_SPEC, CHECKIN_SPEC, ESCALATION_SPEC)


# -- service layer ---------------------------------------------------
def plan_shift(
    store: Store,
    worker_name: str,
    area: str,
    starts_at: str,
    ends_at: str,
    interval_minutes: int,
    second_contact: str,
) -> Record:
    """Plan a lone shift; high-risk areas need a second contact."""
    due = checkins_due(starts_at, ends_at, interval_minutes)
    if area in SECOND_CONTACT_AREAS and not second_contact.strip():
        raise ValidationError(f"lone work in {area} needs a named second_contact on call")
    entry = store.add(
        "lone_shifts",
        worker_name=worker_name,
        area=area,
        starts_at=starts_at,
        ends_at=ends_at,
        interval_minutes=interval_minutes,
        second_contact=second_contact,
    )
    entry["checkins_due"] = due
    return entry


def start_shift(store: Store, shift_id: int, at: str) -> Record:
    """Start a planned shift at the stated moment."""
    parse_ts(at, "at")
    with store.transaction():
        store.get_in("lone_shifts", shift_id, ("planned",), "lone shift")
        return store.transition("lone_shifts", shift_id, "active")


def check_in(store: Store, shift_id: int, due_at: str, checked_at: str, note: str) -> Record:
    """Record one check-in against its due moment."""
    parse_ts(due_at, "due_at")
    parse_ts(checked_at, "checked_at")
    late = is_late(due_at, checked_at)
    with store.transaction():
        store.get_in("lone_shifts", shift_id, ("active", "escalated"), "lone shift")
        entry = store.add(
            "lone_checkins",
            shift_id=shift_id,
            due_at=due_at,
            checked_at=checked_at,
            late=1 if late else 0,
            note=note,
        )
    entry["late"] = late
    return entry


def raise_escalation(store: Store, shift_id: int, raised_at: str, reason: str) -> Record:
    """Escalate a missed check-in to a named supervisor queue."""
    parse_ts(raised_at, "raised_at")
    with store.transaction():
        store.get_in("lone_shifts", shift_id, ("active",), "lone shift")
        entry = store.add("lone_escalations", shift_id=shift_id, raised_at=raised_at, reason=reason)
        store.transition("lone_shifts", shift_id, "escalated")
    return entry


def acknowledge_escalation(
    store: Store, escalation_id: int, acknowledged_by: str, acknowledged_at: str
) -> Record:
    """A named supervisor acknowledges; the shift resumes."""
    parse_ts(acknowledged_at, "acknowledged_at")
    with store.transaction():
        escalation = store.get_in("lone_escalations", escalation_id, ("open",), "escalation")
        entry = store.transition(
            "lone_escalations",
            escalation_id,
            "acknowledged",
            {"acknowledged_by": acknowledged_by, "acknowledged_at": acknowledged_at},
        )
        shift = store.get("lone_shifts", int(escalation["shift_id"]))
        if shift["status"] == "escalated":
            store.transition("lone_shifts", int(escalation["shift_id"]), "active")
    return entry


def close_shift(store: Store, shift_id: int, closed_at: str) -> Record:
    """Close a shift only with no open escalation over it."""
    parse_ts(closed_at, "closed_at")
    with store.transaction():
        store.get_in("lone_shifts", shift_id, ("planned", "active", "escalated"), "lone shift")
        open_count = store.count("lone_escalations", {"shift_id": shift_id, "status": "open"})
        if open_count:
            raise ConflictError(
                "an unacknowledged escalation stands over this shift; "
                "a supervisor must acknowledge it before closing"
            )
        return store.transition("lone_shifts", shift_id, "closed", {"closed_at": closed_at})


def overdue_shifts(store: Store, at: datetime) -> list[Record]:
    """Active shifts whose next check-in is overdue at ``at``."""
    rows: list[Record] = []
    for shift in store.list("lone_shifts", where={"status": "active"}, order="starts_at"):
        last = store.latest("lone_checkins", where={"shift_id": shift["id"]}, order="checked_at")
        anchor = parse_ts(str(last["checked_at"])) if last else parse_ts(str(shift["starts_at"]))
        next_due = anchor + timedelta(minutes=int(shift["interval_minutes"]))
        if at > next_due + timedelta(minutes=LATE_GRACE_MINUTES):
            rows.append(
                {
                    "shift_id": shift["id"],
                    "area": shift["area"],
                    "next_due_at": format_ts(next_due),
                    "minutes_overdue": int(minutes_between(next_due, at)),
                }
            )
    return rows


def lone_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Shifts, check-ins late and on time, escalations raised."""
    w = store.window(start, end)
    return {
        "shifts": w.count("lone_shifts", "starts_at"),
        "checkins": w.count("lone_checkins", "checked_at"),
        "checkins_late": w.count("lone_checkins", "checked_at", late=1),
        "escalations": w.count("lone_escalations", "raised_at"),
        "escalations_open": store.count("lone_escalations", {"status": "open"}),
        "shifts_by_area": w.groups("lone_shifts", "area", LONE_AREAS),
        "shifts_by_status": w.groups(
            "lone_shifts", "status", ("planned", "active", "closed", "escalated")
        ),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    lone_areas=LONE_AREAS,
    second_contact_areas=SECOND_CONTACT_AREAS,
    late_grace_minutes=LATE_GRACE_MINUTES,
)
list_shifts = commands.lister("lone_shifts", order="starts_at", filters=("area", "status"))
plan = commands.delegate(
    plan_shift,
    "worker_name",
    "area",
    "starts_at",
    "ends_at",
    "interval_minutes:int",
    "second_contact?",
)
start = commands.delegate(start_shift, "id:int", "at")
checkin = commands.delegate(check_in, "shift_id:int", "due_at", "checked_at", "note?")
escalate = commands.delegate(raise_escalation, "shift_id:int", "raised_at", "reason")
acknowledge = commands.delegate(
    acknowledge_escalation, "id:int", "acknowledged_by", "acknowledged_at"
)
close = commands.delegate(close_shift, "id:int", "closed_at")
overdue = commands.delegate(overdue_shifts, "at:date")
summary = commands.delegate(lone_summary, "window")

COMMANDS = commands.registry(
    "lonework",
    ("catalogue", "Lone areas and check-in rules.", catalogue),
    ("shifts", "Lone shift register (names, manager).", list_shifts),
    ("plan", "Plan a lone shift (manager).", plan),
    ("start", "Start a lone shift.", start),
    ("checkin", "Record a lone-worker check-in.", checkin),
    ("escalate", "Escalate a missed check-in (manager).", escalate),
    ("acknowledge", "Acknowledge an escalation (manager).", acknowledge),
    ("close", "Close a lone shift (manager).", close),
    ("overdue", "Shifts overdue a check-in (manager).", overdue),
    ("summary", "Lone working summary (manager).", summary),
)
