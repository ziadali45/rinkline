"""Domain layer for boxing_club.

Constants and rules: weight classes with ceiling-inclusive
boundaries, the ten-point must system with knockdown deductions,
glove weights by class, medical suspensions that block a bout,
fees, validators, and specs. The transactional half lives in
``boxing_club_services``.
"""

from __future__ import annotations

from bisect import bisect_left
from datetime import timedelta

from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, creating, require_computed, specs_of
from rinkline.units import notice_refund_cents

# Class ceilings in whole kilograms, ceiling inclusive: a boxer
# exactly on the line makes the class, a gram over moves up.
CLASS_CEILINGS_KG = (52, 57, 60, 63, 67, 71, 75, 80, 86, 92)
CLASS_LABELS = (*tuple(f"{ceiling}kg" for ceiling in CLASS_CEILINGS_KG), "open")
# Gloves get heavier as the boxers do: ten ounces up to the
# middle classes, twelve above them, stated once per class.
GLOVE_OUNCES = {
    "52kg": 10,
    "57kg": 10,
    "60kg": 10,
    "63kg": 10,
    "67kg": 10,
    "71kg": 12,
    "75kg": 12,
    "80kg": 12,
    "86kg": 12,
    "92kg": 12,
    "open": 12,
}
GLOVE_SIZES = (10, 12, 14, 16)
BOUT_ROUNDS = (3, 4, 6, 8, 10, 12)
STOPPAGE_METHODS = ("ko", "tko", "retired", "disqualified")
BOUT_METHODS = ("", "points", "draw", *STOPPAGE_METHODS)
MEMBER_KINDS = ("member", "guest", "junior")
ENTRY_FEE_CENTS = {"member": 1_200, "guest": 1_900, "junior": 600}
REFUND_TIERS = ((168, 9_000), (72, 5_000), (24, 2_500))
# A title shot needs a winning record over at least six bouts:
# experience and wins both count, so an unbeaten novice with
# two bouts and a veteran with more losses than wins both wait.
TITLE_MINIMUM_BOUTS = 6


def weight_class(bodyweight_grams: int) -> str:
    """The class a stated bodyweight boxes in, ceiling inclusive."""
    if bodyweight_grams <= 0:
        raise ValidationError("bodyweight_grams must be positive")
    ceilings_grams = tuple(ceiling * 1_000 for ceiling in CLASS_CEILINGS_KG)
    index = bisect_left(ceilings_grams, bodyweight_grams)
    return CLASS_LABELS[index]


def glove_ounces(class_label: str) -> int:
    """Glove weight for a class, in ounces."""
    if class_label not in GLOVE_OUNCES:
        raise ValidationError(f"class must be one of {', '.join(CLASS_LABELS)}")
    return GLOVE_OUNCES[class_label]


def round_points_valid(
    red_points: int, blue_points: int, red_knockdowns: int, blue_knockdowns: int
) -> bool:
    """Whether a round card obeys the ten-point must system.

    The round winner takes ten and the loser nine, less one
    further point for each knockdown the winner scored: one
    knockdown makes it 10-8, two make it 10-7. An even round
    is 10-10 and only stands when neither boxer went down,
    because a knockdown round cannot be scored level.
    """
    if red_knockdowns < 0 or blue_knockdowns < 0:
        return False
    if red_points == 10 and blue_points == 10:
        return red_knockdowns == 0 and blue_knockdowns == 0
    if red_points == 10:
        return blue_points == 9 - red_knockdowns and blue_knockdowns == 0
    if blue_points == 10:
        return red_points == 9 - blue_knockdowns and red_knockdowns == 0
    return False


def decision_winner(red_total: int, blue_total: int) -> str:
    """Points decision from the summed cards: red, blue, or draw."""
    if red_total < 0 or blue_total < 0:
        raise ValidationError("card totals cannot be negative")
    if red_total > blue_total:
        return "red"
    if blue_total > red_total:
        return "blue"
    return "draw"


def entry_fee_cents(member_kind: str) -> int:
    """Exact bout fee by member kind."""
    fee = ENTRY_FEE_CENTS.get(member_kind)
    if fee is None:
        raise ValidationError(f"member_kind must be one of {', '.join(MEMBER_KINDS)}")
    return fee


def cancellation_refund_cents(fee: int, starts_at: str, cancelled_at: str) -> int:
    """Refund when a bout is cancelled, by notice given."""
    return notice_refund_cents(fee, starts_at, cancelled_at, REFUND_TIERS)


def _check_boxer(_store: Store, values: Record) -> None:
    expected = weight_class(int(values["bodyweight_grams"]))
    if values["weight_class"] != expected:
        raise ValidationError(
            f"bodyweight {values['bodyweight_grams']} g boxes at {expected}, "
            f"not {values['weight_class']}"
        )


def latest_medical(store: Store, boxer_id: int) -> Record | None:
    """Newest recorded medical for a boxer, one bounded SQL row."""
    rows = store.list(
        "box_medicals",
        where={"boxer_id": boxer_id, "status": "recorded"},
        order="checked_at",
        descending=True,
        limit=1,
    )
    return rows[0] if rows else None


def _medical_block(store: Store, boxer_id: int, starts_at: str) -> str | None:
    """Why a boxer's latest medical bars this bout, if it does."""
    medical = latest_medical(store, boxer_id)
    if medical is None:
        return "has no medical on file"
    if not int(medical["cleared"]):
        return "was not cleared at the last medical"
    suspension_end = parse_ts(str(medical["checked_at"]), "checked_at") + timedelta(
        days=int(medical["suspension_days"])
    )
    if parse_ts(starts_at, "starts_at") < suspension_end:
        return "is still under medical suspension"
    return None


def _check_bout(store: Store, values: Record) -> None:
    require_computed(values, "fee_cents", entry_fee_cents(str(values["member_kind"])))
    if int(values["rounds_scheduled"]) not in BOUT_ROUNDS:
        raise ValidationError(f"rounds_scheduled must be one of {BOUT_ROUNDS}")
    if not creating(values):
        return
    if int(values["red_id"]) == int(values["blue_id"]):
        raise ValidationError("a boxer cannot box themselves")
    ring = store.get("box_rings", int(values["ring_id"]))
    if ring["status"] != "in_service":
        raise ConflictError(f"ring {ring['code']} is {ring['status']}")
    corners = []
    for corner in ("red_id", "blue_id"):
        boxer = store.get("box_boxers", int(values[corner]))
        corners.append(boxer)
        if boxer["status"] != "active":
            raise ConflictError(f"boxer {boxer['code']} is {boxer['status']}")
        block = _medical_block(store, int(boxer["id"]), str(values["starts_at"]))
        if block:
            raise ConflictError(f"boxer {boxer['code']} {block}")
    if corners[0]["weight_class"] != corners[1]["weight_class"]:
        raise ValidationError(
            f"corners must share a class: {corners[0]['weight_class']} "
            f"against {corners[1]['weight_class']}"
        )


def _check_round(store: Store, values: Record) -> None:
    if not round_points_valid(
        int(values["red_points"]),
        int(values["blue_points"]),
        int(values["red_knockdowns"]),
        int(values["blue_knockdowns"]),
    ):
        raise ValidationError("round card breaks the ten-point must system")
    if not creating(values):
        return
    bout = store.get("box_bouts", int(values["bout_id"]))
    if bout["status"] != "boxing":
        raise ConflictError(f"bout #{bout['id']} is {bout['status']}")
    taken = store.count("box_rounds", {"bout_id": int(values["bout_id"]), "status": "recorded"})
    if int(values["round_number"]) != taken + 1:
        raise ValidationError(f"next round is number {taken + 1}")
    if taken >= int(bout["rounds_scheduled"]):
        raise ConflictError("every scheduled round is already scored")


RING_SPEC = spec(
    "box_rings",
    code=text(max_length=20),
    name=text(max_length=80),
    canvas_cm=count(minimum=400, maximum=800),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
)
BOXER_SPEC = spec(
    "box_boxers",
    code=text(max_length=20),
    name=text(max_length=80),
    email=email(),
    bodyweight_grams=count(minimum=35_000, maximum=200_000),
    weight_class=text(choices=CLASS_LABELS),
    status=status("active", ("active", "suspended", "retired")),
    unique=("code", "email"),
    transitions={"active": ("suspended", "retired"), "suspended": ("active", "retired")},
    validate=_check_boxer,
)
GLOVE_SPEC = spec(
    "box_gloves",
    code=text(max_length=20),
    weight_ounces=count(minimum=8, maximum=20),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
)
MEDICAL_SPEC = spec(
    "box_medicals",
    boxer_id=ref(),
    checked_at=stamp(),
    cleared=flag(),
    suspension_days=count(minimum=0, maximum=365, default=0),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)
BOUT_SPEC = spec(
    "box_bouts",
    ring_id=ref(),
    red_id=ref(),
    blue_id=ref(),
    rounds_scheduled=count(minimum=1, maximum=12),
    starts_at=stamp(),
    member_kind=text(choices=MEMBER_KINDS),
    fee_cents=money(),
    refund_cents=money(default=0),
    winner_id=count(minimum=0, maximum=1_000_000, default=0),
    method=text(choices=BOUT_METHODS, required=False, default=""),
    red_total=count(minimum=0, maximum=120, default=0),
    blue_total=count(minimum=0, maximum=120, default=0),
    status=status("scheduled", ("scheduled", "boxing", "finished", "cancelled")),
    transitions={
        "scheduled": ("boxing", "cancelled"),
        "boxing": ("finished", "cancelled"),
    },
    validate=_check_bout,
)
ROUND_SPEC = spec(
    "box_rounds",
    bout_id=ref(),
    round_number=count(minimum=1, maximum=12),
    scored_at=stamp(),
    red_points=count(minimum=0, maximum=10),
    blue_points=count(minimum=0, maximum=10),
    red_knockdowns=count(minimum=0, maximum=5, default=0),
    blue_knockdowns=count(minimum=0, maximum=5, default=0),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_round,
)


def quote_boxing(bodyweight_grams: int, member_kind: str, rounds_scheduled: int) -> Record:
    """Class, glove weight, and bout fee for a stated boxer."""
    if rounds_scheduled not in BOUT_ROUNDS:
        raise ValidationError(f"rounds_scheduled must be one of {BOUT_ROUNDS}")
    label = weight_class(bodyweight_grams)
    return {
        "weight_class": label,
        "glove_ounces": glove_ounces(label),
        "rounds_scheduled": rounds_scheduled,
        "fee_cents": entry_fee_cents(member_kind),
    }


SPECS = specs_of(RING_SPEC, BOXER_SPEC, GLOVE_SPEC, MEDICAL_SPEC, BOUT_SPEC, ROUND_SPEC)


def title_eligible(wins: int, bouts_finished: int) -> bool:
    """Whether a record earns a title shot in this club."""
    if wins < 0 or bouts_finished < wins:
        raise ValidationError("wins cannot pass bouts finished")
    return bouts_finished >= TITLE_MINIMUM_BOUTS and wins * 2 > bouts_finished


def rounds_won(red_points: tuple[int, ...], blue_points: tuple[int, ...]) -> tuple[int, int]:
    """Rounds taken by each corner from the two card columns."""
    if len(red_points) != len(blue_points):
        raise ValidationError("both corners need a score for every round")
    red = sum(1 for mine, theirs in zip(red_points, blue_points, strict=True) if mine > theirs)
    blue = sum(1 for mine, theirs in zip(red_points, blue_points, strict=True) if theirs > mine)
    return red, blue
