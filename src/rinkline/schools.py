"""School visits: curriculum sessions, ratios, and transport.

Rules unique to this slice:
- A school session needs one supervising adult per twelve pupils
  on the ice, rounded up: 25 pupils need three adults, and a
  booking short of adults is refused rather than noted.
- Pricing is per pupil in exact cents with one free place per ten
  paying pupils, so 25 pupils at 600 cents pay for 23. Skate hire
  is included; helmet hire is 150 cents a pupil where the school
  does not bring its own.
- Sessions run in school hours on a named sheet and cannot clash
  with another school session on that sheet; the coach leading the
  session must be named, because an unnamed session is an
  unsupervised one.
- Transport is booked as coach seats with a stated pickup time;
  seats cannot be fewer than pupils plus adults, and a coach
  arriving after the session starts is refused at booking.
- School contacts and pupil counts by school are manager-only;
  the price quote is public.
"""

from __future__ import annotations

import math
from datetime import datetime

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import (
    Record,
    Store,
    clash_in,
    count,
    email,
    money,
    ref,
    spec,
    stamp,
    status,
    text,
)
from rinkline.store_spec import creating

PUPILS_PER_ADULT = 12
FREE_PLACE_EVERY = 10
HELMET_CENTS_PER_PUPIL = 150
MAX_PUPILS = 120
KEY_STAGES = ("ks1", "ks2", "ks3", "ks4", "sixth_form")


def adults_required(pupils: int) -> int:
    if not 1 <= pupils <= MAX_PUPILS:
        raise ValidationError(f"pupils must be 1-{MAX_PUPILS}: {pupils}")
    return math.ceil(pupils / PUPILS_PER_ADULT)


def paying_pupils(pupils: int) -> int:
    adults_required(pupils)
    return pupils - pupils // (FREE_PLACE_EVERY + 1)


def visit_price_cents(pupils: int, per_pupil_cents: int, helmets: bool) -> int:
    if per_pupil_cents < 0:
        raise ValidationError("per_pupil_cents must not be negative")
    price = paying_pupils(pupils) * per_pupil_cents
    if helmets:
        price += pupils * HELMET_CENTS_PER_PUPIL
    return price


def _validate_visit(store: Store, values: Record) -> None:
    pupils = int(values["pupils"])
    needed = adults_required(pupils)
    if int(values["adults"]) < needed:
        raise ValidationError(
            f"{pupils} pupils need {needed} supervising adults, not {values['adults']}"
        )
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    if ends <= starts:
        raise ValidationError("visit ends_at must be after starts_at")
    values["price_cents"] = visit_price_cents(
        pupils, int(values["per_pupil_cents"]), bool(values["helmets_needed"])
    )
    clash = clash_in(
        store.list("school_visits", where={"sheet_id": values["sheet_id"]}),
        starts,
        ends,
        exclude_id=values.get("id"),
    )
    if clash is not None:
        raise ConflictError(f"overlaps school visit #{clash['id']} on this sheet")


def _validate_transport(store: Store, values: Record) -> None:
    if not creating(values):
        return
    visit = store.get("school_visits", int(values["visit_id"]))
    party = int(visit["pupils"]) + int(visit["adults"])
    if int(values["seats"]) < party:
        raise ValidationError(f"coach seats must cover {party} pupils and adults")
    if parse_ts(str(values["arrives_at"])) > parse_ts(str(visit["starts_at"])):
        raise ConflictError("the coach must arrive before the session starts")
    if parse_ts(str(values["departs_at"])) < parse_ts(str(visit["ends_at"])):
        raise ConflictError("the coach cannot depart before the session ends")


def _validate_feedback(store: Store, values: Record) -> None:
    if not creating(values):
        return
    visit = store.get("school_visits", int(values["visit_id"]))
    if parse_ts(str(values["submitted_at"])) < parse_ts(str(visit["ends_at"])):
        raise ConflictError("teacher feedback is taken after the visit")
    if int(values["pupils_attended"]) > int(visit["pupils"]):
        raise ValidationError("pupils_attended cannot exceed pupils booked")


VISIT_SPEC = spec(
    "school_visits",
    school_name=text(),
    contact_email=email(),
    key_stage=text(choices=KEY_STAGES),
    sheet_id=ref(),
    starts_at=stamp(),
    ends_at=stamp(),
    pupils=count(minimum=1, maximum=MAX_PUPILS),
    adults=count(minimum=1, maximum=40),
    per_pupil_cents=money(),
    helmets_needed=count(minimum=0, maximum=1, default=0),
    price_cents=money(default=0),
    coach_name=text(),
    status=status("booked", ("booked", "completed", "cancelled")),
    transitions={"booked": ("completed", "cancelled")},
    validate=_validate_visit,
)

TRANSPORT_SPEC = spec(
    "school_transport",
    visit_id=ref(),
    provider=text(),
    seats=count(minimum=1, maximum=200),
    arrives_at=stamp(),
    departs_at=stamp(),
    cost_cents=money(default=0),
    status=status("booked", ("booked", "completed", "cancelled")),
    transitions={"booked": ("completed", "cancelled")},
    validate=_validate_transport,
)

FEEDBACK_SPEC = spec(
    "school_feedback",
    visit_id=ref(),
    submitted_at=stamp(),
    teacher_name=text(),
    rating=count(minimum=1, maximum=5),
    pupils_attended=count(minimum=0, maximum=MAX_PUPILS),
    comment=text(max_length=500, required=False, default=""),
    status=status("recorded", ("recorded", "reviewed")),
    transitions={"recorded": ("reviewed",)},
    validate=_validate_feedback,
)

SPECS = {s.table: s for s in (VISIT_SPEC, TRANSPORT_SPEC, FEEDBACK_SPEC)}


# -- service layer ---------------------------------------------------
def visit_position(store: Store, visit_id: int) -> Record:
    """Price, ratio, transport, and attendance for one visit."""
    visit = store.get("school_visits", visit_id)
    transport = store.list("school_transport", where={"visit_id": visit_id})
    feedback = store.list("school_feedback", where={"visit_id": visit_id})
    return {
        "visit_id": visit_id,
        "school_name": visit["school_name"],
        "status": visit["status"],
        "pupils": visit["pupils"],
        "paying_pupils": paying_pupils(int(visit["pupils"])),
        "adults": visit["adults"],
        "adults_required": adults_required(int(visit["pupils"])),
        "price_cents": visit["price_cents"],
        "transport_booked": any(row["status"] == "booked" for row in transport),
        "transport_cost_cents": commands.total_cents(transport, "cost_cents"),
        "pupils_attended": (int(feedback[-1]["pupils_attended"]) if feedback else None),
    }


def schools_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Visits, pupils, and revenue over a window (manager)."""
    visits = store.list_between("school_visits", "starts_at", format_ts(start), format_ts(end))
    completed = [row for row in visits if row["status"] == "completed"]
    return {
        "visits": len(visits),
        "completed": len(completed),
        "cancelled": commands.count_where(visits, "status", "cancelled"),
        "pupils_booked": commands.total_cents(visits, "pupils"),
        "by_key_stage": commands.counts_by(visits, "key_stage", KEY_STAGES),
        "revenue_cents": commands.total_cents(completed, "price_cents"),
        "schools": len({str(row["school_name"]) for row in visits}),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    key_stages=KEY_STAGES,
    pupils_per_adult=PUPILS_PER_ADULT,
    free_place_every=FREE_PLACE_EVERY,
    helmet_cents_per_pupil=HELMET_CENTS_PER_PUPIL,
    max_pupils=MAX_PUPILS,
)
list_visits = commands.lister(
    "school_visits", order="starts_at", filters=("status", "key_stage", "school_name")
)
book_visit = commands.creator(
    "school_visits",
    (
        "school_name",
        "contact_email",
        "key_stage",
        "sheet_id",
        "starts_at",
        "ends_at",
        "pupils",
        "adults",
        "per_pupil_cents",
        "helmets_needed",
        "coach_name",
    ),
)
complete_visit = commands.dated_transitioner("school_visits", "completed")
cancel_visit = commands.dated_transitioner("school_visits", "cancelled")
book_transport = commands.creator(
    "school_transport",
    ("visit_id", "provider", "seats", "arrives_at", "departs_at", "cost_cents"),
)
list_transport = commands.lister("school_transport", order="arrives_at", int_filters=("visit_id",))
add_feedback = commands.creator(
    "school_feedback",
    ("visit_id", "submitted_at", "teacher_name", "rating", "pupils_attended", "comment"),
)
list_feedback = commands.lister("school_feedback", order="submitted_at", int_filters=("visit_id",))


@commands.options("pupils", "per_pupil_cents", "helmets_needed")
def quote(_ctx: commands.Context, args: commands.Args) -> Record:
    pupils = commands.require_int(args, "pupils")
    per_pupil = commands.require_int(args, "per_pupil_cents")
    helmets = commands.flag_value(args, "helmets_needed")
    return {
        "pupils": pupils,
        "paying_pupils": paying_pupils(pupils),
        "adults_required": adults_required(pupils),
        "price_cents": visit_price_cents(pupils, per_pupil, helmets),
    }


@commands.options("visit_id")
def position(ctx: commands.Context, args: commands.Args) -> Record:
    """Position of one school visit (manager)."""
    return visit_position(ctx.store, commands.require_int(args, "visit_id"))


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """School visit summary over a window (manager)."""
    start, end = commands.date_window(args)
    return schools_summary(ctx.store, start, end)


COMMANDS = commands.registry(
    "schools",
    ("catalogue", "Ratios, free places, helmet price.", catalogue),
    ("quote", "Price and adults for a school visit.", quote),
    ("book", "Book a school visit (manager).", book_visit),
    ("visits", "School visit register (manager).", list_visits),
    ("position", "Position of one visit (manager).", position),
    ("complete", "Complete a school visit (manager).", complete_visit),
    ("cancel", "Cancel a school visit (manager).", cancel_visit),
    ("transport-book", "Book coach transport (manager).", book_transport),
    ("transport", "Transport register (manager).", list_transport),
    ("feedback-add", "Record teacher feedback (manager).", add_feedback),
    ("feedback", "Teacher feedback register (manager).", list_feedback),
    ("summary", "School summary over a window (manager).", summary),
)
