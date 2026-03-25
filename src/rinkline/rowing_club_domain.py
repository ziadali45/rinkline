"""Domain layer for rowing_club.

Constants and rules: boat classes and their seats, minimum
hull weights and the ballast a light hull must carry, span
bands for sweep and sculling rigs, river verdicts from flow
and wind, exact outing fees, erg splits, validators, and
specs. The transactional half lives in
``rowing_club_services``.
"""

from __future__ import annotations

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import (
    SERVICE_TRANSITIONS,
    creating,
    recorded_spec,
    require_computed,
    specs_of,
)
from rinkline.units import notice_refund_cents

BOAT_CLASSES = ("single", "pair", "double", "four", "quad", "eight")
SEATS = {"single": 1, "pair": 2, "double": 2, "four": 4, "quad": 4, "eight": 8}
COXED_CLASSES = ("four", "eight")
SCULLING_CLASSES = ("single", "double", "quad")
# Minimum hull weight in grams; a lighter hull races with the
# shortfall made up in ballast, never by ignoring the line.
MIN_HULL_GRAMS = {
    "single": 14_000,
    "pair": 27_000,
    "double": 27_000,
    "four": 50_000,
    "quad": 52_000,
    "eight": 96_000,
}
# Rigger span band in millimetres, sweep boats wider than sculls.
SPAN_MM = {"sweep": (1_580, 1_690), "sculling": (1_580, 1_620)}
CREW_KINDS = ("novice", "experienced")
MEMBER_KINDS = ("member", "guest", "junior")
# Outing rate per started half hour, by boat class, exact cents.
HALF_HOUR_CENTS = {
    "single": 400,
    "pair": 600,
    "double": 600,
    "four": 900,
    "quad": 900,
    "eight": 1_400,
}
MEMBER_BP = {"member": 10_000, "guest": 15_000, "junior": 5_000}
# Handicap allowance in seconds per kilometre against an eight.
HANDICAP_PER_KM = {"single": 45, "pair": 30, "double": 28, "four": 18, "quad": 15, "eight": 0}
REFUND_TIERS = ((24 * 7, 9_000), (24 * 2, 5_000), (12, 2_500))
COX_MIN_GRAMS = 50_000
# River lines: flow in centimetres per second, wind in km/h.
FLOW_RESTRICTED_CM_S = 120
FLOW_CLOSED_CM_S = 200
WIND_RESTRICTED_KMH = 35
WIND_CLOSED_KMH = 55


def _boat_class(boat_class: str) -> str:
    if boat_class not in BOAT_CLASSES:
        raise ValidationError(f"boat_class must be one of {', '.join(BOAT_CLASSES)}")
    return boat_class


def seats_for(boat_class: str) -> int:
    """Rowing seats one boat class carries, cox not counted."""
    return SEATS[_boat_class(boat_class)]


def ballast_grams(boat_class: str, weight_grams: int) -> int:
    """Ballast a hull below its class minimum must carry."""
    if weight_grams < 1:
        raise ValidationError("weight_grams must be positive")
    return max(0, MIN_HULL_GRAMS[_boat_class(boat_class)] - weight_grams)


def span_ok(boat_class: str, span_mm: int) -> bool:
    """Whether a rigger span sits in its rig's band."""
    rig = "sculling" if _boat_class(boat_class) in SCULLING_CLASSES else "sweep"
    low, high = SPAN_MM[rig]
    return low <= span_mm <= high


def river_verdict(flow_cm_s: int, wind_kmh: int) -> str:
    """``open``, ``restricted``, or ``closed`` from flow and wind."""
    if flow_cm_s < 0 or wind_kmh < 0:
        raise ValidationError("flow and wind cannot be negative")
    if flow_cm_s >= FLOW_CLOSED_CM_S or wind_kmh >= WIND_CLOSED_KMH:
        return "closed"
    if flow_cm_s >= FLOW_RESTRICTED_CM_S or wind_kmh >= WIND_RESTRICTED_KMH:
        return "restricted"
    return "open"


def outing_fee_cents(boat_class: str, member_kind: str, minutes: int) -> int:
    """Exact outing fee: started half hours at the member share."""
    if member_kind not in MEMBER_BP:
        raise ValidationError(f"member_kind must be one of {', '.join(MEMBER_KINDS)}")
    if minutes < 1:
        raise ValidationError("outing minutes must be positive")
    blocks = -(-minutes // 30)
    base = HALF_HOUR_CENTS[_boat_class(boat_class)] * blocks
    return base * MEMBER_BP[member_kind] // 10_000


def erg_split_seconds(distance_m: int, seconds: int) -> int:
    """Split per 500 m from an erg piece, rounded up to seconds."""
    if distance_m < 100 or seconds < 1:
        raise ValidationError("erg distance and seconds must be positive")
    return -(-seconds * 500 // distance_m)


def split_believable(split_seconds: int) -> bool:
    """Whether an erg split sits inside human reach, 70 to 240."""
    return 70 <= split_seconds <= 240


def handicap_seconds(boat_class: str, distance_m: int) -> int:
    """Head-race allowance against an eight over a distance."""
    if distance_m < 1:
        raise ValidationError("distance_m must be positive")
    return HANDICAP_PER_KM[_boat_class(boat_class)] * distance_m // 1_000


def crew_average_grams(total_grams: int, rowers: int) -> int:
    """Mean rower weight in whole grams, remainder dropped."""
    if rowers < 1 or total_grams < 1:
        raise ValidationError("crew weight and rowers must be positive")
    return total_grams // rowers


def cancellation_refund_cents(fee: int, starts_at: str, cancelled_at: str) -> int:
    """Notice-ladder refund for a cancelled outing, exact cents."""
    return notice_refund_cents(fee, starts_at, cancelled_at, REFUND_TIERS)


def _check_boat(_store: Store, values: Record) -> None:
    boat_class = _boat_class(str(values["boat_class"]))
    require_computed(values, "seats", SEATS[boat_class])
    require_computed(
        values, "ballast_grams", ballast_grams(boat_class, int(values["weight_grams"]))
    )
    if not span_ok(boat_class, int(values["span_mm"])):
        raise ValidationError(f"span {values['span_mm']} mm sits outside the {boat_class} band")


def _outing_minutes(values: Record) -> int:
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    minutes = int((ends - starts).total_seconds()) // 60
    if minutes < 15 or minutes > 360:
        raise ValidationError("an outing runs between 15 minutes and six hours")
    return minutes


def _check_outing(store: Store, values: Record) -> None:
    boat = store.get("rowing_boats", int(values["boat_id"]))
    fee = outing_fee_cents(
        str(boat["boat_class"]), str(values["member_kind"]), _outing_minutes(values)
    )
    require_computed(values, "fee_cents", fee)
    if not creating(values):
        return
    if boat["status"] != "in_service":
        raise ConflictError(f"boat {boat['code']} is {boat['status']}")
    verdict = river_verdict(int(values["flow_cm_s"]), int(values["wind_kmh"]))
    if verdict == "closed":
        raise ConflictError("the river is closed at that flow and wind")
    if verdict == "restricted" and values["crew_kind"] == "novice":
        raise ConflictError("a restricted river bars novice crews")
    clash = store.overlapping(
        "rowing_outings",
        parse_ts(str(values["starts_at"])),
        parse_ts(str(values["ends_at"])),
        where={"boat_id": int(values["boat_id"])},
    )
    if clash is not None:
        raise ConflictError(f"boat {boat['code']} already out in outing #{clash['id']}")


def _check_seat(store: Store, values: Record) -> None:
    if not creating(values):
        return
    outing = store.get("rowing_outings", int(values["outing_id"]))
    if outing["status"] != "planned":
        raise ConflictError(f"outing #{outing['id']} is {outing['status']}")
    boat = store.get("rowing_boats", int(outing["boat_id"]))
    seat = int(values["seat_number"])
    if values["role"] == "cox":
        if boat["boat_class"] not in COXED_CLASSES:
            raise ValidationError(f"a {boat['boat_class']} carries no cox")
        if seat != 0:
            raise ValidationError("the cox sits in seat zero")
        if int(values["weight_grams"]) < COX_MIN_GRAMS:
            raise ValidationError("a cox under the minimum carries deadweight")
    elif not 1 <= seat <= int(boat["seats"]):
        raise ValidationError(f"seat {seat} sits outside a {boat['boat_class']}")
    taken = store.count(
        "rowing_crew",
        {"outing_id": int(values["outing_id"]), "seat_number": seat, "status": "assigned"},
    )
    if taken:
        raise ConflictError(f"seat {seat} is already filled")
    aboard = store.count(
        "rowing_crew",
        {
            "outing_id": int(values["outing_id"]),
            "rower_name": values["rower_name"],
            "status": "assigned",
        },
    )
    if aboard:
        raise ConflictError(f"{values['rower_name']} is already in this boat")


def _check_erg(_store: Store, values: Record) -> None:
    split = erg_split_seconds(int(values["distance_m"]), int(values["seconds"]))
    require_computed(values, "split_seconds", split)
    if not split_believable(split):
        raise ValidationError(f"an erg split of {split}s is not believable")


BOAT_SPEC = spec(
    "rowing_boats",
    code=text(max_length=20),
    name=text(max_length=80),
    boat_class=text(choices=BOAT_CLASSES),
    seats=count(minimum=1, maximum=8),
    weight_grams=count(minimum=1_000, maximum=300_000),
    ballast_grams=count(minimum=0, maximum=100_000),
    span_mm=count(minimum=1_000, maximum=2_500),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
    validate=_check_boat,
)
OUTING_SPEC = spec(
    "rowing_outings",
    boat_id=ref(),
    starts_at=stamp(),
    ends_at=stamp(),
    crew_kind=text(choices=CREW_KINDS),
    member_kind=text(choices=MEMBER_KINDS),
    flow_cm_s=count(minimum=0, maximum=1_000),
    wind_kmh=count(minimum=0, maximum=200),
    fee_cents=money(),
    refund_cents=money(default=0),
    status=status("planned", ("planned", "launched", "completed", "cancelled")),
    transitions={"planned": ("launched", "cancelled"), "launched": ("completed",)},
    validate=_check_outing,
)
CREW_SPEC = spec(
    "rowing_crew",
    outing_id=ref(),
    seat_number=count(minimum=0, maximum=8),
    rower_name=text(max_length=80),
    role=text(choices=("rower", "cox")),
    weight_grams=count(minimum=30_000, maximum=200_000),
    status=status("assigned", ("assigned", "withdrawn")),
    transitions={"assigned": ("withdrawn",)},
    validate=_check_seat,
)
ERG_SPEC = recorded_spec(
    "rowing_erg_tests",
    rower_name=text(max_length=80),
    distance_m=count(minimum=100, maximum=50_000),
    seconds=count(minimum=1, maximum=20_000),
    split_seconds=count(minimum=1, maximum=1_000),
    tested_at=stamp(),
    validate=_check_erg,
)


def stroke_rate_band(strokes_per_minute: int) -> str:
    """``steady``, ``threshold``, or ``sprint`` from stroke rate."""
    if strokes_per_minute < 10 or strokes_per_minute > 60:
        raise ValidationError("stroke rate sits outside rowing range")
    if strokes_per_minute < 24:
        return "steady"
    return "threshold" if strokes_per_minute < 34 else "sprint"


def drag_factor(rower_weight_grams: int) -> int:
    """Erg drag factor setting from rower weight, capped both ways."""
    if rower_weight_grams < 40_000 or rower_weight_grams > 140_000:
        raise ValidationError("rower weight sits outside erg range")
    return max(90, min(150, 60 + rower_weight_grams // 1_500))


def boat_speed_m_per_minute(split_seconds: int) -> int:
    """Boat speed in metres per minute from a 500 m split."""
    if not split_believable(split_seconds):
        raise ValidationError(f"a split of {split_seconds}s is not believable")
    return 500 * 60 // split_seconds


def quote_rowing(boat_class: str, member_kind: str, minutes: int) -> Record:
    """Exact outing fee, seats, and handicap for a stated class."""
    return {
        "boat_class": boat_class,
        "seats": seats_for(boat_class),
        "coxed": boat_class in COXED_CLASSES,
        "fee_cents": outing_fee_cents(boat_class, member_kind, minutes),
        "handicap_2000m_seconds": handicap_seconds(boat_class, 2_000),
    }


SPECS = specs_of(BOAT_SPEC, OUTING_SPEC, CREW_SPEC, ERG_SPEC)
