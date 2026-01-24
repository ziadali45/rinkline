"""Metal detecting club: fields, sweeps, and finds.

Landowner consent is the gate: no sweep or find is recorded on
a field whose consent has expired at the stated date, and the
check runs inside the recording transaction. Sweep coverage
derives from coil width, pace, and minutes with a fixed overlap
allowance, and cumulative coverage may not exceed the field
area, so the same strip cannot be claimed twice. Find shares
split by kind: treasure kinds split half with the landowner,
ordinary finds a quarter, half-up to the cent. Landowner and
finder names make registers manager-only; sweeps and finds are
operator work; catalogue and quote name nobody.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, require_computed, specs_of

FIND_KINDS = ("coin", "button", "buckle", "brooch", "hoard", "artefact", "scrap")
TREASURE_KINDS = ("hoard", "artefact")
OVERLAP_BP = 2_000
MIN_COIL_CM = 15
MAX_COIL_CM = 45
PACE_CM_PER_MINUTE = 2_400
MAX_SWEEP_MINUTES = 600


def coverage_m2(coil_cm: int, minutes: int) -> int:
    """Ground covered: coil width times pace, less overlap.

    Pace is a fixed club walking speed so coverage claims are
    comparable between detectorists; the overlap allowance stops
    adjacent passes double-counting the same soil. Exact integer
    arithmetic throughout, floored once at the end.
    """
    if not MIN_COIL_CM <= coil_cm <= MAX_COIL_CM:
        raise ValidationError(f"coil_cm must be {MIN_COIL_CM}-{MAX_COIL_CM}")
    if not 1 <= minutes <= MAX_SWEEP_MINUTES:
        raise ValidationError(f"minutes must be 1-{MAX_SWEEP_MINUTES}")
    swept_cm2 = coil_cm * PACE_CM_PER_MINUTE * minutes
    return swept_cm2 * (10_000 - OVERLAP_BP) // 10_000 // 10_000


def coverage_bp(swept_m2: int, area_m2: int) -> int:
    """Cumulative coverage of a field in basis points."""
    if area_m2 < 1:
        raise ValidationError("area_m2 must be positive")
    if swept_m2 < 0:
        raise ValidationError("swept_m2 cannot be negative")
    return swept_m2 * 10_000 // area_m2


def landowner_share_cents(kind: str, value_cents: int) -> int:
    """Landowner share: half for treasure kinds, else a quarter."""
    if kind not in FIND_KINDS:
        raise ValidationError(f"kind must be one of {', '.join(FIND_KINDS)}: {kind!r}")
    if value_cents < 0:
        raise ValidationError("value_cents cannot be negative")
    share_bp = 5_000 if kind in TREASURE_KINDS else 2_500
    return (value_cents * share_bp + 5_000) // 10_000


def consent_live(expires_at: str, at: str) -> bool:
    """Whether consent covers the stated moment, expiry inclusive."""
    return parse_ts(at, "at") <= parse_ts(expires_at, "consent_expires_at")


def _field_live(store: Store, field_id: int, at: str) -> Record:
    field = store.get("detecting_fields", field_id)
    if field["status"] != "consented":
        raise ConflictError(f"field {field['code']} is {field['status']}")
    if not consent_live(str(field["consent_expires_at"]), at):
        raise ConflictError(f"consent for field {field['code']} expired before {at}")
    return field


def _check_sweep(store: Store, values: Record) -> None:
    require_computed(
        values, "coverage_m2", coverage_m2(int(values["coil_cm"]), int(values["minutes"]))
    )
    if creating(values):
        _field_live(store, int(values["field_id"]), str(values["swept_at"]))


def _check_find(store: Store, values: Record) -> None:
    require_computed(
        values,
        "landowner_share_cents",
        landowner_share_cents(str(values["kind"]), int(values["value_cents"])),
    )
    if creating(values):
        _field_live(store, int(values["field_id"]), str(values["found_at"]))


FIELD_SPEC = spec(
    "detecting_fields",
    code=text(max_length=20),
    parish=text(max_length=60),
    area_m2=count(minimum=100, maximum=10_000_000),
    landowner_name=text(max_length=80),
    consent_expires_at=stamp(),
    status=status("consented", ("consented", "withdrawn")),
    unique=("code",),
    transitions={"consented": ("withdrawn",)},
)

SWEEP_SPEC = spec(
    "detecting_sweeps",
    field_id=ref(),
    detector_name=text(max_length=80),
    swept_at=stamp(),
    minutes=count(minimum=1, maximum=MAX_SWEEP_MINUTES),
    coil_cm=count(minimum=MIN_COIL_CM, maximum=MAX_COIL_CM),
    coverage_m2=count(maximum=10_000_000),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_check_sweep,
)

FIND_SPEC = spec(
    "detecting_finds",
    field_id=ref(),
    finder_name=text(max_length=80),
    kind=text(choices=FIND_KINDS),
    found_at=stamp(),
    value_cents=money(),
    landowner_share_cents=money(),
    status=status("recorded", ("recorded", "declared", "returned")),
    transitions={"recorded": ("declared", "returned"), "declared": ("returned",)},
    validate=_check_find,
)

SPECS = specs_of(FIELD_SPEC, SWEEP_SPEC, FIND_SPEC)


# -- service layer ---------------------------------------------------
def add_field(
    store: Store, code: str, parish: str, area_m2: int, landowner_name: str, consent_expires_at: str
) -> Record:
    """Register a field under a dated landowner consent."""
    parse_ts(consent_expires_at, "consent_expires_at")
    return store.add(
        "detecting_fields",
        code=code,
        parish=parish,
        area_m2=area_m2,
        landowner_name=landowner_name,
        consent_expires_at=consent_expires_at,
    )


def log_sweep(
    store: Store, field_id: int, detector_name: str, swept_at: str, minutes: int, coil_cm: int
) -> Record:
    """Log a sweep; cumulative coverage may not exceed the field."""
    covered = coverage_m2(coil_cm, minutes)
    with store.transaction():
        field = _field_live(store, field_id, swept_at)
        already = store.sum_field(
            "detecting_sweeps", "coverage_m2", {"field_id": field_id, "status": "recorded"}
        )
        if already + covered > int(field["area_m2"]):
            raise ConflictError(
                f"sweep would cover {already + covered} of {field['area_m2']} m2 on {field['code']}"
            )
        entry = store.add(
            "detecting_sweeps",
            field_id=field_id,
            detector_name=detector_name,
            swept_at=swept_at,
            minutes=minutes,
            coil_cm=coil_cm,
            coverage_m2=covered,
        )
    entry["field_coverage_bp"] = coverage_bp(already + covered, int(field["area_m2"]))
    return entry


def record_find(
    store: Store, field_id: int, finder_name: str, kind: str, found_at: str, value_cents: int
) -> Record:
    """Record a find; treasure kinds start declared, share derived."""
    share = landowner_share_cents(kind, value_cents)
    with store.transaction():
        _field_live(store, field_id, found_at)
        entry = store.add(
            "detecting_finds",
            field_id=field_id,
            finder_name=finder_name,
            kind=kind,
            found_at=found_at,
            value_cents=value_cents,
            landowner_share_cents=share,
            status="declared" if kind in TREASURE_KINDS else "recorded",
        )
    entry["finder_share_cents"] = value_cents - share
    return entry


def detecting_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Fields, coverage, finds, and shares in a window."""
    window = store.window(start, end)
    return {
        "fields": store.count("detecting_fields", {"status": "consented"}),
        "sweeps": window.count("detecting_sweeps", "swept_at"),
        "coverage_m2": window.total("detecting_sweeps", "coverage_m2", "swept_at"),
        "finds_by_kind": window.groups("detecting_finds", "kind", FIND_KINDS),
        "value_cents": window.total("detecting_finds", "value_cents", "found_at"),
        "landowner_share_cents": window.total(
            "detecting_finds", "landowner_share_cents", "found_at"
        ),
        "declared_finds": store.count("detecting_finds", {"status": "declared"}),
    }


def quote_detecting(
    coil_cm: int, minutes: int, area_m2: int, kind: str, value_cents: int
) -> Record:
    """Coverage and find-share verdicts for a planned outing."""
    covered = coverage_m2(coil_cm, minutes)
    return {
        "coverage_m2": covered,
        "coverage_bp": coverage_bp(covered, area_m2),
        "landowner_share_cents": landowner_share_cents(kind, value_cents),
        "treasure": kind in TREASURE_KINDS,
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    find_kinds=FIND_KINDS, treasure_kinds=TREASURE_KINDS, overlap_bp=OVERLAP_BP
)
list_fields = commands.lister("detecting_fields", order="code", filters=("parish", "status"))
list_finds = commands.lister("detecting_finds", filters=("kind", "status"))
field_add = commands.delegate(
    add_field, "code", "parish", "area_m2:int", "landowner_name", "consent_expires_at"
)
withdraw = commands.transitioner("detecting_fields", "withdrawn")
sweep = commands.delegate(
    log_sweep, "field_id:int", "detector_name", "swept_at", "minutes:int", "coil_cm:int"
)
find = commands.delegate(
    record_find, "field_id:int", "finder_name", "kind", "found_at", "value_cents:int"
)
find_return = commands.transitioner("detecting_finds", "returned")
quote = commands.delegate(
    quote_detecting, "coil_cm:int", "minutes:int", "area_m2:int", "kind", "value_cents:int"
)
summary = commands.delegate(detecting_summary, "window")

COMMANDS = commands.registry(
    "detecting",
    ("catalogue", "Find kinds and treasure split.", catalogue),
    ("quote", "Coverage and landowner share verdicts.", quote),
    ("fields", "Fields with landowner names (manager).", list_fields),
    ("finds", "Finds with finder names (manager).", list_finds),
    ("field-add", "Register a consented field (manager).", field_add),
    ("withdraw", "Withdraw a field's consent (manager).", withdraw),
    ("sweep", "Log a detector sweep.", sweep),
    ("find", "Record a find.", find),
    ("find-return", "Return a find to the landowner (manager).", find_return),
    ("summary", "Metal detecting summary (manager).", summary),
)
