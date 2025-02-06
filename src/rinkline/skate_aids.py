"""Skate aids: learner frames, allocations, cleaning, and repairs.

Rules unique to this slice:
- An aid is sized to the skater: the handle should sit between
  55% and 70% of the skater's height in centimetres. The
  recommendation computes the band exactly and the allocation
  refuses an aid outside it, because a frame a child hangs from
  teaches hanging, not skating.
- One aid, one skater at a time: allocations for the same aid may
  not overlap (back-to-back is fine), and a damaged or retired
  aid cannot be allocated at all. Allocation names the session
  label, never the child's name — the desk knows who has it, the
  register does not need to.
- Every return needs a clean before the next allocation: an aid
  whose last allocation ended after its last cleaning is refused
  until a cleaning is recorded. Handles are the shared surface;
  the rule is mechanical, not a poster.
- Damage takes the aid out of service in the same transaction as
  the repair record opens; it returns only when the repair is
  completed with the fix named. Repair cost is exact cents.
- Aid list and sizing are viewer-safe. Allocations and cleaning
  need an operator; adding aids, repairs, and the summary need a
  manager.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text

AID_KINDS = ("penguin", "seal", "frame", "walker", "sledge")
CLEANING_METHODS = ("wipe", "spray", "wash", "disinfect")
HANDLE_MIN_PCT = 55
HANDLE_MAX_PCT = 70


def handle_band_cm(skater_height_cm: int) -> tuple[int, int]:
    """Handle-height band in whole centimetres for a skater."""
    if not 60 <= skater_height_cm <= 220:
        raise ValidationError("skater_height_cm must be 60-220")
    return (
        skater_height_cm * HANDLE_MIN_PCT // 100,
        skater_height_cm * HANDLE_MAX_PCT // 100,
    )


def aid_fits(handle_height_cm: int, skater_height_cm: int) -> bool:
    """True when the handle sits inside the sizing band."""
    low, high = handle_band_cm(skater_height_cm)
    return low <= handle_height_cm <= high


def _validate_allocation(store: Store, values: Record) -> None:
    aid = store.get("skate_aids", int(values["aid_id"]))
    if aid["status"] != "available" and "id" not in values:
        raise ConflictError(f"aid {aid['code']} is {aid['status']}")
    if not aid_fits(int(aid["handle_height_cm"]), int(values["skater_height_cm"])):
        low, high = handle_band_cm(int(values["skater_height_cm"]))
        raise ValidationError(
            f"handle {aid['handle_height_cm']} cm is outside the {low}-{high} cm band"
        )
    starts = parse_ts(str(values["starts_at"]), "starts_at")
    ends = parse_ts(str(values["ends_at"]), "ends_at")
    if ends <= starts:
        raise ValidationError("ends_at must be after starts_at")


AID_SPEC = spec(
    "skate_aids",
    code=text(max_length=20),
    kind=text(choices=AID_KINDS),
    handle_height_cm=count(minimum=30, maximum=160),
    max_skater_kg=count(minimum=10, maximum=150),
    status=status("available", ("available", "damaged", "retired")),
    unique=("code",),
    transitions={"available": ("damaged", "retired"), "damaged": ("available", "retired")},
)

ALLOCATION_SPEC = spec(
    "aid_allocations",
    aid_id=ref(),
    session_label=text(max_length=80),
    skater_height_cm=count(minimum=60, maximum=220),
    starts_at=stamp(),
    ends_at=stamp(),
    returned_at=stamp(required=False),
    status=status("allocated", ("allocated", "returned", "void")),
    transitions={"allocated": ("returned", "void")},
    validate=_validate_allocation,
)

CLEANING_SPEC = spec(
    "aid_cleanings",
    aid_id=ref(),
    cleaned_at=stamp(),
    method=text(choices=CLEANING_METHODS),
    cleaner_name=text(max_length=80),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

REPAIR_SPEC = spec(
    "aid_repairs",
    aid_id=ref(),
    reported_at=stamp(),
    fault=text(max_length=200),
    fix=text(max_length=200, required=False, default=""),
    cost_cents=money(default=0),
    completed_at=stamp(required=False),
    status=status("open", ("open", "completed", "void")),
    transitions={"open": ("completed", "void")},
)

SPECS = {s.table: s for s in (AID_SPEC, ALLOCATION_SPEC, CLEANING_SPEC, REPAIR_SPEC)}


# -- service layer ---------------------------------------------------
def allocate_aid(
    store: Store,
    aid_id: int,
    session_label: str,
    skater_height_cm: int,
    starts_at: str,
    ends_at: str,
) -> Record:
    """Allocate a clean, correctly sized aid for one session."""
    starts = parse_ts(starts_at, "starts_at")
    ends = parse_ts(ends_at, "ends_at")
    with store.transaction():
        aid = store.get("skate_aids", aid_id)
        for row in store.list("aid_allocations", where={"aid_id": aid_id, "status": "allocated"}):
            if parse_ts(str(row["starts_at"])) < ends and starts < parse_ts(str(row["ends_at"])):
                raise ConflictError(f"aid {aid['code']} is already allocated then")
        last_return = store.latest(
            "aid_allocations", where={"aid_id": aid_id, "status": "returned"}, order="ends_at"
        )
        if last_return is not None:
            last_clean = store.latest(
                "aid_cleanings", where={"aid_id": aid_id, "status": "recorded"}, order="cleaned_at"
            )
            if last_clean is None or parse_ts(str(last_clean["cleaned_at"])) < parse_ts(
                str(last_return["ends_at"])
            ):
                raise ConflictError(f"aid {aid['code']} needs a clean before reallocation")
        entry = store.create(
            "aid_allocations",
            {
                "aid_id": aid_id,
                "session_label": session_label,
                "skater_height_cm": skater_height_cm,
                "starts_at": starts_at,
                "ends_at": ends_at,
            },
        )
    low, high = handle_band_cm(skater_height_cm)
    entry["handle_band_cm"] = [low, high]
    return entry


def return_aid(store: Store, allocation_id: int, returned_at: str) -> Record:
    """Return an aid; the cleaning clock starts from here."""
    allocation = store.get("aid_allocations", allocation_id)
    if allocation["status"] != "allocated":
        raise ConflictError(f"allocation #{allocation_id} is {allocation['status']}")
    if parse_ts(returned_at, "returned_at") < parse_ts(str(allocation["starts_at"])):
        raise ValidationError("returned_at is before the allocation started")
    return store.transition(
        "aid_allocations", allocation_id, "returned", {"returned_at": returned_at}
    )


def report_damage(store: Store, aid_id: int, reported_at: str, fault: str) -> Record:
    """Open a repair and sideline the aid in one transaction."""
    parse_ts(reported_at, "reported_at")
    with store.transaction():
        aid = store.get("skate_aids", aid_id)
        if aid["status"] == "retired":
            raise ConflictError(f"aid {aid['code']} is retired")
        entry = store.create(
            "aid_repairs", {"aid_id": aid_id, "reported_at": reported_at, "fault": fault}
        )
        if aid["status"] == "available":
            store.transition("skate_aids", aid_id, "damaged")
    entry["aid_status"] = store.get("skate_aids", aid_id)["status"]
    return entry


def complete_repair(
    store: Store, repair_id: int, fix: str, cost_cents: int, completed_at: str
) -> Record:
    """Complete a repair with the fix named; the aid returns."""
    if not fix.strip():
        raise ValidationError("a completed repair must name the fix")
    parse_ts(completed_at, "completed_at")
    with store.transaction():
        repair = store.get("aid_repairs", repair_id)
        if repair["status"] != "open":
            raise ConflictError(f"repair #{repair_id} is {repair['status']}")
        entry = store.transition(
            "aid_repairs",
            repair_id,
            "completed",
            {"fix": fix, "cost_cents": cost_cents, "completed_at": completed_at},
        )
        aid = store.get("skate_aids", int(repair["aid_id"]))
        open_repairs = store.count("aid_repairs", {"aid_id": repair["aid_id"], "status": "open"})
        if aid["status"] == "damaged" and open_repairs == 0:
            store.transition("skate_aids", int(repair["aid_id"]), "available")
    entry["aid_status"] = store.get("skate_aids", int(repair["aid_id"]))["status"]
    return entry


def aids_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Allocations, cleaning, damage, and repair cost."""
    return {
        "allocations": store.count_between("aid_allocations", "starts_at", start, end),
        "returned": store.count_between(
            "aid_allocations", "starts_at", start, end, {"status": "returned"}
        ),
        "cleanings": store.count_between("aid_cleanings", "cleaned_at", start, end),
        "cleanings_by_method": store.group_counts(
            "aid_cleanings",
            "method",
            window=("cleaned_at", start, end),
            choices=CLEANING_METHODS,
        ),
        "repairs_opened": store.count_between("aid_repairs", "reported_at", start, end),
        "repair_cost_cents": store.sum_between(
            "aid_repairs", "cost_cents", "reported_at", start, end
        ),
        "aids_available": store.count("skate_aids", {"status": "available"}),
        "aids_damaged": store.count("skate_aids", {"status": "damaged"}),
        "aids_by_kind": store.group_counts(
            "skate_aids", "kind", where={"status": "available"}, choices=AID_KINDS
        ),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    aid_kinds=AID_KINDS,
    cleaning_methods=CLEANING_METHODS,
    handle_min_pct=HANDLE_MIN_PCT,
    handle_max_pct=HANDLE_MAX_PCT,
)
add_aid = commands.creator("skate_aids", ("code", "kind", "handle_height_cm", "max_skater_kg"))
list_aids = commands.lister("skate_aids", order="code", filters=("kind", "status"))
record_cleaning = commands.creator(
    "aid_cleanings", ("aid_id", "cleaned_at", "method", "cleaner_name")
)
retire_aid = commands.dated_transitioner("skate_aids", "retired")
allocate = commands.delegate(
    allocate_aid, "aid_id:int", "session_label", "skater_height_cm:int", "starts_at", "ends_at"
)
return_ = commands.delegate(return_aid, "id:int", "returned_at")
damage = commands.delegate(report_damage, "aid_id:int", "reported_at", "fault")
repair_done = commands.delegate(
    complete_repair, "id:int", "fix", "cost_cents:int=0", "completed_at"
)
summary = commands.delegate(aids_summary, "window")

COMMANDS = commands.registry(
    "skateaids",
    ("catalogue", "Aid kinds and sizing band.", catalogue),
    ("aid-add", "Add a skate aid (manager).", add_aid),
    ("aids", "Skate aids.", list_aids),
    ("aid-retire", "Retire an aid (manager).", retire_aid),
    ("allocate", "Allocate an aid for a session.", allocate),
    ("return", "Return an allocated aid.", return_),
    ("clean", "Record a cleaning.", record_cleaning),
    ("damage", "Report damage (manager).", damage),
    ("repair-complete", "Complete a repair (manager).", repair_done),
    ("summary", "Skate aids summary (manager).", summary),
)
