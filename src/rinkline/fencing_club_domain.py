"""Domain layer for fencing: weapons, bouts, kit checks, and specs.

Split from ``fencing_club_services`` so the declarative half
reads separately from the transactional service functions;
``fencing_club`` wires the CLI. Weapon weights are whole grams,
blade lengths whole centimetres, and shares basis points.
"""

from __future__ import annotations

from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, require_computed, specs_of
from rinkline.units import basis_points as basis_points
from rinkline.units import grams_from_kg as grams_from_kg

WEAPONS = ("foil", "epee", "sabre")
# Maximum weapon weight grams and blade length centimetres per
# weapon, the equipment rules stated once for kit validation.
WEAPON_MAX_GRAMS = {"foil": 500, "epee": 770, "sabre": 500}
WEAPON_BLADE_CM = {"foil": 90, "epee": 90, "sabre": 88}
TARGET_HITS = {"pool": 5, "direct_elimination": 15}
BOUT_KINDS = tuple(TARGET_HITS)
FENCER_STATUSES = ("active", "suspended", "retired")
PISTE_STATUSES = ("available", "out_of_service", "retired")
COMPETITION_STATUSES = ("scheduled", "running", "complete", "cancelled")
ENTRY_STATUSES = ("entered", "checked_in", "withdrawn")
KIT_CHECK_DAYS = 180
MASK_PUNCH_MIN_GRAMS = 12_000


def bout_winner(kind: str, left_hits: int, right_hits: int) -> str:
    """Winner of a bout from hits: first to target, else ahead.

    A pool bout can end level on time and is then drawn; a direct
    elimination bout level below target has no winner yet and is
    refused rather than guessed.
    """
    if kind not in TARGET_HITS:
        raise ValidationError(f"kind must be one of {', '.join(BOUT_KINDS)}: {kind!r}")
    target = TARGET_HITS[kind]
    for name, hits in (("left_hits", left_hits), ("right_hits", right_hits)):
        if not 0 <= hits <= target:
            raise ValidationError(f"{name} must sit 0-{target}")
    if left_hits == target and right_hits == target:
        raise ValidationError("both fencers cannot reach the target")
    if left_hits > right_hits:
        return "left"
    if right_hits > left_hits:
        return "right"
    if kind == "pool":
        return "draw"
    raise ValidationError("a level elimination bout has no winner")


def card_penalty_hits(yellow_cards: int, red_cards: int) -> int:
    """Penalty hits a card count concedes to the opponent."""
    if yellow_cards < 0 or red_cards < 0:
        raise ValidationError("card counts must not be negative")
    if yellow_cards > 1:
        raise ValidationError("a second yellow is shown as red")
    return red_cards


def indicator(hits_scored: int, hits_received: int) -> int:
    """Pool indicator: hits scored minus hits received."""
    if hits_scored < 0 or hits_received < 0:
        raise ValidationError("hit counts must not be negative")
    return hits_scored - hits_received


def victory_basis_points(victories: int, bouts: int) -> int:
    """Victories as a share of bouts fenced, exact basis points."""
    return basis_points(victories, bouts, "bouts fenced")


def ranking_points(victories: int, indicator_value: int, entries: int) -> int:
    """Club ranking points from a pool result and field size."""
    if victories < 0 or entries < 1:
        raise ValidationError("victories not negative, entries positive")
    return victories * 100 + indicator_value * 5 + entries


def kit_passes(weapon: str, weight_grams: int, blade_cm: int, mask_punch_grams: int) -> bool:
    """Equipment bar: weight, blade length, and mask punch test."""
    if weapon not in WEAPON_MAX_GRAMS:
        raise ValidationError(f"weapon must be one of {', '.join(WEAPONS)}: {weapon!r}")
    return (
        weight_grams <= WEAPON_MAX_GRAMS[weapon]
        and blade_cm <= WEAPON_BLADE_CM[weapon]
        and mask_punch_grams >= MASK_PUNCH_MIN_GRAMS
    )


def entry_fee_cents(base_cents: int, weapons_entered: int) -> int:
    """Competition fee: base plus half again per extra weapon."""
    if base_cents < 0 or weapons_entered < 1:
        raise ValidationError("base_cents not negative, weapons_entered positive")
    return base_cents + (weapons_entered - 1) * base_cents // 2


def _check_competition(_store: Store, values: Record) -> None:
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "competition")


def _check_entry(store: Store, values: Record) -> None:
    competition = store.get("fencing_competitions", int(values["competition_id"]))
    fencer = store.get("fencing_fencers", int(values["fencer_id"]))
    expected = entry_fee_cents(int(competition["base_fee_cents"]), int(values["weapons_entered"]))
    require_computed(values, "fee_cents", expected)
    if not creating(values):
        return
    if competition["status"] not in ("scheduled", "running"):
        raise ConflictError(f"competition is {competition['status']}")
    if fencer["status"] != "active":
        raise ConflictError(f"fencer is {fencer['status']}")
    if str(values["weapon"]) != str(fencer["weapon"]):
        raise ConflictError(f"fencer fences {fencer['weapon']}, not {values['weapon']}")
    entered = store.count(
        "fencing_entries",
        {
            "competition_id": competition["id"],
            "status": ("entered", "checked_in"),
        },
    )
    if entered >= int(competition["capacity"]):
        raise ConflictError(f"competition is full at {competition['capacity']} entries")
    twins = store.count(
        "fencing_entries",
        {
            "competition_id": competition["id"],
            "fencer_id": fencer["id"],
            "status": ("entered", "checked_in"),
        },
    )
    if twins:
        raise ConflictError("fencer is already entered in this competition")


def _check_bout(store: Store, values: Record) -> None:
    if int(values["left_id"]) == int(values["right_id"]):
        raise ValidationError("a fencer cannot fence themselves")
    winner = bout_winner(str(values["kind"]), int(values["left_hits"]), int(values["right_hits"]))
    if str(values["winner"]) != winner:
        raise ValidationError(f"winner must be the computed {winner!r}")
    card_penalty_hits(int(values["yellow_cards"]), int(values["red_cards"]))
    if not creating(values):
        return
    competition = store.get("fencing_competitions", int(values["competition_id"]))
    if competition["status"] != "running":
        raise ConflictError(f"competition is {competition['status']}")
    piste = store.get("fencing_pistes", int(values["piste_id"]))
    if piste["status"] != "available":
        raise ConflictError(f"piste {piste['code']!r} is {piste['status']}")
    for side in ("left_id", "right_id"):
        entered = store.count(
            "fencing_entries",
            {
                "competition_id": competition["id"],
                "fencer_id": values[side],
                "status": "checked_in",
            },
        )
        if not entered:
            raise ConflictError(f"fencer {values[side]} is not checked in")


def _check_kit_check(store: Store, values: Record) -> None:
    fencer = store.get("fencing_fencers", int(values["fencer_id"]))
    expected = kit_passes(
        str(fencer["weapon"]),
        int(values["weight_grams"]),
        int(values["blade_cm"]),
        int(values["mask_punch_grams"]),
    )
    if bool(values["passed"]) != expected:
        raise ValidationError(f"passed must be the computed {1 if expected else 0}")


FENCER_SPEC = spec(
    "fencing_fencers",
    name=text(),
    email=email("email"),
    weapon=text(choices=WEAPONS),
    licence_until=stamp(),
    status=status("active", FENCER_STATUSES),
    unique=("email",),
    transitions={"active": ("suspended", "retired"), "suspended": ("active", "retired")},
)

PISTE_SPEC = spec(
    "fencing_pistes",
    code=text(max_length=20),
    length_m=count(minimum=10, maximum=20),
    conductive=flag(),
    status=status("available", PISTE_STATUSES),
    unique=("code",),
    transitions={
        "available": ("out_of_service", "retired"),
        "out_of_service": ("available", "retired"),
    },
)

COMPETITION_SPEC = spec(
    "fencing_competitions",
    title=text(max_length=60),
    weapon=text(choices=WEAPONS),
    starts_at=stamp(),
    ends_at=stamp(),
    capacity=count(minimum=2, maximum=512),
    base_fee_cents=money(),
    status=status("scheduled", COMPETITION_STATUSES),
    transitions={
        "scheduled": ("running", "cancelled"),
        "running": ("complete", "cancelled"),
    },
    validate=_check_competition,
)

ENTRY_SPEC = spec(
    "fencing_entries",
    competition_id=ref(),
    fencer_id=ref(),
    weapon=text(choices=WEAPONS),
    weapons_entered=count(minimum=1, maximum=3),
    fee_cents=money(),
    status=status("entered", ENTRY_STATUSES),
    transitions={"entered": ("checked_in", "withdrawn"), "checked_in": ("withdrawn",)},
    validate=_check_entry,
)

BOUT_SPEC = recorded_spec(
    "fencing_bouts",
    competition_id=ref(),
    piste_id=ref(),
    left_id=ref(),
    right_id=ref(),
    kind=text(choices=BOUT_KINDS),
    left_hits=count(minimum=0, maximum=15),
    right_hits=count(minimum=0, maximum=15),
    yellow_cards=count(minimum=0, maximum=1, default=0),
    red_cards=count(minimum=0, maximum=5, default=0),
    winner=text(choices=("left", "right", "draw")),
    fenced_at=stamp(),
    validate=_check_bout,
)

KIT_CHECK_SPEC = recorded_spec(
    "fencing_kit_checks",
    fencer_id=ref(),
    checked_at=stamp(),
    checker_name=text(),
    weight_grams=count(minimum=1, maximum=2_000),
    blade_cm=count(minimum=1, maximum=120),
    mask_punch_grams=count(minimum=0, maximum=100_000),
    passed=flag(),
    validate=_check_kit_check,
)

SPECS = specs_of(FENCER_SPEC, PISTE_SPEC, COMPETITION_SPEC, ENTRY_SPEC, BOUT_SPEC, KIT_CHECK_SPEC)
