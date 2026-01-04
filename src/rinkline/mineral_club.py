"""Mineral club: specimens, scratch tests, and specimen loans.

Rules unique to this slice:
- A specimen's stated hardness is checked by scratch: the
  measured value must sit within half a Mohs step, stated in
  tenths, and its specific gravity inside the species window,
  or the specimen is quarantined in the same transaction.
- Loan deposits derive from species rarity and whole grams,
  and late fees from whole days past the stated due date,
  so neither figure is negotiated at the cabinet.
- A loaned specimen cannot be loaned or tested again until
  it returns; the return flips it back to the cabinet with
  the fee settled on the same record.
- Borrower names are sensitive: specimen and loan registers
  and the summary need a manager. Loans, returns, and tests
  are operator work; the catalogue and quote name nobody.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, specs_of, stamp, status, text

SPECIES = ("quartz", "fluorite", "calcite", "hematite", "malachite")
HARDNESS_X10 = {"quartz": 70, "fluorite": 40, "calcite": 30, "hematite": 60, "malachite": 40}
GRAVITY_WINDOW_X100 = {
    "quartz": (260, 270),
    "fluorite": (310, 320),
    "calcite": (265, 275),
    "hematite": (515, 530),
    "malachite": (390, 405),
}
DEPOSIT_CENTS_PER_GRAM = {"quartz": 4, "fluorite": 9, "calcite": 3, "hematite": 7, "malachite": 16}
SCRATCH_TOLERANCE_X10 = 5
LATE_FEE_CENTS_PER_DAY = 150


def deposit_cents(species: str, weight_grams: int) -> int:
    """Loan deposit from species rarity and whole grams."""
    if species not in DEPOSIT_CENTS_PER_GRAM:
        raise ValidationError(f"species must be one of {', '.join(SPECIES)}: {species!r}")
    if weight_grams < 1:
        raise ValidationError("weight_grams must be positive")
    return DEPOSIT_CENTS_PER_GRAM[species] * weight_grams


def scratch_ok(species: str, measured_x10: int) -> bool:
    """Whether a scratch reading sits near the stated hardness."""
    if species not in HARDNESS_X10:
        raise ValidationError(f"species must be one of {', '.join(SPECIES)}: {species!r}")
    return abs(measured_x10 - HARDNESS_X10[species]) <= SCRATCH_TOLERANCE_X10


def gravity_ok(species: str, gravity_x100: int) -> bool:
    """Whether specific gravity sits inside the species window."""
    if species not in GRAVITY_WINDOW_X100:
        raise ValidationError(f"species must be one of {', '.join(SPECIES)}: {species!r}")
    low, high = GRAVITY_WINDOW_X100[species]
    return low <= gravity_x100 <= high


def late_fee_cents(due_at: str, returned_at: str) -> int:
    """Late fee from whole days past the stated due date."""
    due = parse_ts(due_at, "due_at")
    returned = parse_ts(returned_at, "returned_at")
    days = (returned - due).days
    return max(0, days) * LATE_FEE_CENTS_PER_DAY


SPECIMEN_SPEC = spec(
    "mineral_specimens",
    code=text(max_length=20),
    species=text(choices=SPECIES),
    weight_grams=count(minimum=1, maximum=100_000),
    status=status("cabinet", ("cabinet", "on_loan", "quarantined", "retired")),
    unique=("code",),
    transitions={
        "cabinet": ("on_loan", "quarantined", "retired"),
        "on_loan": ("cabinet",),
        "quarantined": ("cabinet", "retired"),
    },
)

LOAN_SPEC = spec(
    "mineral_loans",
    specimen_id=ref(),
    borrower_name=text(max_length=80),
    loaned_at=stamp(),
    due_at=stamp(),
    returned_at=stamp(required=False),
    deposit_cents=money(),
    late_fee_cents=money(default=0),
    status=status("out", ("out", "returned", "lost")),
    transitions={"out": ("returned", "lost")},
)

TEST_SPEC = spec(
    "mineral_tests",
    specimen_id=ref(),
    tested_at=stamp(),
    tester_name=text(max_length=80),
    scratch_x10=count(maximum=100),
    gravity_x100=count(maximum=2_000),
    passed=count(maximum=1, default=0),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

SPECS = specs_of(SPECIMEN_SPEC, LOAN_SPEC, TEST_SPEC)


# -- service layer ---------------------------------------------------
def add_specimen(store: Store, code: str, species: str, weight_grams: int) -> Record:
    """Add a specimen to the cabinet with its deposit stated."""
    entry = store.add("mineral_specimens", code=code, species=species, weight_grams=weight_grams)
    entry["deposit_cents"] = deposit_cents(species, weight_grams)
    entry["hardness_x10"] = HARDNESS_X10[species]
    return entry


def loan_specimen(
    store: Store, specimen_id: int, borrower_name: str, loaned_at: str, due_at: str
) -> Record:
    """Loan a cabinet specimen; deposit derives in place."""
    loaned = parse_ts(loaned_at, "loaned_at")
    due = parse_ts(due_at, "due_at")
    require_order(loaned, due, "mineral loan")
    with store.transaction():
        specimen = store.get_in("mineral_specimens", specimen_id, ("cabinet",), "specimen")
        entry = store.add(
            "mineral_loans",
            specimen_id=specimen_id,
            borrower_name=borrower_name,
            loaned_at=loaned_at,
            due_at=due_at,
            deposit_cents=deposit_cents(str(specimen["species"]), int(specimen["weight_grams"])),
        )
        store.transition("mineral_specimens", specimen_id, "on_loan")
    return entry


def return_loan(store: Store, loan_id: int, returned_at: str) -> Record:
    """Return a loaned specimen; late fee settles on the record."""
    parse_ts(returned_at, "returned_at")
    with store.transaction():
        loan = store.get_in("mineral_loans", loan_id, ("out",), "mineral loan")
        fee = late_fee_cents(str(loan["due_at"]), returned_at)
        entry = store.transition(
            "mineral_loans",
            loan_id,
            "returned",
            {"returned_at": returned_at, "late_fee_cents": fee},
        )
        store.transition("mineral_specimens", int(loan["specimen_id"]), "cabinet")
    entry["late_fee_cents"] = fee
    return entry


def mark_lost(store: Store, loan_id: int) -> Record:
    """Mark a loan lost; the deposit stands against the loss."""
    with store.transaction():
        loan = store.get_in("mineral_loans", loan_id, ("out",), "mineral loan")
        entry = store.transition("mineral_loans", loan_id, "lost")
        store.transition("mineral_specimens", int(loan["specimen_id"]), "retired")
    entry["deposit_kept_cents"] = int(loan["deposit_cents"])
    return entry


def record_test(
    store: Store,
    specimen_id: int,
    tested_at: str,
    tester_name: str,
    scratch_x10: int,
    gravity_x100: int,
) -> Record:
    """Scratch and gravity test; a failure quarantines it."""
    parse_ts(tested_at, "tested_at")
    with store.transaction():
        specimen = store.get("mineral_specimens", specimen_id)
        if specimen["status"] in ("on_loan", "retired"):
            raise ConflictError(f"specimen {specimen['code']} is {specimen['status']}")
        species = str(specimen["species"])
        passed = scratch_ok(species, scratch_x10) and gravity_ok(species, gravity_x100)
        entry = store.add(
            "mineral_tests",
            specimen_id=specimen_id,
            tested_at=tested_at,
            tester_name=tester_name,
            scratch_x10=scratch_x10,
            gravity_x100=gravity_x100,
            passed=1 if passed else 0,
        )
        if not passed and specimen["status"] != "quarantined":
            store.transition("mineral_specimens", specimen_id, "quarantined")
        if passed and specimen["status"] == "quarantined":
            store.transition("mineral_specimens", specimen_id, "cabinet")
    entry["passed"] = 1 if passed else 0
    return entry


def mineral_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Specimens, loans, deposits, and test verdicts in a window."""
    window = store.window(start, end)
    return {
        "specimens_by_species": window.groups("mineral_specimens", "species", SPECIES),
        "loans": window.count("mineral_loans", "loaned_at"),
        "deposit_cents": window.total("mineral_loans", "deposit_cents", "loaned_at"),
        "late_fee_cents": window.total("mineral_loans", "late_fee_cents", "loaned_at"),
        "tests": window.count("mineral_tests", "tested_at"),
        "failed_tests": window.count("mineral_tests", "tested_at", passed=0),
        "cabinet_grams": store.sum_field(
            "mineral_specimens", "weight_grams", {"status": "cabinet"}
        ),
    }


def quote_mineral(species: str, weight_grams: int, scratch_x10: int, gravity_x100: int) -> Record:
    """Deposit and both identification verdicts for a specimen."""
    return {
        "deposit_cents": deposit_cents(species, weight_grams),
        "scratch_ok": scratch_ok(species, scratch_x10),
        "gravity_ok": gravity_ok(species, gravity_x100),
        "hardness_x10": HARDNESS_X10.get(species, 0),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    species=SPECIES,
    hardness_x10=HARDNESS_X10,
    deposit_cents_per_gram=DEPOSIT_CENTS_PER_GRAM,
    late_fee_cents_per_day=LATE_FEE_CENTS_PER_DAY,
)
list_specimens = commands.lister("mineral_specimens", order="code", filters=("species", "status"))
list_loans = commands.lister("mineral_loans", filters=("status",))
add = commands.delegate(add_specimen, "code", "species", "weight_grams:int")
loan = commands.delegate(loan_specimen, "specimen_id:int", "borrower_name", "loaned_at", "due_at")
return_ = commands.delegate(return_loan, "id:int", "returned_at")
lost = commands.delegate(mark_lost, "id:int")
test = commands.delegate(
    record_test,
    "specimen_id:int",
    "tested_at",
    "tester_name",
    "scratch_x10:int",
    "gravity_x100:int",
)
quote = commands.delegate(
    quote_mineral, "species", "weight_grams:int", "scratch_x10:int", "gravity_x100:int"
)
summary = commands.delegate(mineral_summary, "window")

COMMANDS = commands.registry(
    "minerals",
    ("catalogue", "Species, hardness, deposit rates.", catalogue),
    ("quote", "Deposit and identification verdicts.", quote),
    ("specimens", "Mineral specimens (manager).", list_specimens),
    ("loans", "Mineral loans (manager).", list_loans),
    ("specimen-add", "Add a specimen (manager).", add),
    ("loan", "Loan a cabinet specimen.", loan),
    ("return", "Return a loaned specimen.", return_),
    ("lost", "Mark a loan lost.", lost),
    ("test", "Scratch and gravity test.", test),
    ("summary", "Mineral club summary (manager).", summary),
)
