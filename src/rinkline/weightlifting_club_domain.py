"""Domain layer for weightlifting_club.

Constants and rules: snatch and clean-and-jerk attempts, the
declared-weight progression that never goes down, bomb-outs,
bodyweight classes with exact coefficient scoring, bar and
collar weights, fees, validators, and specs. The transactional
half lives in ``weightlifting_club_services``.
"""

from __future__ import annotations

from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, creating, require_computed, specs_of
from rinkline.units import notice_refund_cents

LIFTS = ("snatch", "clean_jerk")
ATTEMPTS_PER_LIFT = 3
# Bodyweight classes by their ceiling in whole kilograms; the
# open class carries no ceiling. A lifter exactly on a ceiling
# belongs to that class, one gram over moves up.
CLASS_CEILINGS_KG = (55, 61, 67, 73, 81, 89, 96, 102, 109)
CLASS_LABELS = (*tuple(f"{ceiling}kg" for ceiling in CLASS_CEILINGS_KG), "open")
# Coefficient per class in basis points, lighter classes lifted
# up so totals compare across the platform: score is the total
# scaled by the class coefficient, exact integer arithmetic.
CLASS_COEFFICIENT_BP = {
    "55kg": 14_200,
    "61kg": 13_100,
    "67kg": 12_300,
    "73kg": 11_600,
    "81kg": 10_900,
    "89kg": 10_400,
    "96kg": 10_000,
    "102kg": 9_700,
    "109kg": 9_400,
    "open": 9_000,
}
BAR_KINDS = ("mens", "womens", "training")
# Bar mass in whole kilograms: 20 men's, 15 women's, 10 training.
# Collars add 2.5 kg the pair and are part of every loaded total
# the platform crew checks against the declared attempt.
BAR_KG = {"mens": 20, "womens": 15, "training": 10}
COLLAR_PAIR_TENTHS_KG = 25
MEMBER_KINDS = ("member", "guest", "junior")
MEET_STATUSES = ("scheduled", "lifting", "finished", "cancelled")
ENTRY_FEE_CENTS = {"member": 1_500, "guest": 2_200, "junior": 800}
REFUND_TIERS = ((168, 9_000), (72, 5_000), (24, 2_500))


def weight_class(bodyweight_grams: int) -> str:
    """The class a stated bodyweight lifts in, ceiling inclusive."""
    if bodyweight_grams <= 0:
        raise ValidationError("bodyweight_grams must be positive")
    for ceiling in CLASS_CEILINGS_KG:
        if bodyweight_grams <= ceiling * 1_000:
            return f"{ceiling}kg"
    return "open"


def coefficient_bp(class_label: str) -> int:
    """Scoring coefficient for a class, in basis points."""
    if class_label not in CLASS_COEFFICIENT_BP:
        raise ValidationError(f"class must be one of {', '.join(CLASS_LABELS)}")
    return CLASS_COEFFICIENT_BP[class_label]


def score_points(total_kg: int, class_label: str) -> int:
    """Coefficient score for a total, exact integer arithmetic.

    A bomb-out total of zero scores zero in every class; the
    platform never ranks a lifter who made no total.
    """
    if total_kg < 0:
        raise ValidationError("total_kg cannot be negative")
    return total_kg * coefficient_bp(class_label) // 10_000


def loaded_tenths_kg(bar_kind: str, plates_tenths_kg: int) -> int:
    """What the bar actually weighs, collars included, in tenths.

    Plates are stated for both sides together; the bar and the
    collar pair are added here so a declared attempt can be
    checked against the loaded bar before the lifter is called.
    """
    if bar_kind not in BAR_KG:
        raise ValidationError(f"bar_kind must be one of {', '.join(BAR_KINDS)}")
    if plates_tenths_kg < 0:
        raise ValidationError("plates cannot be negative")
    return BAR_KG[bar_kind] * 10 + COLLAR_PAIR_TENTHS_KG + plates_tenths_kg


def next_declared_kg(previous_kg: int, succeeded: bool, declared_kg: int) -> int:
    """Check a declared next attempt against the progression rule.

    The bar never goes down: after a good lift the next attempt
    rises by at least a kilo, after a miss it may repeat the
    weight but never drop below it.
    """
    if declared_kg < 1:
        raise ValidationError("declared_kg must be at least 1")
    floor = previous_kg + 1 if succeeded else previous_kg
    if declared_kg < floor:
        raise ValidationError(f"next attempt must be at least {floor} kg after {previous_kg} kg")
    return declared_kg


def entry_fee_cents(member_kind: str) -> int:
    """Exact meet entry fee by member kind."""
    if member_kind not in ENTRY_FEE_CENTS:
        raise ValidationError(f"member_kind must be one of {', '.join(MEMBER_KINDS)}")
    return ENTRY_FEE_CENTS[member_kind]


def cancellation_refund_cents(fee: int, starts_at: str, cancelled_at: str) -> int:
    """Notice-ladder refund for a withdrawn entry fee."""
    return notice_refund_cents(fee, starts_at, cancelled_at, REFUND_TIERS)


def _check_lifter(_store: Store, values: Record) -> None:
    expected = weight_class(int(values["bodyweight_grams"]))
    if values["weight_class"] != expected:
        raise ValidationError(
            f"bodyweight {values['bodyweight_grams']} g lifts in {expected}, "
            f"not {values['weight_class']}"
        )


def _check_bar(_store: Store, values: Record) -> None:
    kind = str(values["bar_kind"])
    if int(values["bar_kg"]) != BAR_KG[kind]:
        raise ValidationError(f"a {kind} bar weighs {BAR_KG[kind]} kg")


def _check_entry(store: Store, values: Record) -> None:
    require_computed(values, "fee_cents", entry_fee_cents(str(values["member_kind"])))
    if creating(values):
        meet = store.get("wl_meets", int(values["meet_id"]))
        if meet["status"] not in ("scheduled", "lifting"):
            raise ConflictError(f"meet {meet['code']} is {meet['status']}")
        lifter = store.get("wl_lifters", int(values["lifter_id"]))
        if lifter["status"] != "active":
            raise ConflictError(f"lifter {lifter['code']} is {lifter['status']}")
        duplicate = store.count(
            "wl_entries",
            {"meet_id": int(values["meet_id"]), "lifter_id": int(values["lifter_id"])},
            exclude={"status": "withdrawn"},
        )
        if duplicate:
            raise ConflictError(f"lifter {lifter['code']} already entered this meet")


def _check_attempt(store: Store, values: Record) -> None:
    entry = store.get("wl_entries", int(values["entry_id"]))
    if not creating(values):
        return
    if entry["status"] != "entered":
        raise ConflictError(f"entry #{entry['id']} is {entry['status']}")
    lift = str(values["lift"])
    taken = store.list(
        "wl_attempts",
        where={"entry_id": int(entry["id"]), "lift": lift, "status": "recorded"},
        order="attempt_number",
    )
    if int(values["attempt_number"]) != len(taken) + 1:
        raise ValidationError(f"next {lift} attempt is number {len(taken) + 1}")
    if len(taken) >= ATTEMPTS_PER_LIFT:
        raise ConflictError(f"all {ATTEMPTS_PER_LIFT} {lift} attempts are taken")
    if lift == "clean_jerk":
        snatches = store.count(
            "wl_attempts",
            {"entry_id": int(entry["id"]), "lift": "snatch", "status": "recorded"},
        )
        if snatches < ATTEMPTS_PER_LIFT:
            raise ConflictError("the snatch finishes before the clean and jerk starts")
    if taken:
        previous = taken[-1]
        next_declared_kg(
            int(previous["weight_kg"]),
            bool(int(previous["succeeded"])),
            int(values["weight_kg"]),
        )


PLATFORM_SPEC = spec(
    "wl_platforms",
    code=text(max_length=20),
    name=text(max_length=80),
    boards_count=count(minimum=1, maximum=20),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
)
LIFTER_SPEC = spec(
    "wl_lifters",
    code=text(max_length=20),
    name=text(max_length=80),
    email=email(),
    bodyweight_grams=count(minimum=30_000, maximum=250_000),
    weight_class=text(choices=CLASS_LABELS),
    unique=("code", "email"),
    status=status("active", ("active", "suspended", "retired")),
    transitions={"active": ("suspended", "retired"), "suspended": ("active", "retired")},
    validate=_check_lifter,
)
BAR_SPEC = spec(
    "wl_bars",
    code=text(max_length=20),
    bar_kind=text(choices=BAR_KINDS),
    bar_kg=count(minimum=5, maximum=30),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
    validate=_check_bar,
)
MEET_SPEC = spec(
    "wl_meets",
    code=text(max_length=20),
    name=text(max_length=80),
    platform_id=ref(),
    starts_at=stamp(),
    status=status("scheduled", MEET_STATUSES),
    unique=("code",),
    transitions={
        "scheduled": ("lifting", "cancelled"),
        "lifting": ("finished", "cancelled"),
    },
)
ENTRY_SPEC = spec(
    "wl_entries",
    meet_id=ref(),
    lifter_id=ref(),
    member_kind=text(choices=MEMBER_KINDS),
    refund_cents=money(default=0),
    fee_cents=money(),
    best_snatch_kg=count(minimum=0, maximum=300, default=0),
    best_clean_jerk_kg=count(minimum=0, maximum=400, default=0),
    total_kg=count(minimum=0, maximum=700, default=0),
    score_points=count(minimum=0, maximum=1_000, default=0),
    status=status("entered", ("entered", "finished", "bombed_out", "withdrawn")),
    transitions={"entered": ("finished", "bombed_out", "withdrawn")},
    validate=_check_entry,
)
ATTEMPT_SPEC = spec(
    "wl_attempts",
    entry_id=ref(),
    lift=text(choices=LIFTS),
    attempt_number=count(minimum=1, maximum=3),
    lifted_at=stamp(),
    weight_kg=count(minimum=1, maximum=400),
    succeeded=flag(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_attempt,
)


def quote_weightlifting(bodyweight_grams: int, member_kind: str, total_kg: int) -> Record:
    """Class, coefficient, score, and entry fee for a lifter."""
    label = weight_class(bodyweight_grams)
    return {
        "weight_class": label,
        "coefficient_bp": coefficient_bp(label),
        "score_points": score_points(total_kg, label),
        "fee_cents": entry_fee_cents(member_kind),
        "attempts_per_lift": ATTEMPTS_PER_LIFT,
    }


SPECS = specs_of(PLATFORM_SPEC, LIFTER_SPEC, BAR_SPEC, MEET_SPEC, ENTRY_SPEC, ATTEMPT_SPEC)
