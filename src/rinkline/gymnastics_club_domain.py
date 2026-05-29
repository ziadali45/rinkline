"""Domain layer for gymnastics_club.

Constants and rules: the four all-around apparatus, difficulty
caps by level, execution scored down from ten, neutral penalties
in exact tenths, entry fees, validators, and specs. Scores are
hundredths of a point throughout, so a routine total is exact
integer arithmetic and never a rounded float. The transactional
half lives in ``gymnastics_club_services``.
"""

from __future__ import annotations

from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, creating, require_computed, specs_of
from rinkline.units import notice_refund_cents

APPARATUS = ("floor", "vault", "bars", "beam")
LEVELS = ("novice", "intermediate", "advanced")
# Difficulty ceiling per level in hundredths: a novice routine
# may not declare more than 4.00 of difficulty however cleanly it
# is performed, and the cap is checked against the gymnast's
# registered level, not the level claimed on the day.
DIFFICULTY_CAP_HUNDREDTHS = {"novice": 400, "intermediate": 550, "advanced": 650}
EXECUTION_START_HUNDREDTHS = 1_000
# Neutral penalties (stepping out, overtime) come in whole
# tenths; a penalty of 0.15 is a typing error, not a deduction.
PENALTY_STEP_HUNDREDTHS = 10
MEMBER_KINDS = ("member", "guest", "junior")
MEET_STATUSES = ("scheduled", "competing", "finished", "cancelled")
ENTRY_FEE_CENTS = {"member": 1_800, "guest": 2_600, "junior": 900}
REFUND_TIERS = ((168, 9_000), (72, 5_000), (24, 2_500))
# A team total counts its best three all-around entries, so a
# fourth gymnast can cover a fall without dragging the team down.
TEAM_COUNTING_ENTRIES = 3
# All-around medal bands by level in hundredths: the gold line
# rises with the difficulty cap, so a novice gold and an
# advanced gold are honest about the routines behind them.
MEDAL_BANDS_HUNDREDTHS = {
    "novice": (4_200, 3_800, 3_400),
    "intermediate": (4_800, 4_400, 4_000),
    "advanced": (5_400, 5_000, 4_600),
}


def difficulty_cap_hundredths(level: str) -> int:
    """Declared-difficulty ceiling for a level, in hundredths."""
    if level not in DIFFICULTY_CAP_HUNDREDTHS:
        raise ValidationError(f"level must be one of {', '.join(LEVELS)}")
    return DIFFICULTY_CAP_HUNDREDTHS[level]


def routine_score_hundredths(
    difficulty_hundredths: int, execution_hundredths: int, penalty_hundredths: int
) -> int:
    """One routine's score: difficulty plus execution, less penalty.

    Execution is what remains of the starting ten after the
    judges' deductions, so it sits between zero and a thousand
    hundredths; the penalty then comes off the combined score
    and the result floors at zero rather than going negative.
    """
    if difficulty_hundredths < 0:
        raise ValidationError("difficulty_hundredths cannot be negative")
    if not 0 <= execution_hundredths <= EXECUTION_START_HUNDREDTHS:
        raise ValidationError("execution_hundredths must sit between 0 and 1000")
    if penalty_hundredths < 0 or penalty_hundredths % PENALTY_STEP_HUNDREDTHS:
        raise ValidationError("penalty_hundredths must be a whole number of tenths")
    combined = difficulty_hundredths + execution_hundredths - penalty_hundredths
    return max(combined, 0)


def all_around_hundredths(routine_scores: tuple[int, ...]) -> int:
    """Sum of the four apparatus scores, complete sets only."""
    if len(routine_scores) != len(APPARATUS):
        raise ValidationError(f"an all-around total needs {len(APPARATUS)} routines")
    if any(score < 0 for score in routine_scores):
        raise ValidationError("routine scores cannot be negative")
    return sum(routine_scores)


def team_total_hundredths(entry_totals: tuple[int, ...]) -> int:
    """Best three entry totals; fewer entries simply sum what stands."""
    if any(total < 0 for total in entry_totals):
        raise ValidationError("entry totals cannot be negative")
    ranked = sorted(entry_totals, reverse=True)
    return sum(ranked[:TEAM_COUNTING_ENTRIES])


def entry_fee_cents(member_kind: str) -> int:
    """Exact meet entry fee by member kind."""
    try:
        return ENTRY_FEE_CENTS[member_kind]
    except KeyError:
        raise ValidationError(f"member_kind must be one of {', '.join(MEMBER_KINDS)}") from None


def cancellation_refund_cents(fee: int, starts_at: str, cancelled_at: str) -> int:
    """Refund when a gymnast withdraws, by notice given."""
    return notice_refund_cents(fee, starts_at, cancelled_at, REFUND_TIERS)


def _check_entry(store: Store, values: Record) -> None:
    require_computed(values, "fee_cents", entry_fee_cents(str(values["member_kind"])))
    if not creating(values):
        return
    meet = store.get("gym_meets", int(values["meet_id"]))
    if meet["status"] not in ("scheduled", "competing"):
        raise ConflictError(f"meet {meet['code']} is {meet['status']}")
    gymnast = store.get("gym_gymnasts", int(values["gymnast_id"]))
    if gymnast["status"] != "active":
        raise ConflictError(f"gymnast {gymnast['code']} is {gymnast['status']}")
    team = store.get("gym_teams", int(values["team_id"]))
    if team["status"] != "active":
        raise ConflictError(f"team {team['code']} is {team['status']}")
    if team["level"] != gymnast["level"]:
        raise ValidationError(
            f"gymnast {gymnast['code']} competes at {gymnast['level']}, "
            f"not in a {team['level']} team"
        )
    duplicate = store.count(
        "gym_entries",
        {"meet_id": int(values["meet_id"]), "gymnast_id": int(values["gymnast_id"])},
        exclude={"status": "withdrawn"},
    )
    if duplicate:
        raise ConflictError(f"gymnast {gymnast['code']} already entered this meet")


def _check_routine(store: Store, values: Record) -> None:
    expected = routine_score_hundredths(
        int(values["difficulty_hundredths"]),
        int(values["execution_hundredths"]),
        int(values["penalty_hundredths"]),
    )
    require_computed(values, "score_hundredths", expected)
    if not creating(values):
        return
    entry = store.get("gym_entries", int(values["entry_id"]))
    if entry["status"] != "entered":
        raise ConflictError(f"entry #{entry['id']} is {entry['status']}")
    gymnast = store.get("gym_gymnasts", int(entry["gymnast_id"]))
    cap = difficulty_cap_hundredths(str(gymnast["level"]))
    if int(values["difficulty_hundredths"]) > cap:
        raise ValidationError(
            f"a {gymnast['level']} routine declares at most {cap} hundredths of difficulty"
        )
    repeated = store.count(
        "gym_routines",
        {
            "entry_id": int(values["entry_id"]),
            "apparatus": str(values["apparatus"]),
            "status": "recorded",
        },
    )
    if repeated:
        raise ConflictError(f"the {values['apparatus']} routine is already recorded")


APPARATUS_SPEC = spec(
    "gym_apparatus",
    code=text(max_length=20),
    name=text(max_length=80),
    apparatus_kind=text(choices=APPARATUS),
    mat_thickness_mm=count(minimum=50, maximum=400),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
)
GYMNAST_SPEC = spec(
    "gym_gymnasts",
    code=text(max_length=20),
    name=text(max_length=80),
    email=email(),
    level=text(choices=LEVELS),
    status=status("active", ("active", "suspended", "retired")),
    unique=("code", "email"),
    transitions={"active": ("suspended", "retired"), "suspended": ("active", "retired")},
)
TEAM_SPEC = spec(
    "gym_teams",
    code=text(max_length=20),
    name=text(max_length=80),
    level=text(choices=LEVELS),
    status=status("active", ("active", "suspended", "retired")),
    unique=("code",),
    transitions={"active": ("suspended", "retired"), "suspended": ("active", "retired")},
)
MEET_SPEC = spec(
    "gym_meets",
    code=text(max_length=20),
    name=text(max_length=80),
    starts_at=stamp(),
    status=status("scheduled", MEET_STATUSES),
    unique=("code",),
    transitions={
        "scheduled": ("competing", "cancelled"),
        "competing": ("finished", "cancelled"),
    },
)
ENTRY_SPEC = spec(
    "gym_entries",
    meet_id=ref(),
    gymnast_id=ref(),
    team_id=ref(),
    member_kind=text(choices=MEMBER_KINDS),
    fee_cents=money(),
    refund_cents=money(default=0),
    total_hundredths=count(minimum=0, maximum=10_000, default=0),
    status=status("entered", ("entered", "finished", "withdrawn")),
    transitions={"entered": ("finished", "withdrawn")},
    validate=_check_entry,
)
ROUTINE_SPEC = spec(
    "gym_routines",
    entry_id=ref(),
    apparatus=text(choices=APPARATUS),
    performed_at=stamp(),
    difficulty_hundredths=count(minimum=0, maximum=1_000),
    execution_hundredths=count(minimum=0, maximum=1_000),
    penalty_hundredths=count(minimum=0, maximum=500),
    score_hundredths=count(minimum=0, maximum=2_000),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_routine,
)


def quote_gymnastics(
    level: str,
    member_kind: str,
    difficulty_hundredths: int,
    execution_hundredths: int,
    penalty_hundredths: int,
) -> Record:
    """Cap, routine score, and entry fee for a stated routine."""
    cap = difficulty_cap_hundredths(level)
    if difficulty_hundredths > cap:
        raise ValidationError(f"a {level} routine declares at most {cap} hundredths")
    return {
        "level": level,
        "difficulty_cap_hundredths": cap,
        "score_hundredths": routine_score_hundredths(
            difficulty_hundredths, execution_hundredths, penalty_hundredths
        ),
        "fee_cents": entry_fee_cents(member_kind),
        "apparatus": list(APPARATUS),
    }


SPECS = specs_of(APPARATUS_SPEC, GYMNAST_SPEC, TEAM_SPEC, MEET_SPEC, ENTRY_SPEC, ROUTINE_SPEC)


def medal_band(level: str, total_hundredths: int) -> str:
    """Gold, silver, bronze, or none for an all-around total."""
    if level not in MEDAL_BANDS_HUNDREDTHS:
        raise ValidationError(f"level must be one of {', '.join(LEVELS)}")
    if total_hundredths < 0:
        raise ValidationError("total_hundredths cannot be negative")
    gold, silver, bronze = MEDAL_BANDS_HUNDREDTHS[level]
    if total_hundredths >= gold:
        return "gold"
    if total_hundredths >= silver:
        return "silver"
    if total_hundredths >= bronze:
        return "bronze"
    return "none"
