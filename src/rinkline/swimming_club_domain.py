"""Domain layer for swimming_club.

Constants and rules: strokes and distances, entry-time seeding
into lanes, split arithmetic in centiseconds, place points,
qualifying standards, fees, validators, and specs. The
transactional half lives in ``swimming_club_services``.
"""

from __future__ import annotations

from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, creating, require_computed, specs_of
from rinkline.units import notice_refund_cents

STROKES = ("freestyle", "backstroke", "breaststroke", "butterfly", "medley")
DISTANCES_M = (50, 100, 200, 400, 800, 1_500)
POOL_LENGTHS_M = (25, 50)
MEMBER_KINDS = ("member", "guest", "junior")
GALA_STATUSES = ("scheduled", "racing", "finished", "cancelled")
# Place points for a final, first place first; beyond eighth a
# swimmer scores nothing however close the touch was.
PLACE_POINTS = (9, 7, 6, 5, 4, 3, 2, 1)
# Entry fee by distance band in cents: sprint, middle, distance.
FEE_BANDS = ((100, 450), (400, 600), (1_500, 800))
MEMBER_BP = {"member": 10_000, "guest": 14_000, "junior": 6_000}
REFUND_TIERS = ((120, 8_000), (48, 4_000), (12, 2_000))
# Qualifying standard per stroke for the 100 m, centiseconds;
# other distances scale from it by the distance ratio, so the
# table stays one honest column instead of thirty typed numbers.
QUALIFYING_100M_CS = {
    "freestyle": 6_200,
    "backstroke": 6_800,
    "breaststroke": 7_400,
    "butterfly": 6_600,
    "medley": 7_000,
}


def lane_order(lanes: int) -> tuple[int, ...]:
    """Seeding order of lanes, fastest swimmer first.

    The fastest seed takes the middle lane and the rest fan out
    alternately: eight lanes seed 4, 5, 3, 6, 2, 7, 1, 8.
    """
    if lanes < 1 or lanes > 10:
        raise ValidationError("lanes must be 1-10")
    middle = (lanes + 1) // 2
    order = [middle]
    step = 1
    while len(order) < lanes:
        if middle + step <= lanes:
            order.append(middle + step)
        if len(order) < lanes and middle - step >= 1:
            order.append(middle - step)
        step += 1
    return tuple(order)


def seed_lane(seed_rank: int, lanes: int) -> int:
    """Lane for the swimmer ranked ``seed_rank`` (1 is fastest)."""
    order = lane_order(lanes)
    if not 1 <= seed_rank <= lanes:
        raise ValidationError(f"seed_rank must be 1-{lanes}")
    return order[seed_rank - 1]


def place_points(place: int) -> int:
    """Team points for a finishing place, zero beyond eighth."""
    if place < 1:
        raise ValidationError("place must be at least 1")
    return PLACE_POINTS[place - 1] if place <= len(PLACE_POINTS) else 0


def qualifying_cs(stroke: str, distance_m: int) -> int:
    """Qualifying standard in centiseconds for an event.

    Scaled from the 100 m standard by distance, with a fatigue
    allowance of two percent per doubling folded in as exact
    integer arithmetic: a 200 m standard is not merely twice a
    100 m one, because nobody holds sprint pace that long.
    """
    if stroke not in QUALIFYING_100M_CS:
        raise ValidationError(f"stroke must be one of {', '.join(STROKES)}")
    if distance_m not in DISTANCES_M:
        raise ValidationError("distance_m must be 50, 100, 200, 400, 800, or 1500")
    base = QUALIFYING_100M_CS[stroke] * distance_m // 100
    doublings = {50: 0, 100: 0, 200: 1, 400: 2, 800: 3, 1_500: 4}[distance_m]
    return base * (100 + 2 * doublings) // 100


def splits_total_cs(split_cs: tuple[int, ...]) -> int:
    """Sum of split times; every split must be a real swim."""
    if not split_cs:
        raise ValidationError("a result needs at least one split")
    if any(split <= 0 for split in split_cs):
        raise ValidationError("split times must be positive")
    return sum(split_cs)


def lengths_for(distance_m: int, pool_length_m: int) -> int:
    """Pool lengths an event covers; the distance must divide."""
    if pool_length_m not in POOL_LENGTHS_M:
        raise ValidationError("pool_length_m must be 25 or 50")
    if distance_m not in DISTANCES_M:
        raise ValidationError("distance_m must be 50, 100, 200, 400, 800, or 1500")
    if distance_m % pool_length_m:
        raise ValidationError(f"{distance_m} m does not divide a {pool_length_m} m pool")
    return distance_m // pool_length_m


def entry_fee_cents(distance_m: int, member_kind: str) -> int:
    """Exact entry fee: distance band at the member share."""
    if distance_m not in DISTANCES_M:
        raise ValidationError("distance_m must be 50, 100, 200, 400, 800, or 1500")
    if member_kind not in MEMBER_BP:
        raise ValidationError(f"member_kind must be one of {', '.join(MEMBER_KINDS)}")
    for ceiling, fee in FEE_BANDS:
        if distance_m <= ceiling:
            return fee * MEMBER_BP[member_kind] // 10_000
    raise AssertionError("fee bands cover every distance")  # pragma: no cover


def cancellation_refund_cents(fee: int, starts_at: str, cancelled_at: str) -> int:
    """Notice-ladder refund for a withdrawn entry fee."""
    return notice_refund_cents(fee, starts_at, cancelled_at, REFUND_TIERS)


def _check_pool(_store: Store, values: Record) -> None:
    if int(values["length_m"]) not in POOL_LENGTHS_M:
        raise ValidationError("pool length must be 25 or 50 m")


def _check_entry(store: Store, values: Record) -> None:
    require_computed(
        values,
        "fee_cents",
        entry_fee_cents(int(values["distance_m"]), str(values["member_kind"])),
    )
    if creating(values):
        gala = store.get("swim_galas", int(values["gala_id"]))
        if gala["status"] not in ("scheduled", "racing"):
            raise ConflictError(f"gala {gala['code']} is {gala['status']}")
        swimmer = store.get("swim_swimmers", int(values["swimmer_id"]))
        if swimmer["status"] != "active":
            raise ConflictError(f"swimmer {swimmer['code']} is {swimmer['status']}")
        pool = store.get("swim_pools", int(gala["pool_id"]))
        lengths_for(int(values["distance_m"]), int(pool["length_m"]))
        duplicate = store.count(
            "swim_entries",
            {
                "gala_id": int(values["gala_id"]),
                "swimmer_id": int(values["swimmer_id"]),
                "stroke": values["stroke"],
                "distance_m": int(values["distance_m"]),
            },
            exclude={"status": "withdrawn"},
        )
        if duplicate:
            raise ConflictError(f"swimmer {swimmer['code']} already entered this event")


def _check_result(store: Store, values: Record) -> None:
    entry = store.get("swim_entries", int(values["entry_id"]))
    # Splits are stored comma-joined centiseconds; the total on
    # the row must be their exact sum, never a typed time that
    # disagrees with the lengths the timekeeper recorded.
    splits = tuple(int(part) for part in str(values["splits_cs"]).split(",") if part)
    if int(values["disqualified"]):
        if not str(values["dq_reason"]).strip():
            raise ValidationError("a disqualification needs its reason")
        require_computed(values, "points", 0)
    else:
        require_computed(values, "total_cs", splits_total_cs(splits))
        require_computed(values, "points", place_points(int(values["place"])))
    if creating(values):
        if entry["status"] != "entered":
            raise ConflictError(f"entry #{entry['id']} is {entry['status']}")
        gala = store.get("swim_galas", int(entry["gala_id"]))
        if gala["status"] != "racing":
            raise ConflictError(f"gala {gala['code']} is {gala['status']}")


POOL_SPEC = spec(
    "swim_pools",
    code=text(max_length=20),
    name=text(max_length=80),
    length_m=count(minimum=10, maximum=100),
    lanes=count(minimum=1, maximum=10),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
    validate=_check_pool,
)
SWIMMER_SPEC = spec(
    "swim_swimmers",
    code=text(max_length=20),
    name=text(max_length=80),
    email=email(),
    squad=text(max_length=40),
    status=status("active", ("active", "suspended", "retired")),
    unique=("code", "email"),
    transitions={"active": ("suspended", "retired"), "suspended": ("active", "retired")},
)
GALA_SPEC = spec(
    "swim_galas",
    code=text(max_length=20),
    name=text(max_length=80),
    pool_id=ref(),
    starts_at=stamp(),
    status=status("scheduled", GALA_STATUSES),
    unique=("code",),
    transitions={"scheduled": ("racing", "cancelled"), "racing": ("finished", "cancelled")},
)
ENTRY_SPEC = spec(
    "swim_entries",
    gala_id=ref(),
    swimmer_id=ref(),
    stroke=text(choices=STROKES),
    distance_m=count(minimum=50, maximum=1_500),
    member_kind=text(choices=MEMBER_KINDS),
    entry_time_cs=count(minimum=0, maximum=1_000_000, default=0),
    heat_number=count(minimum=0, maximum=99, default=0),
    lane=count(minimum=0, maximum=10, default=0),
    fee_cents=money(),
    refund_cents=money(default=0),
    status=status("entered", ("entered", "finished", "withdrawn")),
    transitions={"entered": ("finished", "withdrawn")},
    validate=_check_entry,
)
RESULT_SPEC = spec(
    "swim_results",
    entry_id=ref(),
    raced_at=stamp(),
    place=count(minimum=1, maximum=99),
    splits_cs=text(max_length=200),
    total_cs=count(minimum=0, maximum=1_000_000),
    points=count(minimum=0, maximum=9, default=0),
    disqualified=flag(),
    dq_reason=text(max_length=120, required=False, default=""),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_result,
)


def quote_swimming(stroke: str, distance_m: int, member_kind: str, lanes: int) -> Record:
    """Entry fee, qualifying standard, and the fastest seed's lane."""
    return {
        "stroke": stroke,
        "distance_m": distance_m,
        "fee_cents": entry_fee_cents(distance_m, member_kind),
        "qualifying_cs": qualifying_cs(stroke, distance_m),
        "fastest_lane": seed_lane(1, lanes),
    }


SPECS = specs_of(POOL_SPEC, SWIMMER_SPEC, GALA_SPEC, ENTRY_SPEC, RESULT_SPEC)
