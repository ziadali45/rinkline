"""Rowing club: boat classes, river verdicts, crew seats, ergs.

Rules unique to this slice:
- A boat class fixes its seats, its minimum hull weight, and
  the span band its riggers must sit in; a light hull carries
  the shortfall as ballast and a coxed class launches with a
  cox in seat zero or not at all.
- The river verdict follows flow and wind: closed water
  refuses every outing, restricted water bars novice crews,
  and one boat cannot be out twice in overlapping windows.
- Outing fees run per started half hour at the member kind's
  basis-point share, cancellations refund by notice ladder,
  and erg splits derive per 500 m inside human reach.
- Rower and cox names make the crew sheet manager-only;
  outings and seats are operator work; catalogue and quote
  name nobody.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.rowing_club_domain import (
    BOAT_CLASSES,
    BOAT_SPEC,
    COXED_CLASSES,
    CREW_KINDS,
    CREW_SPEC,
    ERG_SPEC,
    MEMBER_KINDS,
    OUTING_SPEC,
    SPECS,
    ballast_grams,
    boat_speed_m_per_minute,
    cancellation_refund_cents,
    crew_average_grams,
    drag_factor,
    erg_split_seconds,
    handicap_seconds,
    outing_fee_cents,
    quote_rowing,
    river_verdict,
    seats_for,
    span_ok,
    split_believable,
    stroke_rate_band,
)
from rinkline.rowing_club_services import (
    add_boat,
    assign_seat,
    boat_position,
    cancel_outing,
    erg_personal_best,
    fastest_ergs,
    launch_outing,
    outing_position,
    plan_outing,
    record_erg,
    rowing_summary,
)

__all__ = [
    "BOAT_CLASSES",
    "BOAT_SPEC",
    "COMMANDS",
    "COXED_CLASSES",
    "CREW_KINDS",
    "CREW_SPEC",
    "ERG_SPEC",
    "MEMBER_KINDS",
    "OUTING_SPEC",
    "SPECS",
    "add_boat",
    "assign_seat",
    "ballast_grams",
    "boat_position",
    "boat_speed_m_per_minute",
    "cancel_outing",
    "cancellation_refund_cents",
    "crew_average_grams",
    "drag_factor",
    "erg_personal_best",
    "erg_split_seconds",
    "fastest_ergs",
    "handicap_seconds",
    "launch_outing",
    "outing_fee_cents",
    "outing_position",
    "plan_outing",
    "quote_rowing",
    "record_erg",
    "river_verdict",
    "rowing_summary",
    "seats_for",
    "span_ok",
    "split_believable",
    "stroke_rate_band",
]

catalogue = commands.catalogue_of(
    boat_classes=BOAT_CLASSES, coxed_classes=COXED_CLASSES, member_kinds=MEMBER_KINDS
)
list_boats = commands.lister("rowing_boats", filters=("boat_class", "status"))
list_outings = commands.lister(
    "rowing_outings", order="starts_at", filters=("crew_kind", "status"), int_filters=("boat_id",)
)
list_crew = commands.lister(
    "rowing_crew", order="seat_number", filters=("role", "status"), int_filters=("outing_id",)
)
boat_add = commands.delegate(
    add_boat, "code", "name", "boat_class", "weight_grams:int", "span_mm:int"
)
boat_sideline = commands.transitioner("rowing_boats", "out_of_service")
boat_return = commands.transitioner("rowing_boats", "in_service")
boat_retire = commands.transitioner("rowing_boats", "retired")
outing_plan = commands.delegate(
    plan_outing,
    "boat_id:int",
    "starts_at",
    "ends_at",
    "crew_kind",
    "member_kind",
    "flow_cm_s:int",
    "wind_kmh:int",
)
seat_assign = commands.delegate(
    assign_seat, "outing_id:int", "seat_number:int", "rower_name", "role", "weight_grams:int"
)
seat_withdraw = commands.transitioner("rowing_crew", "withdrawn")
launch = commands.delegate(launch_outing, "id:int")
complete = commands.transitioner("rowing_outings", "completed")
cancel = commands.delegate(cancel_outing, "id:int", "cancelled_at")
erg = commands.delegate(record_erg, "rower_name", "distance_m:int", "seconds:int", "tested_at")
erg_void = commands.transitioner("rowing_erg_tests", "void")
fastest = commands.delegate(fastest_ergs, "distance_m:int")
position = commands.delegate(boat_position, "id:int")
outing = commands.delegate(outing_position, "id:int")
quote = commands.calculator(quote_rowing, "boat_class", "member_kind", "minutes:int")
personal_best = commands.delegate(erg_personal_best, "rower_name", "distance_m:int")
summary = commands.delegate(rowing_summary, "window")

COMMANDS = commands.registry(
    "rowing",
    ("catalogue", "Boat classes, coxed classes, and member kinds.", catalogue),
    ("quote", "Exact outing fee, seats, and handicap.", quote),
    ("boats", "Boats with hull weights (manager).", list_boats),
    ("outings", "Outings with river readings (manager).", list_outings),
    ("crew", "Crew sheets with rower names (manager).", list_crew),
    ("fastest-ergs", "Erg pieces quickest first (manager).", fastest),
    ("position", "Boat outings and fees (manager).", position),
    ("outing-position", "Crew sheet and mean weight (manager).", outing),
    ("personal-best", "Rower quickest erg piece (manager).", personal_best),
    ("summary", "Rowing summary (manager).", summary),
    ("boat-add", "Register a boat by class.", boat_add),
    ("boat-sideline", "Sideline a boat for repair.", boat_sideline),
    ("boat-return", "Return a boat to service.", boat_return),
    ("boat-retire", "Retire a boat for good.", boat_retire),
    ("outing-plan", "Plan an outing on open water.", outing_plan),
    ("seat-assign", "Fill one crew seat.", seat_assign),
    ("seat-withdraw", "Withdraw a crew member.", seat_withdraw),
    ("launch", "Launch a fully crewed boat.", launch),
    ("complete", "Complete a launched outing.", complete),
    ("cancel", "Cancel an outing for a ladder refund.", cancel),
    ("erg", "Record an erg piece and its split.", erg),
    ("erg-void", "Void a mistaken erg piece.", erg_void),
)
