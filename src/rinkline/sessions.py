"""Public sessions and admissions.

Rules unique to this slice:
- Capacity is derived from ice area (one skater per 8 m²) unless the
  manager pins a lower number; asking for more than the ice can hold is
  rejected, never silently clamped.
- Sessions on the same sheet may not overlap (back-to-back is fine),
  and a session lasts between 30 minutes and 4 hours.
- Admission price depends on category: child 60%, concession 75% of
  base, rounded to the nearest cent. Refunds only before the start.
"""

from __future__ import annotations

from rinkline.commands import Args, Command, Context, pick, require_int
from rinkline.dates import minutes_between, overlaps, parse_ts, require_order, utcnow
from rinkline.errors import ConflictError, ValidationError
from rinkline.sheets import sheet_area_m2
from rinkline.store import Field, Record, Spec, Store

M2_PER_SKATER = 8.0
MIN_SESSION_MINUTES = 30.0
MAX_SESSION_MINUTES = 240.0
CATEGORY_FACTOR = {"adult": 1.0, "child": 0.6, "concession": 0.75}


def capacity_for_area(area_m2: float) -> int:
    return max(1, int(area_m2 // M2_PER_SKATER))


def admission_price_cents(base_price_cents: int, category: str) -> int:
    try:
        factor = CATEGORY_FACTOR[category]
    except KeyError:
        raise ValidationError(f"unknown admission category {category!r}") from None
    return round(base_price_cents * factor)


def _validate_session(store: Store, values: Record) -> None:
    sheet = store.get("ice_sheets", int(values["sheet_id"]))
    if sheet["status"] == "closed":
        raise ConflictError(f"sheet {sheet['name']!r} is closed")
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "session")
    length = minutes_between(starts, ends)
    if not MIN_SESSION_MINUTES <= length <= MAX_SESSION_MINUTES:
        raise ValidationError(
            f"session must last {MIN_SESSION_MINUTES:g}-{MAX_SESSION_MINUTES:g} minutes"
        )
    ceiling = capacity_for_area(sheet_area_m2(sheet))
    if int(values.get("capacity") or 0) == 0:
        values["capacity"] = ceiling
    elif int(values["capacity"]) > ceiling:
        raise ValidationError(
            f"capacity {values['capacity']} exceeds safe capacity {ceiling} for this sheet"
        )
    for other in store.list("sessions", where={"sheet_id": values["sheet_id"]}):
        if other["status"] == "cancelled" or other["id"] == values.get("id"):
            continue
        if overlaps(
            starts, ends, parse_ts(str(other["starts_at"])), parse_ts(str(other["ends_at"]))
        ):
            raise ConflictError(f"overlaps session #{other['id']} {other['title']!r}")


SESSION_SPEC = Spec(
    table="sessions",
    fields=(
        Field("sheet_id", "int", immutable=True),
        Field("title", max_length=120),
        Field("starts_at", "ts"),
        Field("ends_at", "ts"),
        Field("capacity", "int", required=False, default=0, minimum=0, maximum=2000),
        Field("base_price_cents", "int", minimum=0, maximum=100_000),
        Field("status", default="scheduled", choices=("scheduled", "cancelled", "finished")),
    ),
    status_field="status",
    transitions={"scheduled": ("cancelled", "finished"), "cancelled": (), "finished": ()},
    before_create=_validate_session,
    before_update=_validate_session,
)


def admitted_count(store: Store, session_id: int) -> int:
    return store.count("admissions", {"session_id": session_id, "status": "admitted"})


def _validate_admission(store: Store, values: Record) -> None:
    session = store.get("sessions", int(values["session_id"]))
    if session["status"] != "scheduled":
        raise ConflictError(f"session #{session['id']} is {session['status']}")
    if admitted_count(store, int(session["id"])) >= int(session["capacity"]):
        raise ConflictError(f"session #{session['id']} is full ({session['capacity']} skaters)")
    values["price_cents"] = admission_price_cents(
        int(session["base_price_cents"]), str(values["category"])
    )


ADMISSION_SPEC = Spec(
    table="admissions",
    fields=(
        Field("session_id", "int", immutable=True),
        Field("skater_name", max_length=80),
        Field("category", default="adult", choices=tuple(CATEGORY_FACTOR)),
        Field("price_cents", "int", required=False, default=0, minimum=0),
        Field("status", default="admitted", choices=("admitted", "refunded")),
    ),
    status_field="status",
    transitions={"admitted": ("refunded",), "refunded": ()},
    before_create=_validate_admission,
)

SPECS = {SESSION_SPEC.table: SESSION_SPEC, ADMISSION_SPEC.table: ADMISSION_SPEC}


def add_session(ctx: Context, args: Args) -> Record:
    return ctx.store.create(
        "sessions",
        pick(args, ("sheet_id", "title", "starts_at", "ends_at", "capacity", "base_price_cents")),
    )


def list_sessions(ctx: Context, args: Args) -> list[Record]:
    where = {"sheet_id": int(args["sheet_id"])} if "sheet_id" in args else None
    sessions = ctx.store.list("sessions", where=where, order="starts_at")
    for session in sessions:
        taken = admitted_count(ctx.store, int(session["id"]))
        session["admitted"] = taken
        session["places_left"] = int(session["capacity"]) - taken
    return sessions


def show_session(ctx: Context, args: Args) -> Record:
    session = ctx.store.get("sessions", require_int(args, "id"))
    session["admissions"] = ctx.store.list(
        "admissions", where={"session_id": session["id"]}, order="id"
    )
    return session


def cancel_session(ctx: Context, args: Args) -> Record:
    return ctx.store.transition("sessions", require_int(args, "id"), "cancelled")


def admit(ctx: Context, args: Args) -> Record:
    return ctx.store.create("admissions", pick(args, ("session_id", "skater_name", "category")))


def refund(ctx: Context, args: Args) -> Record:
    admission = ctx.store.get("admissions", require_int(args, "id"))
    session = ctx.store.get("sessions", int(admission["session_id"]))
    if parse_ts(str(session["starts_at"])) <= utcnow():
        raise ConflictError("cannot refund after the session has started")
    return ctx.store.transition("admissions", int(admission["id"]), "refunded")


COMMANDS = (
    Command(
        "sessions add",
        "Schedule a session on a sheet.",
        add_session,
        ("sheet_id", "title", "starts_at", "ends_at", "capacity", "base_price_cents"),
    ),
    Command("sessions list", "List sessions with places left.", list_sessions, ("sheet_id",)),
    Command("sessions show", "Show a session and its admissions.", show_session, ("id",)),
    Command("sessions cancel", "Cancel a scheduled session.", cancel_session, ("id",)),
    Command(
        "sessions admit",
        "Admit a skater (capacity-checked).",
        admit,
        ("session_id", "skater_name", "category"),
    ),
    Command("sessions refund", "Refund an admission before start.", refund, ("id",)),
)
