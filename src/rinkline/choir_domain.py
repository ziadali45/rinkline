"""Domain layer for the choir: voices, pieces, rehearsals, and specs.

Split from ``choir_services`` so the declarative half reads
separately from the transactional service functions; ``choir``
wires the CLI. Durations are whole seconds, attendance and voice
balance shares are basis points, and money is integer cents.
"""

from __future__ import annotations

from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, specs_of
from rinkline.units import basis_points as basis_points

VOICE_PARTS = ("soprano", "alto", "tenor", "bass")
# Comfortable written range per part in whole semitones from the
# part's lowest note, stated once for audition validation.
PART_RANGE_SEMITONES = {"soprano": 24, "alto": 21, "tenor": 22, "bass": 21}
SINGER_STATUSES = ("active", "resting", "left")
REHEARSAL_STATUSES = ("scheduled", "held", "cancelled")
PIECE_LANGUAGES = ("english", "latin", "german", "french", "welsh", "other")
PERFORMANCE_STATUSES = ("scheduled", "performed", "cancelled")
COPY_STATUSES = ("available", "issued", "lost", "retired")
MAX_REHEARSAL_MINUTES = 240
ELIGIBILITY_BP = 7_500
INTERVAL_SECONDS = 1_200
APPLAUSE_SECONDS_PER_PIECE = 30


def audition_passes(part: str, range_semitones: int, sight_reading_bp: int) -> bool:
    """Audition bar: most of the part's range, sight-reading half."""
    if part not in PART_RANGE_SEMITONES:
        raise ValidationError(f"part must be one of {', '.join(VOICE_PARTS)}: {part!r}")
    if not 0 <= sight_reading_bp <= 10_000:
        raise ValidationError("sight_reading_bp must sit 0-10000")
    return range_semitones * 4 >= PART_RANGE_SEMITONES[part] * 3 and sight_reading_bp >= 5_000


def attendance_basis_points(attended: int, held: int) -> int:
    """Rehearsals attended as a share of those held, exact bp."""
    return basis_points(attended, held, "rehearsals held")


def performance_eligible(attended: int, held: int) -> bool:
    """A singer performs after three quarters of rehearsals."""
    return held > 0 and attendance_basis_points(attended, held) >= ELIGIBILITY_BP


def programme_seconds(piece_seconds: list[int], interval: bool) -> int:
    """Concert length: pieces, applause gaps, optional interval."""
    if not piece_seconds:
        raise ValidationError("a programme needs at least one piece")
    if any(seconds < 1 for seconds in piece_seconds):
        raise ValidationError("piece seconds must be positive")
    total = sum(piece_seconds) + APPLAUSE_SECONDS_PER_PIECE * len(piece_seconds)
    return total + INTERVAL_SECONDS if interval else total


def balance_basis_points(part_counts: dict[str, int]) -> dict[str, int]:
    """Each voice part's share of the choir, exact basis points."""
    total = sum(part_counts.get(part, 0) for part in VOICE_PARTS)
    if total < 1:
        raise ValidationError("a choir needs at least one singer")
    return {part: part_counts.get(part, 0) * 10_000 // total for part in VOICE_PARTS}


def weakest_part(part_counts: dict[str, int]) -> str:
    """The part furthest below an even quarter of the choir."""
    shares = balance_basis_points(part_counts)
    return min(VOICE_PARTS, key=lambda part: shares[part])


def ticket_fee_cents(base_cents: int, pieces: int, interval: bool) -> int:
    """Ticket price by programme length, interval adding a fifth."""
    if base_cents < 0 or pieces < 1:
        raise ValidationError("base_cents not negative, pieces positive")
    fee = base_cents + pieces * 50
    return fee * 6 // 5 if interval else fee


def _check_rehearsal(_store: Store, values: Record) -> None:
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    require_order(starts, ends, "rehearsal")
    minutes = int((ends - starts).total_seconds()) // 60
    if minutes > MAX_REHEARSAL_MINUTES:
        raise ValidationError(f"a rehearsal runs at most {MAX_REHEARSAL_MINUTES} minutes")


def _check_attendance(store: Store, values: Record) -> None:
    rehearsal = store.get("choir_rehearsals", int(values["rehearsal_id"]))
    singer = store.get("choir_singers", int(values["singer_id"]))
    if not creating(values):
        return
    if rehearsal["status"] == "cancelled":
        raise ConflictError("rehearsal is cancelled")
    if singer["status"] != "active":
        raise ConflictError(f"singer is {singer['status']}")
    marked = store.count(
        "choir_attendance",
        {
            "rehearsal_id": rehearsal["id"],
            "singer_id": singer["id"],
            "status": "recorded",
        },
    )
    if marked:
        raise ConflictError("singer is already marked for this rehearsal")


def _check_programme_item(store: Store, values: Record) -> None:
    performance = store.get("choir_performances", int(values["performance_id"]))
    store.get("choir_pieces", int(values["piece_id"]))
    if not creating(values):
        return
    if performance["status"] != "scheduled":
        raise ConflictError(f"performance is {performance['status']}")
    items = store.list(
        "choir_programme_items",
        where={"performance_id": performance["id"], "status": "recorded"},
    )
    if any(int(row["piece_id"]) == int(values["piece_id"]) for row in items):
        raise ConflictError("piece is already in this programme")
    if any(int(row["position"]) == int(values["position"]) for row in items):
        raise ConflictError(f"programme position {values['position']} is taken")


def _check_copy_issue(store: Store, values: Record) -> None:
    piece = store.get("choir_pieces", int(values["piece_id"]))
    store.get("choir_singers", int(values["singer_id"]))
    if not creating(values):
        return
    issued = store.count(
        "choir_copy_issues",
        {"piece_id": piece["id"], "status": "recorded", "returned": 0},
    )
    if issued >= int(piece["copies"]):
        raise ConflictError(f"all {piece['copies']} copies of {piece['title']!r} are issued")
    held = store.count(
        "choir_copy_issues",
        {
            "piece_id": piece["id"],
            "singer_id": values["singer_id"],
            "status": "recorded",
            "returned": 0,
        },
    )
    if held:
        raise ConflictError("singer already holds a copy of this piece")


SINGER_SPEC = spec(
    "choir_singers",
    name=text(),
    email=email("email"),
    part=text(choices=VOICE_PARTS),
    range_semitones=count(minimum=1, maximum=36),
    sight_reading_bp=count(minimum=0, maximum=10_000),
    joined_at=stamp(),
    status=status("active", SINGER_STATUSES),
    unique=("email",),
    transitions={"active": ("resting", "left"), "resting": ("active", "left")},
)

REHEARSAL_SPEC = spec(
    "choir_rehearsals",
    title=text(max_length=60),
    starts_at=stamp(),
    ends_at=stamp(),
    venue_label=text(max_length=60),
    conductor_name=text(),
    status=status("scheduled", REHEARSAL_STATUSES),
    transitions={"scheduled": ("held", "cancelled")},
    validate=_check_rehearsal,
)

ATTENDANCE_SPEC = recorded_spec(
    "choir_attendance",
    rehearsal_id=ref(),
    singer_id=ref(),
    present=flag(),
    validate=_check_attendance,
)

PIECE_SPEC = spec(
    "choir_pieces",
    title=text(max_length=80),
    composer=text(max_length=60),
    language=text(choices=PIECE_LANGUAGES),
    duration_seconds=count(minimum=30, maximum=7_200),
    difficulty=count(minimum=1, maximum=5),
    copies=count(minimum=0, maximum=500),
    status=status("available", ("available", "retired")),
    transitions={"available": ("retired",), "retired": ("available",)},
)

PERFORMANCE_SPEC = spec(
    "choir_performances",
    title=text(max_length=60),
    starts_at=stamp(),
    venue_label=text(max_length=60),
    base_ticket_cents=money(),
    interval=flag(),
    status=status("scheduled", PERFORMANCE_STATUSES),
    transitions={"scheduled": ("performed", "cancelled")},
)

PROGRAMME_ITEM_SPEC = recorded_spec(
    "choir_programme_items",
    performance_id=ref(),
    piece_id=ref(),
    position=count(minimum=1, maximum=60),
    validate=_check_programme_item,
)

COPY_ISSUE_SPEC = recorded_spec(
    "choir_copy_issues",
    piece_id=ref(),
    singer_id=ref(),
    issued_at=stamp(),
    returned=flag(),
    validate=_check_copy_issue,
)

SPECS = specs_of(
    SINGER_SPEC,
    REHEARSAL_SPEC,
    ATTENDANCE_SPEC,
    PIECE_SPEC,
    PERFORMANCE_SPEC,
    PROGRAMME_ITEM_SPEC,
    COPY_ISSUE_SPEC,
)
