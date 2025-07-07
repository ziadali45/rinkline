"""Service layer for costumes: specs, pure rules, and domain logic.

Split from ``costumes`` (figure skating costumes: hire, alteration, and cleaning) so the
declarative and transactional half reads separately from the CLI
wiring; ``costumes`` re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating

SEAM_CENTS_PER_CM = 120
FITTING_FEE_CENTS = 800
DEPOSIT_CAP_CENTS = 20_000
CLEANING_METHODS = ("hand_wash", "dry_clean", "steam", "spot_clean")
CONDITIONS = ("excellent", "good", "marked", "damaged")


def deposit_cents(replacement_cents: int) -> int:
    if replacement_cents < 1:
        raise ValidationError("replacement_cents must be at least 1")
    return min(replacement_cents, DEPOSIT_CAP_CENTS)


def alteration_cents(seam_cm: int) -> int:
    if seam_cm < 1:
        raise ValidationError("seam_cm must be at least 1")
    return FITTING_FEE_CENTS + seam_cm * SEAM_CENTS_PER_CM


def hire_cents(nights: int, nightly_cents: int) -> int:
    if nights < 1:
        raise ValidationError("nights must be at least 1")
    if nightly_cents < 0:
        raise ValidationError("nightly_cents must not be negative")
    return nights * nightly_cents


def _costume(store: Store, costume_id: int) -> Record:
    return store.get("costumes", costume_id)


def _validate_costume(_store: Store, values: Record) -> None:
    if int(values["waist_cm"]) > int(values["chest_cm"]) + 20:
        raise ValidationError("waist_cm looks mistyped against chest_cm")


def _validate_hire(store: Store, values: Record) -> None:
    if not creating(values):
        return
    costume = _costume(store, int(values["costume_id"]))
    if costume["status"] != "available":
        raise ConflictError(f"costume #{costume['id']} is {costume['status']}")
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    nights = (ends - starts).days
    if nights < 1:
        raise ValidationError("a hire runs at least one night")
    values["nights"] = nights
    values["hire_cents"] = hire_cents(nights, int(costume["nightly_cents"]))
    values["deposit_cents"] = deposit_cents(int(costume["replacement_cents"]))


def _validate_alteration(store: Store, values: Record) -> None:
    costume = _costume(store, int(values["costume_id"]))
    if values["direction"] == "let_out" and int(values["seam_cm"]) > int(
        costume["seam_allowance_cm"]
    ):
        raise ValidationError(
            f"seam allowance is {costume['seam_allowance_cm']} cm; "
            f"cannot let out {values['seam_cm']} cm"
        )
    expected = alteration_cents(int(values["seam_cm"]))
    if int(values["cost_cents"]) != expected:
        raise ValidationError(f"cost_cents must be the computed {expected}")


def _validate_cleaning(store: Store, values: Record) -> None:
    costume = _costume(store, int(values["costume_id"]))
    if costume["beaded"] and values["method"] == "dry_clean":
        raise ValidationError("beaded costumes are hand-wash only")


COSTUME_SPEC = spec(
    "costumes",
    name=text(max_length=80),
    chest_cm=count(minimum=50, maximum=160),
    waist_cm=count(minimum=40, maximum=160),
    seam_allowance_cm=count(minimum=0, maximum=20),
    beaded=count(minimum=0, maximum=1, default=0),
    nightly_cents=money(),
    replacement_cents=money(),
    status=status("available", ("available", "hired", "cleaning", "repair", "retired")),
    transitions={
        "available": ("hired", "cleaning", "repair", "retired"),
        "hired": ("available", "cleaning", "repair"),
        "cleaning": ("available", "repair"),
        "repair": ("available", "retired"),
    },
    validate=_validate_costume,
)

HIRE_SPEC = spec(
    "costume_hires",
    costume_id=ref(),
    skater_name=text(),
    starts_at=stamp(),
    ends_at=stamp(),
    nights=count(minimum=0, maximum=365, default=0),
    hire_cents=money(default=0),
    deposit_cents=money(default=0),
    condition_out=text(choices=CONDITIONS),
    condition_in=text(choices=CONDITIONS, required=False),
    returned_at=stamp(required=False),
    status=status("hired", ("hired", "returned")),
    transitions={"hired": ("returned",)},
    validate=_validate_hire,
)

ALTERATION_SPEC = spec(
    "costume_alterations",
    costume_id=ref(),
    altered_at=stamp(),
    direction=text(choices=("take_in", "let_out")),
    seam_cm=count(minimum=1, maximum=30),
    cost_cents=money(default=0),
    tailor_name=text(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_alteration,
)

CLEANING_SPEC = spec(
    "costume_cleanings",
    costume_id=ref(),
    cleaned_at=stamp(),
    method=text(choices=CLEANING_METHODS),
    cost_cents=money(default=0),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_cleaning,
)

SPECS = {s.table: s for s in (COSTUME_SPEC, HIRE_SPEC, ALTERATION_SPEC, CLEANING_SPEC)}


# -- service layer ---------------------------------------------------
def hire_costume(
    store: Store,
    costume_id: int,
    skater_name: str,
    starts_at: str,
    ends_at: str,
    condition_out: str,
) -> Record:
    """Hire a costume; price and deposit computed from the record."""
    parse_ts(starts_at, "starts_at")
    parse_ts(ends_at, "ends_at")
    with store.transaction():
        hire = store.create(
            "costume_hires",
            {
                "costume_id": costume_id,
                "skater_name": skater_name,
                "starts_at": starts_at,
                "ends_at": ends_at,
                "condition_out": condition_out,
            },
        )
        store.transition("costumes", costume_id, "hired")
    return hire


def return_costume(store: Store, hire_id: int, returned_at: str, condition_in: str) -> Record:
    """Return a costume; marked goes to cleaning, not the rail."""
    moment = parse_ts(returned_at, "returned_at")
    hire = store.get("costume_hires", hire_id)
    if moment < parse_ts(str(hire["starts_at"])):
        raise ValidationError("returned_at cannot precede starts_at")
    late_nights = max(0, (moment - parse_ts(str(hire["ends_at"]))).days)
    costume = _costume(store, int(hire["costume_id"]))
    with store.transaction():
        updated = store.transition(
            "costume_hires",
            hire_id,
            "returned",
            {"returned_at": returned_at, "condition_in": condition_in},
        )
        target = "cleaning" if condition_in in ("marked", "damaged") else "available"
        if condition_in == "damaged":
            target = "repair"
        store.transition("costumes", int(hire["costume_id"]), target)
    updated["late_nights"] = late_nights
    updated["late_cents"] = late_nights * int(costume["nightly_cents"])
    updated["costume_status"] = target
    return updated


def clean_costume(
    store: Store, costume_id: int, cleaned_at: str, method: str, cost_cents: int
) -> Record:
    """Clean a costume and return it to the rail."""
    parse_ts(cleaned_at, "cleaned_at")
    costume = _costume(store, costume_id)
    with store.transaction():
        row = store.create(
            "costume_cleanings",
            {
                "costume_id": costume_id,
                "cleaned_at": cleaned_at,
                "method": method,
                "cost_cents": cost_cents,
            },
        )
        if costume["status"] == "cleaning":
            store.transition("costumes", costume_id, "available")
    return row


def costumes_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Hires, alterations, and cleaning over a window (manager)."""
    hires = store.between("costume_hires", "starts_at", start, end)
    alterations = store.between(
        "costume_alterations",
        "altered_at",
        start,
        end,
        where={"status": "recorded"},
    )
    cleanings = store.between(
        "costume_cleanings",
        "cleaned_at",
        start,
        end,
        where={"status": "recorded"},
    )
    return {
        "costumes_available": store.count("costumes", {"status": "available"}),
        "hires": len(hires),
        "hire_cents": commands.total_cents(hires, "hire_cents"),
        "deposits_held_cents": sum(
            int(row["deposit_cents"]) for row in hires if row["status"] == "hired"
        ),
        "alterations": len(alterations),
        "alteration_cents": commands.total_cents(alterations, "cost_cents"),
        "cleanings": len(cleanings),
        "cleaning_cents": commands.total_cents(cleanings, "cost_cents"),
    }
