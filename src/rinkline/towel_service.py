"""Towel service: gym towels, laundry weights, and loss charges.

Rules unique to this slice:
- Towels are counted out and counted back, and the laundry is
  weighed in exact grams dry. A load that comes back light is
  towels walking away in kit bags, and the shortfall is computed
  from the stated dry weight per towel, not argued about.
- Wash temperature is a hygiene rule, not a preference: loads
  wash at 60.0 C or hotter, stated in tenths, and a cooler load
  is recorded as a failed wash that must be rerun.
- Each towel survives a stated number of washes before the pile
  goes thin. Batches retire by wash count, so the count lives
  on the batch and increments per load in the same transaction.
- Loss is charged at replacement cost in exact cents against the
  member or team that signed the towels out; the charge derives
  from the count, never typed in by hand.
- The catalogue and batch list are viewer-safe. Issue, return,
  and laundry need an operator; buying batches, loss money,
  and the summary need a manager.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text

TOWEL_KINDS = ("gym", "shower", "ice_side", "physio")
DRY_GRAMS = {"gym": 180, "shower": 420, "ice_side": 150, "physio": 300}
REPLACEMENT_CENTS = {"gym": 450, "shower": 900, "ice_side": 350, "physio": 700}
WASH_FLOOR_TENTHS_C = 600
BATCH_WASH_LIMIT = 120
WEIGHT_TOLERANCE_BPS = 300


def expected_dry_grams(kind: str, towels: int) -> int:
    """Dry laundry weight for a stated count of one kind."""
    if kind not in DRY_GRAMS:
        raise ValidationError(f"kind must be one of {', '.join(TOWEL_KINDS)}")
    if towels < 0:
        raise ValidationError("towels cannot be negative")
    return DRY_GRAMS[kind] * towels


def weight_shortfall_towels(kind: str, towels: int, weighed_grams: int) -> int:
    """Whole towels missing from a weighed load, past tolerance."""
    expected = expected_dry_grams(kind, towels)
    tolerance = expected * WEIGHT_TOLERANCE_BPS // 10_000
    if weighed_grams >= expected - tolerance:
        return 0
    return (expected - tolerance - weighed_grams) // DRY_GRAMS[kind]


def loss_charge_cents(kind: str, missing: int) -> int:
    """Replacement charge for missing towels, exact cents."""
    if kind not in REPLACEMENT_CENTS:
        raise ValidationError(f"kind must be one of {', '.join(TOWEL_KINDS)}")
    if missing < 0:
        raise ValidationError("missing cannot be negative")
    return REPLACEMENT_CENTS[kind] * missing


BATCH_SPEC = spec(
    "towel_batches",
    code=text(max_length=20),
    kind=text(choices=TOWEL_KINDS),
    bought=count(minimum=1, maximum=100_000),
    on_hand=count(maximum=100_000),
    washes=count(maximum=100_000, default=0),
    status=status("in_service", ("in_service", "laundry", "retired")),
    unique=("code",),
    transitions={
        "in_service": ("laundry", "retired"),
        "laundry": ("in_service", "retired"),
    },
)

ISSUE_SPEC = spec(
    "towel_issues",
    batch_id=ref(),
    signed_out_to=text(max_length=80),
    issued=count(minimum=1, maximum=10_000),
    returned=count(maximum=10_000, default=0),
    issued_at=stamp(),
    returned_at=stamp(required=False),
    loss_cents=money(default=0),
    status=status("out", ("out", "returned", "written_off")),
    transitions={"out": ("returned", "written_off")},
)

LOAD_SPEC = spec(
    "towel_laundry_loads",
    batch_id=ref(),
    washed_at=stamp(),
    towels=count(minimum=1, maximum=10_000),
    weighed_grams=count(maximum=10_000_000),
    wash_tenths_c=count(minimum=0, maximum=1000),
    passed=count(maximum=1, default=0),
    status=status("recorded", ("recorded", "rerun", "void")),
    transitions={"recorded": ("rerun", "void")},
)

SPECS = {s.table: s for s in (BATCH_SPEC, ISSUE_SPEC, LOAD_SPEC)}


# -- service layer ---------------------------------------------------
def buy_batch(store: Store, code: str, kind: str, bought: int) -> Record:
    """Buy a towel batch; dry weight derives from the catalogue."""
    entry = store.create(
        "towel_batches",
        {"code": code, "kind": kind, "bought": bought, "on_hand": bought},
    )
    entry["dry_grams_each"] = DRY_GRAMS[kind]
    entry["replacement_cents_each"] = REPLACEMENT_CENTS[kind]
    return entry


def issue_towels(
    store: Store, batch_id: int, signed_out_to: str, issued: int, issued_at: str
) -> Record:
    """Sign towels out against a named member or team."""
    parse_ts(issued_at, "issued_at")
    with store.transaction():
        batch = store.get_in("towel_batches", batch_id, ("in_service",), "towel batch")
        if issued > int(batch["on_hand"]):
            raise ConflictError(f"batch {batch['code']} holds {batch['on_hand']}")
        entry = store.create(
            "towel_issues",
            {
                "batch_id": batch_id,
                "signed_out_to": signed_out_to,
                "issued": issued,
                "issued_at": issued_at,
            },
        )
        store.update("towel_batches", batch_id, {"on_hand": int(batch["on_hand"]) - issued})
    entry["on_hand_after"] = int(batch["on_hand"]) - issued
    return entry


def return_towels(store: Store, issue_id: int, returned: int, returned_at: str) -> Record:
    """Return towels; the missing count is charged at replacement."""
    parse_ts(returned_at, "returned_at")
    with store.transaction():
        issue = store.get("towel_issues", issue_id)
        if issue["status"] != "out":
            raise ConflictError(f"towel issue #{issue_id} is {issue['status']}")
        if returned > int(issue["issued"]):
            raise ValidationError("more towels returned than were issued")
        batch = store.get("towel_batches", int(issue["batch_id"]))
        missing = int(issue["issued"]) - returned
        charge = loss_charge_cents(str(batch["kind"]), missing)
        entry = store.transition(
            "towel_issues",
            issue_id,
            "returned",
            {"returned": returned, "returned_at": returned_at, "loss_cents": charge},
        )
        store.update(
            "towel_batches",
            int(batch["id"]),
            {"on_hand": int(batch["on_hand"]) + returned, "status": "laundry"},
        )
    entry["missing"] = missing
    entry["loss_cents"] = charge
    return entry


def wash_load(
    store: Store,
    batch_id: int,
    washed_at: str,
    towels: int,
    weighed_grams: int,
    wash_tenths_c: int,
) -> Record:
    """Wash a load; cool washes fail and thin batches retire."""
    parse_ts(washed_at, "washed_at")
    with store.transaction():
        batch = store.get("towel_batches", batch_id)
        if batch["status"] == "retired":
            raise ConflictError(f"batch {batch['code']} is retired")
        passed = wash_tenths_c >= WASH_FLOOR_TENTHS_C
        entry = store.create(
            "towel_laundry_loads",
            {
                "batch_id": batch_id,
                "washed_at": washed_at,
                "towels": towels,
                "weighed_grams": weighed_grams,
                "wash_tenths_c": wash_tenths_c,
                "passed": 1 if passed else 0,
                "status": "recorded" if passed else "rerun",
            },
        )
        washes = int(batch["washes"]) + (1 if passed else 0)
        store.update(
            "towel_batches",
            batch_id,
            {
                "washes": washes,
                "status": "retired" if washes >= BATCH_WASH_LIMIT else "in_service",
            },
        )
    entry["shortfall_towels"] = weight_shortfall_towels(str(batch["kind"]), towels, weighed_grams)
    entry["washes_after"] = washes
    return entry


def towel_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Issues, losses, and laundry verdicts over a window."""
    return {
        "issues": store.count_between("towel_issues", "issued_at", start, end),
        "issued": store.sum_between("towel_issues", "issued", "issued_at", start, end),
        "returned": store.sum_between("towel_issues", "returned", "issued_at", start, end),
        "loss_cents": store.sum_between("towel_issues", "loss_cents", "issued_at", start, end),
        "loads": store.count_between("towel_laundry_loads", "washed_at", start, end),
        "failed_washes": store.count_between(
            "towel_laundry_loads", "washed_at", start, end, {"passed": 0}
        ),
        "batches_by_kind": store.group_counts("towel_batches", "kind", choices=TOWEL_KINDS),
        "on_hand": store.sum_field("towel_batches", "on_hand"),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    towel_kinds=TOWEL_KINDS,
    dry_grams=DRY_GRAMS,
    replacement_cents=REPLACEMENT_CENTS,
    wash_floor_tenths_c=WASH_FLOOR_TENTHS_C,
    batch_wash_limit=BATCH_WASH_LIMIT,
)
list_batches = commands.lister("towel_batches", order="code", filters=("kind", "status"))
buy = commands.delegate(buy_batch, "code", "kind", "bought:int")
issue = commands.delegate(issue_towels, "batch_id:int", "signed_out_to", "issued:int", "issued_at")
return_ = commands.delegate(return_towels, "id:int", "returned:int", "returned_at")
wash = commands.delegate(
    wash_load, "batch_id:int", "washed_at", "towels:int", "weighed_grams:int", "wash_tenths_c:int"
)
summary = commands.delegate(towel_summary, "window")

COMMANDS = commands.registry(
    "towels",
    ("catalogue", "Kinds, dry weights, wash floor.", catalogue),
    ("batches", "Towel batches.", list_batches),
    ("buy", "Buy a towel batch (manager).", buy),
    ("issue", "Sign towels out.", issue),
    ("return", "Return towels; loss is charged.", return_),
    ("wash", "Wash a laundry load.", wash),
    ("summary", "Towel service summary (manager).", summary),
)
