"""Team travel: away trips, coach bookings, legs, and expenses.

Rules unique to this slice:
- A trip is planned, confirmed once a coach is booked, completed
  on return, or cancelled — and a completed trip refuses new legs
  and expenses, so last month's away game cannot quietly grow.
- Driver time is safety time. A leg states driving minutes and
  the rest taken before it; no leg may start on less than a
  forty-five minute break after four and a half hours at the
  wheel, and the refusal names the shortfall in minutes.
- Distance is tenths of a kilometre and fuel tenths of a litre,
  so consumption in millilitres per kilometre and carbon in exact
  grams are arithmetic, not estimates rounded for a report.
- Carrier cost, driver names, and expenses are manager-only. The
  catalogue and the trip list name teams and destinations only;
  legs are operator records from the road.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import recorded_spec, specs_of

VEHICLE_KINDS = ("coach", "minibus", "van", "car_share")
MAX_DRIVE_MINUTES = 270
MIN_REST_MINUTES = 45
DIESEL_CO2_GRAMS_PER_LITRE = 2680
EXPENSE_KINDS = ("tolls", "parking", "fuel_card", "meals", "lodging")


def fuel_ml_per_km(distance_km_tenths: int, fuel_litres_tenths: int) -> int:
    """Consumption in millilitres per kilometre, exact integer."""
    if distance_km_tenths <= 0:
        raise ValidationError("distance_km_tenths must be positive")
    if fuel_litres_tenths < 0:
        raise ValidationError("fuel_litres_tenths cannot be negative")
    return fuel_litres_tenths * 1000 // distance_km_tenths


def co2_grams(fuel_litres_tenths: int) -> int:
    """Tailpipe carbon dioxide in grams for stated diesel tenths."""
    if fuel_litres_tenths < 0:
        raise ValidationError("fuel_litres_tenths cannot be negative")
    return fuel_litres_tenths * DIESEL_CO2_GRAMS_PER_LITRE // 10


def rest_shortfall_minutes(previous_drive_minutes: int, rest_minutes: int) -> int:
    """Break still owed before the next leg may start, in minutes."""
    if min(previous_drive_minutes, rest_minutes) < 0:
        raise ValidationError("drive and rest minutes cannot be negative")
    if previous_drive_minutes < MAX_DRIVE_MINUTES:
        return 0
    return max(0, MIN_REST_MINUTES - rest_minutes)


TRIP_SPEC = spec(
    "travel_trips",
    team_name=text(max_length=80),
    destination=text(max_length=80),
    departs_at=stamp(),
    returns_at=stamp(),
    seats=count(minimum=1, maximum=200),
    status=status("planned", ("planned", "confirmed", "completed", "cancelled")),
    transitions={
        "planned": ("confirmed", "cancelled"),
        "confirmed": ("completed", "cancelled"),
    },
)

BOOKING_SPEC = recorded_spec(
    "travel_bookings",
    trip_id=ref(),
    booked_at=stamp(),
    carrier_name=text(max_length=80),
    vehicle_kind=text(choices=VEHICLE_KINDS),
    driver_name=text(max_length=80),
    cost_cents=money(),
)

LEG_SPEC = recorded_spec(
    "travel_legs",
    trip_id=ref(),
    started_at=stamp(),
    distance_km_tenths=count(minimum=1, maximum=100_000),
    fuel_litres_tenths=count(maximum=100_000),
    drive_minutes=count(minimum=1, maximum=1440),
    rest_before_minutes=count(maximum=1440, default=0),
)

EXPENSE_SPEC = recorded_spec(
    "travel_expenses",
    trip_id=ref(),
    spent_at=stamp(),
    kind=text(choices=EXPENSE_KINDS),
    amount_cents=money(),
    note=text(max_length=120, required=False, default=""),
)

SPECS = specs_of(TRIP_SPEC, BOOKING_SPEC, LEG_SPEC, EXPENSE_SPEC)


# -- service layer ---------------------------------------------------
def plan_trip(
    store: Store,
    team_name: str,
    destination: str,
    departs_at: str,
    returns_at: str,
    seats: int,
) -> Record:
    """Plan an away trip between two explicit stamps."""
    departs = parse_ts(departs_at, "departs_at")
    returns = parse_ts(returns_at, "returns_at")
    if returns <= departs:
        raise ValidationError("returns_at must sit after departs_at")
    return store.add(
        "travel_trips",
        team_name=team_name,
        destination=destination,
        departs_at=departs_at,
        returns_at=returns_at,
        seats=seats,
    )


def book_coach(
    store: Store,
    trip_id: int,
    booked_at: str,
    carrier_name: str,
    vehicle_kind: str,
    driver_name: str,
    cost_cents: int,
) -> Record:
    """Book the coach; booking confirms the trip (manager)."""
    parse_ts(booked_at, "booked_at")
    with store.transaction():
        store.get_in("travel_trips", trip_id, ("planned",), "travel trip")
        entry = store.add(
            "travel_bookings",
            trip_id=trip_id,
            booked_at=booked_at,
            carrier_name=carrier_name,
            vehicle_kind=vehicle_kind,
            driver_name=driver_name,
            cost_cents=cost_cents,
        )
        store.transition("travel_trips", trip_id, "confirmed")
    return entry


def record_leg(
    store: Store,
    trip_id: int,
    started_at: str,
    distance_km_tenths: int,
    fuel_litres_tenths: int,
    drive_minutes: int,
    rest_before_minutes: int,
) -> Record:
    """Record one driven leg, refusing an under-rested driver."""
    parse_ts(started_at, "started_at")
    if drive_minutes > MAX_DRIVE_MINUTES:
        raise ConflictError(f"leg drives {drive_minutes} minutes; the limit is {MAX_DRIVE_MINUTES}")
    with store.transaction():
        store.get_in("travel_trips", trip_id, ("confirmed",), "travel trip")
        previous = store.latest("travel_legs", where={"trip_id": trip_id}, order="started_at")
        owed = 0
        if previous is not None:
            owed = rest_shortfall_minutes(int(previous["drive_minutes"]), rest_before_minutes)
        if owed:
            raise ConflictError(f"driver still owes {owed} minutes of rest")
        entry = store.add(
            "travel_legs",
            trip_id=trip_id,
            started_at=started_at,
            distance_km_tenths=distance_km_tenths,
            fuel_litres_tenths=fuel_litres_tenths,
            drive_minutes=drive_minutes,
            rest_before_minutes=rest_before_minutes,
        )
    entry["fuel_ml_per_km"] = fuel_ml_per_km(distance_km_tenths, fuel_litres_tenths)
    entry["co2_grams"] = co2_grams(fuel_litres_tenths)
    return entry


def record_expense(
    store: Store, trip_id: int, spent_at: str, kind: str, amount_cents: int, note: str
) -> Record:
    """Record a trip expense against a live trip (manager)."""
    parse_ts(spent_at, "spent_at")
    with store.transaction():
        store.get_in("travel_trips", trip_id, ("planned", "confirmed"), "travel trip")
        entry = store.add(
            "travel_expenses",
            trip_id=trip_id,
            spent_at=spent_at,
            kind=kind,
            amount_cents=amount_cents,
            note=note,
        )
    return entry


def finish_trip(store: Store, trip_id: int, target: str, at: str) -> Record:
    """Complete or cancel a trip at an explicit stamp."""
    parse_ts(at, "at")
    if target not in ("completed", "cancelled"):
        raise ValidationError("target must be completed or cancelled")
    if target == "completed":
        legs = store.count("travel_legs", {"trip_id": trip_id})
        if legs == 0:
            raise ConflictError("a trip with no driven legs cannot complete")
    return store.transition("travel_trips", trip_id, target)


def travel_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Trips, distance, fuel, carbon, and travel money over a window."""
    w = store.window(start, end)
    fuel_tenths = w.total("travel_legs", "fuel_litres_tenths", "started_at")
    return {
        "trips": w.count("travel_trips", "departs_at"),
        "bookings": w.count("travel_bookings", "booked_at"),
        "booking_cost_cents": w.total("travel_bookings", "cost_cents", "booked_at"),
        "legs": w.count("travel_legs", "started_at"),
        "distance_km_tenths": w.total("travel_legs", "distance_km_tenths", "started_at"),
        "fuel_litres_tenths": fuel_tenths,
        "co2_grams": co2_grams(fuel_tenths),
        "drive_minutes": w.total("travel_legs", "drive_minutes", "started_at"),
        "expenses_cents": w.total("travel_expenses", "amount_cents", "spent_at"),
        "expenses_by_kind": w.groups("travel_expenses", "kind", EXPENSE_KINDS, "spent_at"),
        "trips_by_status": w.groups(
            "travel_trips", "status", ("planned", "confirmed", "completed", "cancelled")
        ),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    vehicle_kinds=VEHICLE_KINDS,
    expense_kinds=EXPENSE_KINDS,
    max_drive_minutes=MAX_DRIVE_MINUTES,
    min_rest_minutes=MIN_REST_MINUTES,
    diesel_co2_grams_per_litre=DIESEL_CO2_GRAMS_PER_LITRE,
)
list_trips = commands.lister("travel_trips", order="departs_at", filters=("status",))
plan = commands.delegate(
    plan_trip, "team_name", "destination", "departs_at", "returns_at", "seats:int"
)
book = commands.delegate(
    book_coach,
    "trip_id:int",
    "booked_at",
    "carrier_name",
    "vehicle_kind",
    "driver_name",
    "cost_cents:int",
)
leg = commands.delegate(
    record_leg,
    "trip_id:int",
    "started_at",
    "distance_km_tenths:int",
    "fuel_litres_tenths:int",
    "drive_minutes:int",
    "rest_before_minutes:int=0",
)
expense = commands.delegate(
    record_expense, "trip_id:int", "spent_at", "kind", "amount_cents:int", "note?"
)
finish = commands.delegate(finish_trip, "id:int", "target", "at")
summary = commands.delegate(travel_summary, "window")

COMMANDS = commands.registry(
    "travel",
    ("catalogue", "Vehicle and expense kinds, driver limits.", catalogue),
    ("trips", "Away trips.", list_trips),
    ("plan", "Plan an away trip.", plan),
    ("book", "Book the coach (manager).", book),
    ("leg", "Record a driven leg.", leg),
    ("expense", "Record a trip expense (manager).", expense),
    ("finish", "Complete or cancel a trip.", finish),
    ("summary", "Team travel summary (manager).", summary),
)
