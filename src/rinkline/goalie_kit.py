"""Goalie kit loans: pads, masks, blockers, and chest protectors.

Rules unique to this slice:
- Leg pads are sized by the goalie's ankle-to-knee measurement in
  exact millimetres, not by height folklore. A pad whose thigh rise
  leaves the five-hole open on the butterfly is a goal against, so
  the fit check computes the covered span and refuses a short pad.
- A mask is certified for five years from manufacture and is never
  loaned past that date, however clean the cage looks. The expiry
  is derived from the manufacture stamp the manager recorded.
- Kit comes back sweaty. A returned set is quarantined for a full
  day of drying and sanitising before it can go out again; the
  turnaround clock starts at the explicit return stamp.
- Deposits are exact cents by piece, and damage found on return
  (torn strap, cracked shell, cut palm) is charged against the
  deposit in the same transaction, never as a later surprise.
- The catalogue and the available list are viewer-safe. Loans and
  returns need an operator; adding kit, waiving damage, and the
  summary (which names borrowers) need a manager.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, flag, money, ref, spec, stamp, status, text

PIECES = ("leg_pads", "mask", "blocker", "catcher", "chest_protector", "goalie_skates")
DAMAGE_KINDS = ("torn_strap", "cracked_shell", "cut_palm", "bent_cage", "worn_toe")
MASK_CERT_YEARS = 5
DRYING_HOURS = 24
DEPOSIT_CENTS = {
    "leg_pads": 15000,
    "mask": 12000,
    "blocker": 6000,
    "catcher": 6000,
    "chest_protector": 9000,
    "goalie_skates": 8000,
}
# Thigh rise above the knee, millimetres, by pad size label.
THIGH_RISE_MM = {"junior": 90, "intermediate": 110, "senior": 130, "pro": 150}


def covered_span_mm(ankle_knee_mm: int, size_label: str) -> int:
    """Millimetres a pad covers from ankle to top of thigh rise."""
    if size_label not in THIGH_RISE_MM:
        raise ValidationError(f"size_label must be one of {', '.join(THIGH_RISE_MM)}")
    if ankle_knee_mm < 300 or ankle_knee_mm > 650:
        raise ValidationError("ankle_knee_mm must sit between 300 and 650")
    return ankle_knee_mm + THIGH_RISE_MM[size_label]


def pad_fits(ankle_knee_mm: int, pad_length_mm: int, size_label: str) -> bool:
    """True when the pad covers ankle-to-knee plus its thigh rise."""
    needed = covered_span_mm(ankle_knee_mm, size_label)
    return pad_length_mm >= needed and pad_length_mm <= needed + 60


def mask_expires_at(manufactured_at: str) -> str:
    """Certification expiry, five years after manufacture."""
    made = parse_ts(manufactured_at, "manufactured_at")
    try:
        expiry = made.replace(year=made.year + MASK_CERT_YEARS)
    except ValueError:  # 29 February manufacture, non-leap expiry year
        expiry = made.replace(year=made.year + MASK_CERT_YEARS, day=28)
    return format_ts(expiry)


def deposit_for(piece: str) -> int:
    """Exact deposit in cents for one piece of goalie kit."""
    try:
        return DEPOSIT_CENTS[piece]
    except KeyError:
        raise ValidationError(f"piece must be one of {', '.join(PIECES)}") from None


def _validate_kit(_store: Store, values: Record) -> None:
    if values["piece"] == "leg_pads" and int(values["pad_length_mm"]) == 0:
        raise ValidationError("leg pads must state pad_length_mm")
    if values["piece"] == "mask" and not values.get("manufactured_at"):
        raise ValidationError("a mask must state manufactured_at for its certification")
    if int(values["deposit_cents"]) != deposit_for(str(values["piece"])):
        raise ValidationError("deposit_cents must match the catalogue deposit for the piece")


KIT_SPEC = spec(
    "goalie_kit_items",
    code=text(max_length=20),
    piece=text(choices=PIECES),
    size_label=text(choices=tuple(THIGH_RISE_MM)),
    pad_length_mm=count(maximum=1200, default=0),
    manufactured_at=stamp(required=False),
    deposit_cents=money(),
    available_from=stamp(required=False),
    status=status("available", ("available", "on_loan", "drying", "repair", "retired")),
    unique=("code",),
    transitions={
        "available": ("on_loan", "repair", "retired"),
        "on_loan": ("drying", "repair"),
        "drying": ("available", "repair"),
        "repair": ("available", "retired"),
    },
    validate=_validate_kit,
)

LOAN_SPEC = spec(
    "goalie_kit_loans",
    kit_id=ref(),
    borrower_name=text(max_length=80),
    ankle_knee_mm=count(minimum=300, maximum=650),
    loaned_at=stamp(),
    due_at=stamp(),
    returned_at=stamp(required=False),
    deposit_held_cents=money(default=0),
    damage_cents=money(default=0),
    status=status("out", ("out", "returned", "overdue_written_off")),
    transitions={"out": ("returned", "overdue_written_off")},
)

DAMAGE_SPEC = spec(
    "goalie_kit_damage",
    loan_id=ref(),
    kind=text(choices=DAMAGE_KINDS),
    charge_cents=money(),
    found_at=stamp(),
    waived=flag(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

SPECS = {s.table: s for s in (KIT_SPEC, LOAN_SPEC, DAMAGE_SPEC)}


# -- service layer ---------------------------------------------------
def add_kit(
    store: Store,
    code: str,
    piece: str,
    size_label: str,
    pad_length_mm: int,
    manufactured_at: str | None,
) -> Record:
    """Add one piece; the deposit derives from the catalogue."""
    entry = store.create(
        "goalie_kit_items",
        {
            "code": code,
            "piece": piece,
            "size_label": size_label,
            "pad_length_mm": pad_length_mm,
            "manufactured_at": manufactured_at,
            "deposit_cents": deposit_for(piece),
        },
    )
    entry["mask_expires_at"] = mask_expires_at(manufactured_at) if manufactured_at else None
    return entry


def loan_kit(
    store: Store,
    kit_id: int,
    borrower_name: str,
    ankle_knee_mm: int,
    loaned_at: str,
    due_at: str,
) -> Record:
    """Loan one piece after fit, certification, and drying checks."""
    loaned = parse_ts(loaned_at, "loaned_at")
    if parse_ts(due_at, "due_at") <= loaned:
        raise ValidationError("due_at must fall after loaned_at")
    with store.transaction():
        kit = store.get_in("goalie_kit_items", kit_id, ("available",), "goalie kit")
        if kit["available_from"] and loaned < parse_ts(str(kit["available_from"])):
            raise ConflictError(f"kit {kit['code']} is still drying until {kit['available_from']}")
        if kit["piece"] == "leg_pads" and not pad_fits(
            ankle_knee_mm, int(kit["pad_length_mm"]), str(kit["size_label"])
        ):
            raise ConflictError(
                f"pad {kit['code']} does not cover a {ankle_knee_mm} mm ankle-to-knee"
            )
        if kit["piece"] == "mask" and loaned >= parse_ts(
            mask_expires_at(str(kit["manufactured_at"]))
        ):
            raise ConflictError(f"mask {kit['code']} certification has expired")
        entry = store.create(
            "goalie_kit_loans",
            {
                "kit_id": kit_id,
                "borrower_name": borrower_name,
                "ankle_knee_mm": ankle_knee_mm,
                "loaned_at": loaned_at,
                "due_at": due_at,
                "deposit_held_cents": int(kit["deposit_cents"]),
            },
        )
        store.update("goalie_kit_items", kit_id, {"status": "on_loan"})
    entry["covered_span_mm"] = (
        covered_span_mm(ankle_knee_mm, str(kit["size_label"]))
        if kit["piece"] == "leg_pads"
        else None
    )
    return entry


def return_kit(store: Store, loan_id: int, returned_at: str) -> Record:
    """Return a loan; the piece dries for a day before reuse."""
    returned = parse_ts(returned_at, "returned_at")
    with store.transaction():
        loan = store.get("goalie_kit_loans", loan_id)
        if loan["status"] != "out":
            raise ConflictError(f"loan #{loan_id} is {loan['status']}")
        if returned < parse_ts(str(loan["loaned_at"])):
            raise ValidationError("returned_at cannot precede loaned_at")
        damage = store.sum_field(
            "goalie_kit_damage",
            "charge_cents",
            {"loan_id": loan_id, "status": "recorded", "waived": 0},
        )
        entry = store.transition(
            "goalie_kit_loans",
            loan_id,
            "returned",
            {"returned_at": returned_at, "damage_cents": damage},
        )
        ready = format_ts(returned + timedelta(hours=DRYING_HOURS))
        store.update(
            "goalie_kit_items",
            int(loan["kit_id"]),
            {"status": "drying", "available_from": ready},
        )
    entry["deposit_refund_cents"] = max(0, int(loan["deposit_held_cents"]) - damage)
    entry["available_from"] = ready
    entry["late_minutes"] = max(
        0, int((returned - parse_ts(str(loan["due_at"]))).total_seconds() // 60)
    )
    return entry


def record_damage(
    store: Store, loan_id: int, kind: str, charge_cents: int, found_at: str
) -> Record:
    """Record damage against an open loan, capped at the deposit."""
    parse_ts(found_at, "found_at")
    with store.transaction():
        loan = store.get("goalie_kit_loans", loan_id)
        if loan["status"] != "out":
            raise ConflictError(f"loan #{loan_id} is {loan['status']}; damage is settled")
        already = store.sum_field(
            "goalie_kit_damage", "charge_cents", {"loan_id": loan_id, "status": "recorded"}
        )
        if already + charge_cents > int(loan["deposit_held_cents"]):
            raise ConflictError("damage charges cannot pass the deposit held")
        entry = store.create(
            "goalie_kit_damage",
            {"loan_id": loan_id, "kind": kind, "charge_cents": charge_cents, "found_at": found_at},
        )
    entry["damage_total_cents"] = already + charge_cents
    return entry


def release_dried(store: Store, kit_id: int, at: str) -> Record:
    """Move a dried piece back to available once its day is up."""
    moment = parse_ts(at, "at")
    kit = store.get("goalie_kit_items", kit_id)
    if kit["status"] != "drying":
        raise ConflictError(f"kit {kit['code']} is {kit['status']}, not drying")
    if kit["available_from"] and moment < parse_ts(str(kit["available_from"])):
        raise ConflictError(f"kit {kit['code']} dries until {kit['available_from']}")
    return store.update("goalie_kit_items", kit_id, {"status": "available"})


def goalie_kit_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Loans, damage, and deposits over a window, in SQL."""
    return {
        "loans": store.count_between("goalie_kit_loans", "loaned_at", start, end),
        "deposits_held_cents": store.sum_between(
            "goalie_kit_loans", "deposit_held_cents", "loaned_at", start, end
        ),
        "damage_cents": store.sum_between(
            "goalie_kit_damage", "charge_cents", "found_at", start, end, {"waived": 0}
        ),
        "damage_by_kind": store.group_counts(
            "goalie_kit_damage", "kind", window=("found_at", start, end), choices=DAMAGE_KINDS
        ),
        "kit_by_piece": store.group_counts("goalie_kit_items", "piece", choices=PIECES),
        "kit_by_status": store.group_counts(
            "goalie_kit_items",
            "status",
            choices=("available", "on_loan", "drying", "repair", "retired"),
        ),
        "out_now": store.count("goalie_kit_loans", {"status": "out"}),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    pieces=PIECES,
    damage_kinds=DAMAGE_KINDS,
    deposit_cents=DEPOSIT_CENTS,
    thigh_rise_mm=THIGH_RISE_MM,
    mask_cert_years=MASK_CERT_YEARS,
    drying_hours=DRYING_HOURS,
)
list_kit = commands.lister("goalie_kit_items", order="code", filters=("piece", "status"))
add = commands.delegate(
    add_kit, "code", "piece", "size_label", "pad_length_mm:int=0", "manufactured_at:datestr?"
)
loan = commands.delegate(
    loan_kit, "kit_id:int", "borrower_name", "ankle_knee_mm:int", "loaned_at", "due_at"
)
return_ = commands.delegate(return_kit, "id:int", "returned_at")
damage = commands.delegate(record_damage, "loan_id:int", "kind", "charge_cents:int", "found_at")
release = commands.delegate(release_dried, "id:int", "at")
summary = commands.delegate(goalie_kit_summary, "window")

COMMANDS = commands.registry(
    "goaliekit",
    ("catalogue", "Pieces, deposits, thigh rise, mask life.", catalogue),
    ("kit", "Goalie kit pieces.", list_kit),
    ("add", "Add a piece of goalie kit (manager).", add),
    ("loan", "Loan a fitted piece to a goalie.", loan),
    ("return", "Return a loan; kit dries for a day.", return_),
    ("damage", "Record damage against a loan.", damage),
    ("release", "Release dried kit back to available.", release),
    ("summary", "Goalie kit summary (manager).", summary),
)
