"""Game pucks: freezer batches, issue counts, and thaw discipline.

Rules unique to this slice:
- A puck bounces less frozen, so game pucks live in the puck
  freezer between -18.0 C and -12.0 C, recorded in exact tenths.
  A batch checked warmer than -12.0 C is not cleared for a game;
  the check, not somebody's memory of the dial, is the evidence.
- Pucks are counted, not estimated: a batch holds a stated number
  bought at a stated unit price in exact cents, issues to a game
  name the count taken, and returns name the count brought back.
  The shortfall is computed and charged to the game at unit price,
  because pucks that leave in kit bags are a cost with a number.
- A puck may be refrozen at most three times. Each issue after a
  thaw is a cycle; a batch past three cycles is practice-only and
  a game issue from it is refused, since rubber that has thawed
  all season plays like a tennis ball by March.
- Cracked or logo-worn pucks are culled by count with a reason,
  and the cull reduces the batch in the same transaction so the
  freezer count never includes pucks already in the bin.
- Batch list and freezer clearance are viewer-safe. Issues,
  returns, and culls need an operator; buying batches, prices,
  and the summary need a manager.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, flag, money, ref, spec, stamp, status, text

PUCK_KINDS = ("game", "practice", "logo", "training_weighted")
CULL_REASONS = ("cracked", "logo_worn", "chewed_edge", "lost_in_ice")
FREEZER_MIN_TENTHS_C = -180
FREEZER_MAX_TENTHS_C = -120
MAX_REFREEZE_CYCLES = 3
MIN_FREEZE_HOURS = 12


def freezer_ok(temp_tenths_c: int) -> bool:
    """True when the freezer sits inside the game-puck band."""
    return FREEZER_MIN_TENTHS_C <= temp_tenths_c <= FREEZER_MAX_TENTHS_C


def shortfall_cents(issued: int, returned: int, unit_price_cents: int) -> int:
    """Charge for pucks not returned, exact cents, never negative."""
    if issued < 0 or returned < 0 or unit_price_cents < 0:
        raise ValidationError("counts and unit price cannot be negative")
    if returned > issued:
        raise ValidationError("more pucks returned than were issued")
    return (issued - returned) * unit_price_cents


def freeze_ready_at(frozen_at: str) -> str:
    """Earliest game use, twelve hours after the batch went in."""
    return format_ts(parse_ts(frozen_at, "frozen_at") + timedelta(hours=MIN_FREEZE_HOURS))


def _validate_batch(_store: Store, values: Record) -> None:
    if int(values["on_hand"]) > int(values["bought"]):
        raise ValidationError("on_hand cannot pass the number bought")
    if (
        int(values["refreeze_cycles"]) > MAX_REFREEZE_CYCLES
        and values["kind"] == "game"
        and values["status"] in ("frozen", "in_use")
    ):
        raise ValidationError("a game batch past three refreeze cycles is practice-only")


BATCH_SPEC = spec(
    "puck_batches",
    code=text(max_length=20),
    kind=text(choices=PUCK_KINDS),
    bought=count(minimum=1, maximum=10_000),
    on_hand=count(maximum=10_000),
    unit_price_cents=money(),
    frozen_at=stamp(),
    refreeze_cycles=count(maximum=20, default=0),
    status=status("frozen", ("frozen", "in_use", "practice_only", "exhausted")),
    unique=("code",),
    transitions={
        "frozen": ("in_use", "practice_only", "exhausted"),
        "in_use": ("frozen", "practice_only", "exhausted"),
        "practice_only": ("exhausted",),
    },
    validate=_validate_batch,
)

CHECK_SPEC = spec(
    "puck_freezer_checks",
    checked_at=stamp(),
    temp_tenths_c=count(minimum=-400, maximum=400),
    passed=flag(),
    checker_name=text(max_length=80),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

ISSUE_SPEC = spec(
    "puck_issues",
    batch_id=ref(),
    game_label=text(max_length=80),
    issued=count(minimum=1, maximum=500),
    returned=count(maximum=500, default=0),
    issued_at=stamp(),
    returned_at=stamp(required=False),
    shortfall_cents=money(default=0),
    status=status("out", ("out", "returned", "written_off")),
    transitions={"out": ("returned", "written_off")},
)

CULL_SPEC = spec(
    "puck_culls",
    batch_id=ref(),
    culled=count(minimum=1, maximum=500),
    reason=text(choices=CULL_REASONS),
    culled_at=stamp(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

SPECS = {s.table: s for s in (BATCH_SPEC, CHECK_SPEC, ISSUE_SPEC, CULL_SPEC)}


# -- service layer ---------------------------------------------------
def buy_batch(
    store: Store,
    code: str,
    kind: str,
    bought: int,
    unit_price_cents: int,
    frozen_at: str,
) -> Record:
    """Buy a batch into the freezer; on hand starts at bought."""
    parse_ts(frozen_at, "frozen_at")
    entry = store.create(
        "puck_batches",
        {
            "code": code,
            "kind": kind,
            "bought": bought,
            "on_hand": bought,
            "unit_price_cents": unit_price_cents,
            "frozen_at": frozen_at,
        },
    )
    entry["ready_at"] = freeze_ready_at(frozen_at)
    entry["batch_cost_cents"] = bought * unit_price_cents
    return entry


def record_freezer_check(
    store: Store, checked_at: str, temp_tenths_c: int, checker_name: str
) -> Record:
    """Check the freezer; the verdict derives from the band."""
    parse_ts(checked_at, "checked_at")
    entry = store.create(
        "puck_freezer_checks",
        {
            "checked_at": checked_at,
            "temp_tenths_c": temp_tenths_c,
            "passed": 1 if freezer_ok(temp_tenths_c) else 0,
            "checker_name": checker_name,
        },
    )
    entry["band_tenths_c"] = [FREEZER_MIN_TENTHS_C, FREEZER_MAX_TENTHS_C]
    return entry


def freezer_clearance(store: Store, at: datetime) -> Record:
    """Whether the latest check at or before ``at`` clears a game."""
    checks = [
        row
        for row in store.list(
            "puck_freezer_checks", where={"status": "recorded"}, order="checked_at"
        )
        if parse_ts(str(row["checked_at"])) <= at
    ]
    latest = checks[-1] if checks else None
    if latest is None:
        reason = "no freezer check recorded"
    elif not int(latest["passed"]):
        reason = f"freezer at {latest['temp_tenths_c']} tenths C is outside the band"
    elif at - parse_ts(str(latest["checked_at"])) > timedelta(hours=24):
        reason = f"freezer check from {latest['checked_at']} is stale"
    else:
        reason = "freezer inside the band"
    return {
        "cleared": reason == "freezer inside the band",
        "reason": reason,
        "latest_temp_tenths_c": int(latest["temp_tenths_c"]) if latest else None,
        "latest_checked_at": latest["checked_at"] if latest else None,
    }


def issue_pucks(
    store: Store, batch_id: int, game_label: str, issued: int, issued_at: str
) -> Record:
    """Issue counted pucks to a game from a ready frozen batch."""
    issued_dt = parse_ts(issued_at, "issued_at")
    with store.transaction():
        batch = store.get("puck_batches", batch_id)
        if batch["status"] not in ("frozen", "in_use"):
            raise ConflictError(f"batch {batch['code']} is {batch['status']}")
        if issued_dt < parse_ts(freeze_ready_at(str(batch["frozen_at"]))):
            raise ConflictError(f"batch {batch['code']} is not frozen through yet")
        if issued > int(batch["on_hand"]):
            raise ConflictError(
                f"batch {batch['code']} holds {batch['on_hand']}; cannot issue {issued}"
            )
        entry = store.create(
            "puck_issues",
            {
                "batch_id": batch_id,
                "game_label": game_label,
                "issued": issued,
                "issued_at": issued_at,
            },
        )
        store.update(
            "puck_batches",
            batch_id,
            {"on_hand": int(batch["on_hand"]) - issued, "status": "in_use"},
        )
    entry["on_hand_after"] = int(batch["on_hand"]) - issued
    return entry


def return_pucks(store: Store, issue_id: int, returned: int, returned_at: str) -> Record:
    """Return counted pucks; the shortfall is charged at unit price."""
    parse_ts(returned_at, "returned_at")
    with store.transaction():
        issue = store.get("puck_issues", issue_id)
        if issue["status"] != "out":
            raise ConflictError(f"issue #{issue_id} is {issue['status']}")
        batch = store.get("puck_batches", int(issue["batch_id"]))
        charge = shortfall_cents(int(issue["issued"]), returned, int(batch["unit_price_cents"]))
        entry = store.transition(
            "puck_issues",
            issue_id,
            "returned",
            {"returned": returned, "returned_at": returned_at, "shortfall_cents": charge},
        )
        cycles = int(batch["refreeze_cycles"]) + 1
        on_hand = int(batch["on_hand"]) + returned
        exhausted = on_hand == 0
        practice = batch["kind"] == "game" and cycles > MAX_REFREEZE_CYCLES
        store.update(
            "puck_batches",
            int(batch["id"]),
            {
                "on_hand": on_hand,
                "refreeze_cycles": cycles,
                "frozen_at": returned_at,
                "status": "exhausted" if exhausted else "practice_only" if practice else "frozen",
            },
        )
    entry["missing"] = int(issue["issued"]) - returned
    entry["batch_status"] = store.get("puck_batches", int(batch["id"]))["status"]
    return entry


def cull_pucks(store: Store, batch_id: int, culled: int, reason: str, culled_at: str) -> Record:
    """Cull damaged pucks; the batch count falls in the same write."""
    parse_ts(culled_at, "culled_at")
    with store.transaction():
        batch = store.get("puck_batches", batch_id)
        if culled > int(batch["on_hand"]):
            raise ConflictError(f"batch {batch['code']} holds {batch['on_hand']}")
        entry = store.create(
            "puck_culls",
            {"batch_id": batch_id, "culled": culled, "reason": reason, "culled_at": culled_at},
        )
        on_hand = int(batch["on_hand"]) - culled
        store.update(
            "puck_batches",
            batch_id,
            {"on_hand": on_hand, "status": "exhausted" if on_hand == 0 else batch["status"]},
        )
    entry["on_hand_after"] = on_hand
    return entry


def pucks_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Issues, shortfalls, culls, and freezer checks over a window."""
    return {
        "issues": store.count_between("puck_issues", "issued_at", start, end),
        "issued": store.sum_between("puck_issues", "issued", "issued_at", start, end),
        "returned": store.sum_between("puck_issues", "returned", "issued_at", start, end),
        "shortfall_cents": store.sum_between(
            "puck_issues", "shortfall_cents", "issued_at", start, end
        ),
        "culled": store.sum_between("puck_culls", "culled", "culled_at", start, end),
        "culls_by_reason": store.group_counts(
            "puck_culls", "reason", window=("culled_at", start, end), choices=CULL_REASONS
        ),
        "freezer_checks": store.count_between("puck_freezer_checks", "checked_at", start, end),
        "freezer_checks_failed": store.count_between(
            "puck_freezer_checks", "checked_at", start, end, {"passed": 0}
        ),
        "on_hand": store.sum_field("puck_batches", "on_hand"),
        "batches_by_kind": store.group_counts("puck_batches", "kind", choices=PUCK_KINDS),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    puck_kinds=PUCK_KINDS,
    cull_reasons=CULL_REASONS,
    freezer_band_tenths_c=[FREEZER_MIN_TENTHS_C, FREEZER_MAX_TENTHS_C],
    max_refreeze_cycles=MAX_REFREEZE_CYCLES,
    min_freeze_hours=MIN_FREEZE_HOURS,
)
list_batches = commands.lister("puck_batches", order="code", filters=("kind", "status"))
buy = commands.delegate(
    buy_batch, "code", "kind", "bought:int", "unit_price_cents:int", "frozen_at"
)
check = commands.delegate(record_freezer_check, "checked_at", "temp_tenths_c:int", "checker_name")
clearance = commands.delegate(freezer_clearance, "at:date")
issue = commands.delegate(issue_pucks, "batch_id:int", "game_label", "issued:int", "issued_at")
return_ = commands.delegate(return_pucks, "id:int", "returned:int", "returned_at")
cull = commands.delegate(cull_pucks, "batch_id:int", "culled:int", "reason", "culled_at")
summary = commands.delegate(pucks_summary, "window")

COMMANDS = commands.registry(
    "pucks",
    ("catalogue", "Kinds, freezer band, refreeze limit.", catalogue),
    ("batches", "Puck batches.", list_batches),
    ("buy", "Buy a batch into the freezer (manager).", buy),
    ("freezer-check", "Check freezer temperature.", check),
    ("clearance", "May game pucks be issued?", clearance),
    ("issue", "Issue counted pucks to a game.", issue),
    ("return", "Return counted pucks.", return_),
    ("cull", "Cull damaged pucks.", cull),
    ("summary", "Pucks summary (manager).", summary),
)
