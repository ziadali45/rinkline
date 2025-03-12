"""Recovery room: sauna, cold plunge, and screening discipline.

Rules unique to this slice:
- Heat and cold are doses. Sauna air sits between 80.0 and
  95.0 C, plunge water between 8.0 and 15.0 C, both in exact
  tenths, and a session outside its band is stopped, not
  endured, because the dose is the point.
- Nobody uses the plunge unscreened. The screening questions
  (heart condition, pregnancy, open wounds, alcohol) are
  recorded as flags with the screener's name, and any yes
  refuses the session in the same transaction. The answers
  are health data: manager-only past the catalogue.
- Session length is capped in exact minutes by facility, and
  the cap is enforced at booking, so nobody is talked out of
  a plunge by a timer somebody forgot to start.
- Water is tested for free chlorine in exact tenths of a
  milligram per litre; outside the stated band the plunge
  closes until a passing test is recorded.
- The catalogue is viewer-safe. Bookings and tests need an
  operator; screening records, fees, and the summary need a
  manager.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, flag, money, ref, spec, stamp, status, text

FACILITIES = ("sauna", "cold_plunge", "steam_room", "contrast_shower")
BAND_TENTHS_C = {
    "sauna": (800, 950),
    "cold_plunge": (80, 150),
    "steam_room": (420, 480),
    "contrast_shower": (100, 400),
}
MAX_MINUTES = {"sauna": 20, "cold_plunge": 5, "steam_room": 15, "contrast_shower": 10}
CHLORINE_BAND_TENTHS = (10, 30)
SESSION_FEE_CENTS = 800


def in_band(facility: str, temp_tenths_c: int) -> bool:
    """True when a facility temperature sits inside its dose band."""
    if facility not in BAND_TENTHS_C:
        raise ValidationError(f"facility must be one of {', '.join(FACILITIES)}")
    low, high = BAND_TENTHS_C[facility]
    return low <= temp_tenths_c <= high


def chlorine_ok(free_tenths_mg_l: int) -> bool:
    """True when plunge chlorine sits inside the stated band."""
    low, high = CHLORINE_BAND_TENTHS
    return low <= free_tenths_mg_l <= high


def screening_clears(heart: bool, pregnancy: bool, open_wounds: bool, alcohol: bool) -> bool:
    """True only when every screening answer is no."""
    return not (heart or pregnancy or open_wounds or alcohol)


FACILITY_SPEC = spec(
    "recovery_facilities",
    code=text(max_length=20),
    kind=text(choices=FACILITIES),
    capacity=count(minimum=1, maximum=100),
    status=status("open", ("open", "closed_water", "closed_maintenance", "retired")),
    unique=("code",),
    transitions={
        "open": ("closed_water", "closed_maintenance", "retired"),
        "closed_water": ("open", "closed_maintenance", "retired"),
        "closed_maintenance": ("open", "retired"),
    },
)

SESSION_SPEC = spec(
    "recovery_sessions",
    facility_id=ref(),
    member_name=text(max_length=80),
    starts_at=stamp(),
    minutes=count(minimum=1, maximum=60),
    temp_tenths_c=count(minimum=0, maximum=1200),
    fee_cents=money(default=SESSION_FEE_CENTS),
    status=status("booked", ("booked", "completed", "refused", "cancelled")),
    transitions={"booked": ("completed", "refused", "cancelled")},
)

SCREENING_SPEC = spec(
    "recovery_screenings",
    member_name=text(max_length=80),
    screened_at=stamp(),
    heart=flag(),
    pregnancy=flag(),
    open_wounds=flag(),
    alcohol=flag(),
    cleared=count(maximum=1, default=0),
    screener_name=text(max_length=80),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

WATER_SPEC = spec(
    "plunge_water_tests",
    facility_id=ref(),
    tested_at=stamp(),
    free_chlorine_tenths=count(maximum=200),
    passed=count(maximum=1, default=0),
    tester_name=text(max_length=80),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

SPECS = {s.table: s for s in (FACILITY_SPEC, SESSION_SPEC, SCREENING_SPEC, WATER_SPEC)}


# -- service layer ---------------------------------------------------
def add_facility(store: Store, code: str, kind: str, capacity: int) -> Record:
    """Add a recovery facility with its dose band attached."""
    entry = store.create("recovery_facilities", {"code": code, "kind": kind, "capacity": capacity})
    entry["band_tenths_c"] = list(BAND_TENTHS_C[kind])
    entry["max_minutes"] = MAX_MINUTES[kind]
    return entry


def screen_member(
    store: Store,
    member_name: str,
    screened_at: str,
    heart: bool,
    pregnancy: bool,
    open_wounds: bool,
    alcohol: bool,
    screener_name: str,
) -> Record:
    """Record screening answers; any yes refuses clearance."""
    parse_ts(screened_at, "screened_at")
    cleared = screening_clears(heart, pregnancy, open_wounds, alcohol)
    return store.create(
        "recovery_screenings",
        {
            "member_name": member_name,
            "screened_at": screened_at,
            "heart": 1 if heart else 0,
            "pregnancy": 1 if pregnancy else 0,
            "open_wounds": 1 if open_wounds else 0,
            "alcohol": 1 if alcohol else 0,
            "cleared": 1 if cleared else 0,
            "screener_name": screener_name,
        },
    )


def book_session(
    store: Store,
    facility_id: int,
    member_name: str,
    starts_at: str,
    minutes: int,
    temp_tenths_c: int,
) -> Record:
    """Book a session inside dose, duration, and screening rules."""
    parse_ts(starts_at, "starts_at")
    with store.transaction():
        facility = store.get_in("recovery_facilities", facility_id, ("open",), "facility")
        kind = str(facility["kind"])
        if minutes > MAX_MINUTES[kind]:
            raise ConflictError(f"{kind} sessions cap at {MAX_MINUTES[kind]} minutes")
        if not in_band(kind, temp_tenths_c):
            raise ConflictError(f"{kind} at {temp_tenths_c} tenths C is outside its band")
        if kind == "cold_plunge":
            latest = store.latest(
                "recovery_screenings", where={"member_name": member_name}, order="screened_at"
            )
            if latest is None or not int(latest["cleared"]):
                raise ConflictError(f"{member_name} has no cleared screening for the plunge")
        entry = store.create(
            "recovery_sessions",
            {
                "facility_id": facility_id,
                "member_name": member_name,
                "starts_at": starts_at,
                "minutes": minutes,
                "temp_tenths_c": temp_tenths_c,
                "fee_cents": SESSION_FEE_CENTS,
            },
        )
    entry["band_tenths_c"] = list(BAND_TENTHS_C[kind])
    return entry


def complete_session(store: Store, session_id: int, completed_at: str) -> Record:
    """Complete a booked session at an explicit stamp."""
    parse_ts(completed_at, "completed_at")
    return store.transition("recovery_sessions", session_id, "completed")


def test_water(
    store: Store,
    facility_id: int,
    tested_at: str,
    free_chlorine_tenths: int,
    tester_name: str,
) -> Record:
    """Test plunge water; a failure closes the facility."""
    parse_ts(tested_at, "tested_at")
    passed = chlorine_ok(free_chlorine_tenths)
    with store.transaction():
        facility = store.get("recovery_facilities", facility_id)
        if facility["kind"] != "cold_plunge":
            raise ConflictError("only the cold plunge carries a chlorine band")
        entry = store.create(
            "plunge_water_tests",
            {
                "facility_id": facility_id,
                "tested_at": tested_at,
                "free_chlorine_tenths": free_chlorine_tenths,
                "passed": 1 if passed else 0,
                "tester_name": tester_name,
            },
        )
        if not passed and facility["status"] == "open":
            store.update("recovery_facilities", facility_id, {"status": "closed_water"})
        elif passed and facility["status"] == "closed_water":
            store.update("recovery_facilities", facility_id, {"status": "open"})
    entry["band_tenths"] = list(CHLORINE_BAND_TENTHS)
    return entry


def recovery_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Sessions, fees, screenings, and water verdicts."""
    return {
        "sessions": store.count_between("recovery_sessions", "starts_at", start, end),
        "fees_cents": store.sum_between("recovery_sessions", "fee_cents", "starts_at", start, end),
        "minutes": store.sum_between("recovery_sessions", "minutes", "starts_at", start, end),
        "screenings": store.count_between("recovery_screenings", "screened_at", start, end),
        "screenings_refused": store.count_between(
            "recovery_screenings", "screened_at", start, end, {"cleared": 0}
        ),
        "water_tests": store.count_between("plunge_water_tests", "tested_at", start, end),
        "water_failures": store.count_between(
            "plunge_water_tests", "tested_at", start, end, {"passed": 0}
        ),
        "facilities_by_kind": store.group_counts("recovery_facilities", "kind", choices=FACILITIES),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    facilities=FACILITIES,
    band_tenths_c={kind: list(band) for kind, band in BAND_TENTHS_C.items()},
    max_minutes=MAX_MINUTES,
    chlorine_band_tenths=list(CHLORINE_BAND_TENTHS),
    session_fee_cents=SESSION_FEE_CENTS,
)
list_facilities = commands.lister("recovery_facilities", order="code", filters=("kind", "status"))
add = commands.delegate(add_facility, "code", "kind", "capacity:int")
screen = commands.delegate(
    screen_member,
    "member_name",
    "screened_at",
    "heart:flag",
    "pregnancy:flag",
    "open_wounds:flag",
    "alcohol:flag",
    "screener_name",
)
book = commands.delegate(
    book_session, "facility_id:int", "member_name", "starts_at", "minutes:int", "temp_tenths_c:int"
)
complete = commands.delegate(complete_session, "id:int", "completed_at")
water = commands.delegate(
    test_water, "facility_id:int", "tested_at", "free_chlorine_tenths:int", "tester_name"
)
summary = commands.delegate(recovery_summary, "window")

COMMANDS = commands.registry(
    "recovery",
    ("catalogue", "Facilities, dose bands, caps.", catalogue),
    ("facilities", "Recovery facilities.", list_facilities),
    ("add", "Add a facility (manager).", add),
    ("screen", "Record screening answers (manager).", screen),
    ("book", "Book a recovery session.", book),
    ("complete", "Complete a session.", complete),
    ("water-test", "Test plunge chlorine.", water),
    ("summary", "Recovery summary (manager).", summary),
)
