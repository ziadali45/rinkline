"""Domain layer for karate_club.

Constants and rules: kumite scoring by technique value with an
eight-point winning lead and senshu breaking a tie, kata judged
by five scores with the extremes trimmed away, the grade ladder
a grading may climb one rung at a time, fees, validators, and
specs. The transactional half lives in ``karate_club_services``.
"""

from __future__ import annotations

from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, creating, require_computed, specs_of
from rinkline.units import notice_refund_cents

# Technique values: a punch scores one, a body kick two, and a
# head kick or a throw with a follow-up scores the full three.
TECHNIQUE_POINTS = {"yuko": 1, "waza_ari": 2, "ippon": 3}
TECHNIQUES = tuple(TECHNIQUE_POINTS)
# An eight-point lead ends the bout early however long is left;
# senshu, the first unopposed score, decides a level bout.
WINNING_LEAD = 8
GRADES = (
    "white",
    "yellow",
    "orange",
    "green",
    "blue",
    "brown",
    "black_1",
    "black_2",
    "black_3",
)
GRADING_FEE_CENTS = {"kyu": 1_500, "dan": 4_000}
MEMBER_KINDS = ("member", "guest", "junior")
ENTRY_FEE_CENTS = {"member": 1_100, "guest": 1_700, "junior": 550}
REFUND_TIERS = ((168, 9_000), (72, 5_000), (24, 2_500))
KATA_JUDGES = 5
# Months a grade must be held before the next grading, by the
# grade being left: dan gradings space out further than kyu.
GRADING_WAIT_MONTHS = {
    "white": 3,
    "yellow": 3,
    "orange": 4,
    "green": 4,
    "blue": 6,
    "brown": 12,
    "black_1": 24,
    "black_2": 36,
}


def technique_points(kind: str) -> int:
    """Points a scoring technique carries."""
    if kind not in TECHNIQUE_POINTS:
        raise ValidationError(f"kind must be one of {', '.join(TECHNIQUES)}")
    return TECHNIQUE_POINTS[kind]


def lead_decides(aka_points: int, ao_points: int) -> bool:
    """Whether the lead has reached the early-finish line."""
    if aka_points < 0 or ao_points < 0:
        raise ValidationError("bout points cannot be negative")
    return abs(aka_points - ao_points) >= WINNING_LEAD


def bout_winner(aka_points: int, ao_points: int, senshu: str) -> str:
    """Winner at time: higher score, else senshu, else a draw.

    Senshu is stated as the corner that scored first without
    reply (``aka``, ``ao``, or empty when nobody holds it); it
    only speaks when the scores finish level.
    """
    if senshu not in ("", "aka", "ao"):
        raise ValidationError("senshu must be aka, ao, or empty")
    if aka_points > ao_points:
        return "aka"
    if ao_points > aka_points:
        return "ao"
    return senshu or "draw"


def _judge_scores(csv: str, label: str) -> tuple[int, ...]:
    parts = [part.strip() for part in csv.split(",")]
    if len(parts) != KATA_JUDGES:
        raise ValidationError(f"{label} needs {KATA_JUDGES} judge scores")
    scores: list[int] = []
    for part in parts:
        try:
            value = int(part)
        except ValueError:
            raise ValidationError(f"{label} score {part!r} is not a whole number") from None
        if not 500 <= value <= 1_000:
            raise ValidationError(f"{label} scores sit between 500 and 1000 hundredths")
        scores.append(value)
    return tuple(scores)


def trimmed_sum_hundredths(csv: str, label: str = "kata") -> int:
    """Five judge scores with the highest and lowest trimmed away.

    Trimming one extreme at each end means a single generous or
    harsh judge cannot move the result on their own; the three
    middle scores sum exactly in hundredths.
    """
    ranked = sorted(_judge_scores(csv, label))
    return sum(ranked[1:-1])


def kata_total_hundredths(technical_csv: str, athletic_csv: str) -> int:
    """Weighted kata total: technical seven parts, athletic three.

    Both halves are trimmed sums first, then weighted in exact
    integer arithmetic and floored once at the end.
    """
    technical = trimmed_sum_hundredths(technical_csv, "technical")
    athletic = trimmed_sum_hundredths(athletic_csv, "athletic")
    return (technical * 7 + athletic * 3) // 10


def next_grade(grade: str) -> str:
    """The one grade a grading may award from here."""
    if grade not in GRADES:
        raise ValidationError(f"grade must be one of {', '.join(GRADES)}")
    index = GRADES.index(grade)
    if index == len(GRADES) - 1:
        raise ValidationError(f"{grade} is the top of the ladder")
    return GRADES[index + 1]


def grading_fee_cents(to_grade: str) -> int:
    """Dan gradings cost more than kyu gradings, exactly."""
    if to_grade not in GRADES:
        raise ValidationError(f"grade must be one of {', '.join(GRADES)}")
    return GRADING_FEE_CENTS["dan" if to_grade.startswith("black") else "kyu"]


def entry_fee_cents(member_kind: str) -> int:
    """Exact bout fee by member kind."""
    for kind, fee in ENTRY_FEE_CENTS.items():
        if kind == member_kind:
            return fee
    raise ValidationError(f"member_kind must be one of {', '.join(MEMBER_KINDS)}")


def cancellation_refund_cents(fee: int, starts_at: str, cancelled_at: str) -> int:
    """Refund when a karate bout is cancelled, by notice."""
    return notice_refund_cents(fee, starts_at, cancelled_at, REFUND_TIERS)


def _check_bout(store: Store, values: Record) -> None:
    require_computed(values, "fee_cents", entry_fee_cents(str(values["member_kind"])))
    if not creating(values):
        return
    if int(values["aka_id"]) == int(values["ao_id"]):
        raise ValidationError("a karateka cannot fight themselves")
    dojo = store.get("kar_dojos", int(values["dojo_id"]))
    if dojo["status"] != "in_service":
        raise ConflictError(f"dojo {dojo['code']} is {dojo['status']}")
    for corner in ("aka_id", "ao_id"):
        fighter = store.get("kar_karateka", int(values[corner]))
        if fighter["status"] != "active":
            raise ConflictError(f"karateka {fighter['code']} is {fighter['status']}")


def _check_score(store: Store, values: Record) -> None:
    require_computed(values, "points", technique_points(str(values["kind"])))
    if not creating(values):
        return
    bout = store.get("kar_bouts", int(values["bout_id"]))
    if bout["status"] != "fighting":
        raise ConflictError(f"bout #{bout['id']} is {bout['status']}")
    if int(values["karateka_id"]) not in (int(bout["aka_id"]), int(bout["ao_id"])):
        raise ValidationError("the scorer must be one of the two corners")


def _check_kata(store: Store, values: Record) -> None:
    expected = kata_total_hundredths(
        str(values["technical_scores"]), str(values["athletic_scores"])
    )
    require_computed(values, "total_hundredths", expected)
    if creating(values):
        fighter = store.get("kar_karateka", int(values["karateka_id"]))
        if fighter["status"] != "active":
            raise ConflictError(f"karateka {fighter['code']} is {fighter['status']}")


def _check_grading(store: Store, values: Record) -> None:
    require_computed(values, "fee_cents", grading_fee_cents(str(values["to_grade"])))
    if not creating(values):
        return
    fighter = store.get("kar_karateka", int(values["karateka_id"]))
    if fighter["grade"] != values["from_grade"]:
        raise ValidationError(
            f"karateka {fighter['code']} holds {fighter['grade']}, not {values['from_grade']}"
        )
    if next_grade(str(values["from_grade"])) != values["to_grade"]:
        raise ValidationError("a grading climbs exactly one rung of the ladder")


DOJO_SPEC = spec(
    "kar_dojos",
    code=text(max_length=20),
    name=text(max_length=80),
    tatami_count=count(minimum=4, maximum=200),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
)
KARATEKA_SPEC = spec(
    "kar_karateka",
    code=text(max_length=20),
    name=text(max_length=80),
    email=email(),
    grade=text(choices=GRADES),
    status=status("active", ("active", "suspended", "retired")),
    unique=("code", "email"),
    transitions={"active": ("suspended", "retired"), "suspended": ("active", "retired")},
)
BOUT_SPEC = spec(
    "kar_bouts",
    dojo_id=ref(),
    aka_id=ref(),
    ao_id=ref(),
    starts_at=stamp(),
    member_kind=text(choices=MEMBER_KINDS),
    fee_cents=money(),
    refund_cents=money(default=0),
    aka_points=count(minimum=0, maximum=100, default=0),
    ao_points=count(minimum=0, maximum=100, default=0),
    senshu_id=count(minimum=0, maximum=1_000_000, default=0),
    winner_id=count(minimum=0, maximum=1_000_000, default=0),
    status=status("scheduled", ("scheduled", "fighting", "finished", "cancelled")),
    transitions={
        "scheduled": ("fighting", "cancelled"),
        "fighting": ("finished", "cancelled"),
    },
    validate=_check_bout,
)
SCORE_SPEC = spec(
    "kar_scores",
    bout_id=ref(),
    karateka_id=ref(),
    scored_at=stamp(),
    kind=text(choices=TECHNIQUES),
    points=count(minimum=1, maximum=3),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_score,
)
KATA_SPEC = spec(
    "kar_kata",
    karateka_id=ref(),
    performed_at=stamp(),
    technical_scores=text(max_length=60),
    athletic_scores=text(max_length=60),
    total_hundredths=count(minimum=0, maximum=5_000),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_kata,
)
GRADING_SPEC = spec(
    "kar_gradings",
    karateka_id=ref(),
    graded_at=stamp(),
    from_grade=text(choices=GRADES),
    to_grade=text(choices=GRADES),
    passed=flag(),
    fee_cents=money(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_grading,
)


def quote_karate(member_kind: str, grade: str, technical_csv: str, athletic_csv: str) -> Record:
    """Kata total, next grade, grading fee, and bout fee."""
    following = next_grade(grade)
    return {
        "kata_total_hundredths": kata_total_hundredths(technical_csv, athletic_csv),
        "next_grade": following,
        "grading_fee_cents": grading_fee_cents(following),
        "fee_cents": entry_fee_cents(member_kind),
        "winning_lead": WINNING_LEAD,
    }


SPECS = specs_of(DOJO_SPEC, KARATEKA_SPEC, BOUT_SPEC, SCORE_SPEC, KATA_SPEC, GRADING_SPEC)


def grading_wait_months(grade: str) -> int:
    """Months to hold a grade before grading again."""
    if grade == GRADES[-1]:
        raise ValidationError(f"{grade} is the top of the ladder")
    if grade not in GRADING_WAIT_MONTHS:
        raise ValidationError(f"grade must be one of {', '.join(GRADES)}")
    return GRADING_WAIT_MONTHS[grade]


def kata_band(total_hundredths: int) -> str:
    """Medal band for a trimmed kata total, exact boundaries."""
    if total_hundredths < 0:
        raise ValidationError("total_hundredths cannot be negative")
    if total_hundredths >= 2_400:
        return "gold"
    if total_hundredths >= 2_200:
        return "silver"
    if total_hundredths >= 2_000:
        return "bronze"
    return "none"
