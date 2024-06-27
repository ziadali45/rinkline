"""Public session capacity, admissions, and refunds.

Split from ``group_bookings`` so that module keeps organised
groups; this module owns how many skaters a public session
holds and refunding an admission before it starts. Capacity
and admission pricing stay in ``group_bookings``.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.dates import parse_ts, utcnow
from rinkline.errors import ConflictError, ValidationError
from rinkline.group_bookings import (
    MAX_SESSION_MINUTES,
    MIN_SESSION_MINUTES,
    admission_price_cents,
    capacity_for_area,
)
from rinkline.sheets import open_sheet_window, sheet_area_m2
from rinkline.store import (
    Record,
    Spec,
    Store,
    clash_in,
)


def _validate_session(store: Store, values: Record) -> None:
    sheet, starts, ends, length = open_sheet_window(store, values, "session")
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
    clash = clash_in(
        store.list("sessions", where={"sheet_id": values["sheet_id"]}),
        starts,
        ends,
        exclude_id=values.get("id"),
    )
    if clash is not None:
        raise ConflictError(f"overlaps session #{clash['id']} {clash['title']!r}")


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


def _enrich_session(ctx: commands.Context, session: Record) -> None:
    taken = admitted_count(ctx.store, int(session["id"]))
    session["admitted"] = taken
    session["places_left"] = int(session["capacity"]) - taken


def _enrich_show(ctx: commands.Context, session: Record) -> None:
    _enrich_session(ctx, session)
    session["admissions"] = ctx.store.list("admissions", where={"session_id": session["id"]})


@commands.options("id")
def refund(ctx: commands.Context, args: commands.Args) -> Record:
    admission = ctx.store.get("admissions", commands.require_int(args, "id"))
    session = ctx.store.get("sessions", int(admission["session_id"]))
    if parse_ts(str(session["starts_at"])) <= utcnow():
        raise ConflictError("cannot refund after the session has started")
    return ctx.store.transition("admissions", int(admission["id"]), "refunded")


SPECS: dict[str, Spec] = {}

COMMANDS = (commands.cmd("sessions refund", "Refund an admission before start.", refund),)
