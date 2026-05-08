"""Domain layer for judo_club.

Constants and rules: ippon and waza-ari scoring, osaekomi hold
times, shido penalties, golden score, grades and weight
classes, fees, validators, and specs. The transactional half
lives in ``judo_club_services``.
"""

from __future__ import annotations

from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, creating, require_computed, specs_of
from rinkline.units import notice_refund_cents

GRADES = ("6th_kyu", "5th_kyu", "4th_kyu", "3rd_kyu", "2nd_kyu", "1st_kyu", "1st_dan", "2nd_dan")
# Weight classes by ceiling in kilograms, open last; exactly on
# a ceiling belongs to that class.
CLASS_CEILINGS_KG = (60, 66, 73, 81, 90, 100)
CLASS_LABELS = (*tuple(f"{ceiling}kg" for ceiling in CLASS_CEILINGS_KG), "open")
SCORE_KINDS = ("ippon", "waza_ari", "shido")
# What each score is worth on the board: an ippon ends the
# contest outright, two waza-ari combine into an ippon, and a
# shido is a penalty that never scores for its holder.
SCORE_VALUE = {"ippon": 100, "waza_ari": 10, "shido": 0}
SHIDO_LIMIT = 3
CONTEST_SECONDS = 240
# Osaekomi: a hold of twenty seconds is ippon, ten to nineteen
# is waza-ari, under ten scores nothing.
OSAEKOMI_IPPON_SECONDS = 20
OSAEKOMI_WAZA_ARI_SECONDS = 10
MEMBER_KINDS = ("member", "guest", "junior")
CONTEST_STATUSES = ("scheduled", "fighting", "finished", "cancelled")
# Mat fee by contest length band is flat per contest; the member
# share is the only scaling, in exact cents.
CONTEST_FEE_CENTS = 900
MEMBER_BP = {"member": 10_000, "guest": 15_000, "junior": 5_000}
REFUND_TIERS = ((72, 8_000), (24, 4_000), (6, 2_000))


def weight_class(bodyweight_grams: int) -> str:
    """The class a stated bodyweight fights in, ceiling inclusive."""
    if bodyweight_grams < 1:
        raise ValidationError("a judoka weighs something: bodyweight_grams must be positive")
    kilograms = bodyweight_grams / 1_000
    return next((f"{c}kg" for c in CLASS_CEILINGS_KG if kilograms <= c), "open")


def osaekomi_score(hold_seconds: int) -> str:
    """Score a hold-down earns: ippon, waza-ari, or nothing."""
    if hold_seconds < 0:
        raise ValidationError("hold_seconds cannot be negative")
    if hold_seconds >= OSAEKOMI_IPPON_SECONDS:
        return "ippon"
    if hold_seconds >= OSAEKOMI_WAZA_ARI_SECONDS:
        return "waza_ari"
    return "none"


def score_value(kind: str) -> int:
    """Board value of a score kind, for comparing contests."""
    if kind not in SCORE_VALUE:
        raise ValidationError(f"score kind must be one of {', '.join(SCORE_KINDS)}")
    return SCORE_VALUE[kind]


def contest_decided(
    ippon_one: int,
    waza_one: int,
    shido_one: int,
    ippon_two: int,
    waza_two: int,
    shido_two: int,
) -> int:
    """1 or 2 when the contest is decided, 0 while it runs.

    An ippon — thrown, held, or two waza-ari combined — wins at
    once. Three shido is hansoku-make and loses at once, even
    against a waza-ari lead, because the penalties are the
    referee's verdict on the whole contest.
    """
    if min(ippon_one, waza_one, shido_one, ippon_two, waza_two, shido_two) < 0:
        raise ValidationError("scores cannot be negative")
    if shido_one >= SHIDO_LIMIT:
        return 2
    if shido_two >= SHIDO_LIMIT:
        return 1
    if ippon_one or waza_one >= 2:
        return 1
    if ippon_two or waza_two >= 2:
        return 2
    return 0


def golden_score_winner(waza_one: int, waza_two: int, shido_one: int, shido_two: int) -> int:
    """Winner when golden score ends: first score or penalty decides.

    Called only for a contest level at full time; in golden
    score the first waza-ari wins and the first shido loses,
    which is the same arithmetic as the board with the clock
    removed.
    """
    if waza_one > waza_two:
        return 1
    if waza_two > waza_one:
        return 2
    if shido_one > shido_two:
        return 2
    if shido_two > shido_one:
        return 1
    return 0


def contest_fee_cents(member_kind: str) -> int:
    """Exact contest fee at the member share."""
    if member_kind not in MEMBER_BP:
        raise ValidationError(f"member_kind must be one of {', '.join(MEMBER_KINDS)}")
    return CONTEST_FEE_CENTS * MEMBER_BP[member_kind] // 10_000


def cancellation_refund_cents(fee: int, starts_at: str, cancelled_at: str) -> int:
    """Notice-ladder refund for a cancelled contest fee."""
    return notice_refund_cents(fee, starts_at, cancelled_at, REFUND_TIERS)


def _check_judoka(_store: Store, values: Record) -> None:
    expected = weight_class(int(values["bodyweight_grams"]))
    if values["weight_class"] != expected:
        raise ValidationError(
            f"bodyweight {values['bodyweight_grams']} g fights in {expected}, "
            f"not {values['weight_class']}"
        )


def _check_contest(store: Store, values: Record) -> None:
    if int(values["judoka_one_id"]) == int(values["judoka_two_id"]):
        raise ValidationError("a contest needs two different judoka")
    require_computed(values, "fee_cents", contest_fee_cents(str(values["member_kind"])))
    if creating(values):
        mat = store.get("judo_mats", int(values["mat_id"]))
        if mat["status"] != "in_service":
            raise ConflictError(f"mat {mat['code']} is {mat['status']}")
        classes = []
        for key in ("judoka_one_id", "judoka_two_id"):
            judoka = store.get("judo_judoka", int(values[key]))
            if judoka["status"] != "active":
                raise ConflictError(f"judoka {judoka['code']} is {judoka['status']}")
            classes.append(str(judoka["weight_class"]))
        if classes[0] != classes[1]:
            raise ValidationError(
                f"judoka fight in {classes[0]} and {classes[1]}: classes must match"
            )


def _check_score(store: Store, values: Record) -> None:
    contest = store.get("judo_contests", int(values["contest_id"]))
    scorer = int(values["judoka_id"])
    if scorer not in (int(contest["judoka_one_id"]), int(contest["judoka_two_id"])):
        raise ValidationError("the scorer is not fighting this contest")
    # A score claimed from a hold must be the score the hold
    # earns; a thrown score states no hold and is taken as given.
    hold = int(values["hold_seconds"])
    if hold:
        earned = osaekomi_score(hold)
        if earned != values["kind"]:
            raise ValidationError(f"a {hold} second hold scores {earned}, not {values['kind']}")
    if creating(values) and contest["status"] != "fighting":
        raise ConflictError(f"contest #{contest['id']} is {contest['status']}")


MAT_SPEC = spec(
    "judo_mats",
    code=text(max_length=20),
    name=text(max_length=80),
    tatami_count=count(minimum=1, maximum=200),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
)
JUDOKA_SPEC = spec(
    "judo_judoka",
    code=text(max_length=20),
    name=text(max_length=80),
    email=email(),
    grade=text(choices=GRADES),
    bodyweight_grams=count(minimum=30_000, maximum=250_000),
    weight_class=text(choices=CLASS_LABELS),
    status=status("active", ("active", "suspended", "retired")),
    unique=("code", "email"),
    transitions={"active": ("suspended", "retired"), "suspended": ("active", "retired")},
    validate=_check_judoka,
)
CONTEST_SPEC = spec(
    "judo_contests",
    mat_id=ref(),
    judoka_one_id=ref(),
    judoka_two_id=ref(),
    fee_cents=money(),
    starts_at=stamp(),
    member_kind=text(choices=MEMBER_KINDS),
    refund_cents=money(default=0),
    winner_id=count(minimum=0, maximum=10_000_000, default=0),
    golden_score=flag(),
    seconds_fought=count(minimum=0, maximum=3_600, default=0),
    status=status("scheduled", CONTEST_STATUSES),
    transitions={
        "scheduled": ("fighting", "cancelled"),
        "fighting": ("finished", "cancelled"),
    },
    validate=_check_contest,
)
SCORE_SPEC = spec(
    "judo_scores",
    contest_id=ref(),
    judoka_id=ref(),
    scored_at=stamp(),
    kind=text(choices=SCORE_KINDS),
    technique=text(max_length=60, required=False, default=""),
    at_seconds=count(minimum=0, maximum=3_600),
    hold_seconds=count(minimum=0, maximum=240, default=0),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_score,
)


def quote_judo(bodyweight_grams: int, member_kind: str, hold_seconds: int) -> Record:
    """Class, contest fee, and what a stated hold would score."""
    return {
        "weight_class": weight_class(bodyweight_grams),
        "fee_cents": contest_fee_cents(member_kind),
        "hold_score": osaekomi_score(hold_seconds),
        "contest_seconds": CONTEST_SECONDS,
        "shido_limit": SHIDO_LIMIT,
    }


SPECS = specs_of(MAT_SPEC, JUDOKA_SPEC, CONTEST_SPEC, SCORE_SPEC)
