"""Domain layer for snowshoe_club.

Constants and rules: route grades, leader ratios, exact fees
and deposits, condition verdicts, validators, and specs. The
service half lives in ``snowshoe_club_services``; the CLI module
re-exports these names for existing callers.
"""

from __future__ import annotations

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, require_computed, specs_of
from rinkline.units import notice_refund_cents

GRADES = ("gentle", "moderate", "steep")
MEMBER_KINDS = ("member", "guest", "junior")
CRUST_KINDS = ("powder", "packed", "icy", "breakable")
# Walkers one leader may shepherd, by route grade.
WALKERS_PER_LEADER = {"gentle": 10, "moderate": 8, "steep": 5}
# Snow depth in millimetres a grade needs before it opens.
MIN_SNOW_MM = {"gentle": 80, "moderate": 120, "steep": 180}
# Wind in km/h at which a grade is called off.
MAX_WIND_KMH = {"gentle": 55, "moderate": 45, "steep": 35}
BASE_FEE_CENTS = {"member": 900, "guest": 1_600, "junior": 500}
# Grade surcharge in basis points over the base fee.
GRADE_SURCHARGE_BP = {"gentle": 0, "moderate": 1_500, "steep": 3_000}
DEPOSIT_CENTS = {"member": 1_000, "guest": 2_500, "junior": 500}
REFUND_TIERS = ((72, 10_000), (24, 5_000), (4, 2_500))
MAX_PLACES = 30
# Boot length in centimetres the hire rack stocks, by kind.
BOOT_CM = {"member": (22, 32), "guest": (22, 32), "junior": (16, 24)}


def _grade(grade: str) -> str:
    if grade not in GRADES:
        raise ValidationError(f"grade must be one of {', '.join(GRADES)}")
    return grade


def _kind(member_kind: str) -> str:
    if member_kind not in MEMBER_KINDS:
        raise ValidationError(f"member_kind must be one of {', '.join(MEMBER_KINDS)}")
    return member_kind


def fee_cents(member_kind: str, grade: str) -> int:
    """Exact outing fee: base by kind plus the grade surcharge."""
    base = BASE_FEE_CENTS[_kind(member_kind)]
    return base + base * GRADE_SURCHARGE_BP[_grade(grade)] // 10_000


def deposit_cents(member_kind: str) -> int:
    """Exact kit deposit held against a booking, by kind."""
    return DEPOSIT_CENTS[_kind(member_kind)]


def leaders_required(places: int, grade: str) -> int:
    """Leaders a party of ``places`` needs on this grade, rounded up."""
    if places < 1:
        raise ValidationError("places must be positive")
    ratio = WALKERS_PER_LEADER[_grade(grade)]
    return -(-places // ratio)


def estimated_minutes(distance_m: int, ascent_m: int, grade: str) -> int:
    """Naismith-style duration: flat pace plus ascent, exact minutes.

    Gentle routes walk at 4 km/h, moderate at 3.5, steep at 3;
    every 100 m of ascent adds ten minutes on any grade. The
    result rounds up so a plan never understates the walk home.
    """
    if distance_m < 1 or ascent_m < 0:
        raise ValidationError("distance_m must be positive and ascent_m not negative")
    metres_per_hour = {"gentle": 4_000, "moderate": 3_500, "steep": 3_000}[_grade(grade)]
    flat = -(-distance_m * 60 // metres_per_hour)
    climb = -(-ascent_m * 10 // 100)
    return flat + climb


def condition_verdict(grade: str, snow_depth_mm: int, wind_kmh: int) -> str:
    """Whether conditions open a grade: ``open``, ``thin``, or ``windy``."""
    _grade(grade)
    if snow_depth_mm < 0 or wind_kmh < 0:
        raise ValidationError("snow_depth_mm and wind_kmh cannot be negative")
    if wind_kmh > MAX_WIND_KMH[grade]:
        return "windy"
    if snow_depth_mm < MIN_SNOW_MM[grade]:
        return "thin"
    return "open"


def refund_cents(fee: int, starts_at: str, cancelled_at: str) -> int:
    """Notice-ladder refund for a cancelled booking, exact cents."""
    return notice_refund_cents(fee, starts_at, cancelled_at, REFUND_TIERS)


def boot_fits(member_kind: str, boot_cm: int) -> bool:
    """Whether the hire rack stocks this boot length for the kind."""
    low, high = BOOT_CM[_kind(member_kind)]
    return low <= boot_cm <= high


def _check_outing(store: Store, values: Record) -> None:
    if not creating(values):
        return
    route = store.get("snowshoe_routes", int(values["route_id"]))
    if route["status"] != "open":
        raise ConflictError(f"route {route['code']} is {route['status']}")
    verdict = condition_verdict(
        str(route["grade"]), int(values["snow_depth_mm"]), int(values["wind_kmh"])
    )
    if verdict != "open":
        raise ConflictError(f"route {route['code']} conditions are {verdict}")
    needed = leaders_required(int(values["places"]), str(route["grade"]))
    if int(values["leaders"]) < needed:
        raise ValidationError(
            f"{values['places']} places on a {route['grade']} route need {needed} leaders"
        )
    if int(values["places"]) > int(route["max_party"]):
        raise ValidationError(f"route {route['code']} takes at most {route['max_party']} walkers")


def _check_booking(store: Store, values: Record) -> None:
    outing = store.get("snowshoe_outings", int(values["outing_id"]))
    route = store.get("snowshoe_routes", int(outing["route_id"]))
    require_computed(
        values, "fee_cents", fee_cents(str(values["member_kind"]), str(route["grade"]))
    )
    require_computed(values, "deposit_cents", deposit_cents(str(values["member_kind"])))
    if creating(values):
        if outing["status"] != "planned":
            raise ConflictError(f"outing #{outing['id']} is {outing['status']}")
        if parse_ts(str(values["booked_at"]), "booked_at") >= parse_ts(str(outing["starts_at"])):
            raise ValidationError("booked_at must sit before the outing starts")
        if not boot_fits(str(values["member_kind"]), int(values["boot_cm"])):
            raise ValidationError(
                f"no {values['member_kind']} snowshoe fits a {values['boot_cm']} cm boot"
            )


def _check_condition(store: Store, values: Record) -> None:
    if creating(values):
        route = store.get("snowshoe_routes", int(values["route_id"]))
        if route["status"] == "closed":
            raise ConflictError(f"route {route['code']} is closed for the season")


# Deck length in centimetres by walker weight band and grade:
# heavier walkers and softer steep snow want more flotation.
DECK_BANDS = ((60_000, 56), (80_000, 64), (100_000, 76), (130_000, 91))


def deck_length_cm(weight_grams: int, grade: str) -> int:
    """Snowshoe deck length for a walker's weight, exact centimetres.

    Bands run by whole grams; a steep route steps one band up
    for the softer snow, capped at the longest deck the rack
    stocks, and a weight past the last band is refused rather
    than fitted with a deck that sinks.
    """
    _grade(grade)
    if weight_grams < 20_000:
        raise ValidationError("weight_grams sits below the smallest deck band")
    for index, (limit, length) in enumerate(DECK_BANDS):
        if weight_grams <= limit:
            if grade == "steep" and index + 1 < len(DECK_BANDS):
                return DECK_BANDS[index + 1][1]
            return length
    raise ValidationError("weight_grams sits past the longest deck band")


def turnaround_minutes(distance_m: int, ascent_m: int, grade: str) -> int:
    """Latest turnaround point of a route, half its estimate.

    Leaders turn the party at half the estimated duration so
    the walk home never runs longer than the walk out, rounded
    up to the minute the leader actually watches.
    """
    return -(-estimated_minutes(distance_m, ascent_m, grade) // 2)


ROUTE_SPEC = spec(
    "snowshoe_routes",
    code=text(max_length=20),
    name=text(max_length=80),
    grade=text(choices=GRADES),
    distance_m=count(minimum=500, maximum=40_000),
    ascent_m=count(minimum=0, maximum=2_000),
    max_party=count(minimum=1, maximum=MAX_PLACES),
    status=status("open", ("open", "resting", "closed")),
    unique=("code",),
    transitions={"open": ("resting", "closed"), "resting": ("open", "closed")},
)
OUTING_SPEC = spec(
    "snowshoe_outings",
    route_id=ref(),
    leader_name=text(max_length=80),
    starts_at=stamp(),
    places=count(minimum=1, maximum=MAX_PLACES),
    leaders=count(minimum=1, maximum=10),
    snow_depth_mm=count(minimum=0, maximum=2_000),
    wind_kmh=count(minimum=0, maximum=150),
    status=status("planned", ("planned", "completed", "cancelled")),
    transitions={"planned": ("completed", "cancelled")},
    validate=_check_outing,
)
BOOKING_SPEC = spec(
    "snowshoe_bookings",
    outing_id=ref(),
    member_name=text(max_length=80),
    member_kind=text(choices=MEMBER_KINDS),
    boot_cm=count(minimum=10, maximum=40),
    booked_at=stamp(),
    fee_cents=money(),
    deposit_cents=money(),
    refund_cents=money(default=0),
    status=status("booked", ("booked", "checked_in", "cancelled", "no_show")),
    transitions={"booked": ("checked_in", "cancelled", "no_show")},
    validate=_check_booking,
)
CONDITION_SPEC = spec(
    "snowshoe_conditions",
    route_id=ref(),
    reported_at=stamp(),
    snow_depth_mm=count(minimum=0, maximum=2_000),
    crust=text(choices=CRUST_KINDS),
    reporter_name=text(max_length=80),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_condition,
)


def quote_snowshoe(grade: str, members: int, guests: int, juniors: int) -> Record:
    """Exact party fee and deposits for one grade, heads stated."""
    heads = {"member": members, "guest": guests, "junior": juniors}
    for kind, count_heads in heads.items():
        if count_heads < 0:
            raise ValidationError(f"{kind} heads cannot be negative")
    return {
        "grade": grade,
        "heads": heads,
        "fee_cents": sum(heads[kind] * fee_cents(kind, grade) for kind in heads),
        "deposit_cents": sum(heads[kind] * deposit_cents(kind) for kind in heads),
        "leaders_required": leaders_required(sum(heads.values()), grade)
        if sum(heads.values())
        else 0,
    }


SPECS = specs_of(ROUTE_SPEC, OUTING_SPEC, BOOKING_SPEC, CONDITION_SPEC)
