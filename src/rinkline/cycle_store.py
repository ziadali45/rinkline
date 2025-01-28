"""Cycle store: racks, permits, abandoned bikes, and repairs.

Rules unique to this slice:
- Racks hold a stated number of bikes; a permit names a rack and
  a frame number, and live permits on one rack may not pass its
  capacity. One frame number holds one live permit, so a permit
  cannot be lent to a second bike by retyping.
- Permits run whole months at a computed price in exact cents;
  renewal starts the day the old permit ends. An expired permit
  is listed for the desk, not silently extended.
- An apparently abandoned bike gets a notice with a stated
  removal date twenty-eight days out; removal before that date
  is refused, and cutting a lock needs a manager's recorded
  authorisation name. Removed bikes are held thirty days for
  reclaim before disposal, with both dates computed.
- Owner names and frame numbers make permits and the summary
  manager-only. Rack list and occupancy are viewer-safe;
  notices and repairs need an operator.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text

RACK_KINDS = ("hoop", "two_tier", "locker", "hanging")
PERMIT_MONTH_CENTS = 600
ABANDONED_NOTICE_DAYS = 28
RECLAIM_HOLD_DAYS = 30


def permit_price_cents(months: int) -> int:
    """Whole months at the monthly rate, exact cents."""
    if not 1 <= months <= 24:
        raise ValidationError("months must be 1-24")
    return months * PERMIT_MONTH_CENTS


def permit_end(starts_at: str, months: int) -> str:
    """Permit end from whole thirty-day months, explicit."""
    permit_price_cents(months)  # bounds the month count
    return format_ts(parse_ts(starts_at, "starts_at") + timedelta(days=30 * months))


def removal_date(noticed_at: str) -> str:
    """Earliest lawful removal, twenty-eight days after notice."""
    return format_ts(parse_ts(noticed_at, "noticed_at") + timedelta(days=ABANDONED_NOTICE_DAYS))


RACK_SPEC = spec(
    "cycle_racks",
    code=text(max_length=20),
    kind=text(choices=RACK_KINDS),
    capacity=count(minimum=1, maximum=500),
    location=text(max_length=80),
    status=status("in_use", ("in_use", "closed")),
    unique=("code",),
    transitions={"in_use": ("closed",), "closed": ("in_use",)},
)

PERMIT_SPEC = spec(
    "cycle_permits",
    rack_id=ref(),
    owner_name=text(max_length=80),
    frame_number=text(max_length=40),
    starts_at=stamp(),
    ends_at=stamp(),
    months=count(minimum=1, maximum=24),
    price_cents=money(),
    status=status("live", ("live", "expired", "cancelled")),
    transitions={"live": ("expired", "cancelled")},
)

ABANDONED_SPEC = spec(
    "abandoned_cycles",
    rack_id=ref(),
    description=text(max_length=200),
    noticed_at=stamp(),
    remove_after_at=stamp(),
    lock_cut_authorised_by=text(max_length=80, required=False, default=""),
    removed_at=stamp(required=False),
    reclaim_until_at=stamp(required=False),
    status=status("noticed", ("noticed", "removed", "reclaimed", "disposed")),
    transitions={"noticed": ("removed", "reclaimed"), "removed": ("reclaimed", "disposed")},
)

REPAIR_SPEC = spec(
    "cycle_rack_repairs",
    rack_id=ref(),
    reported_at=stamp(),
    fault=text(max_length=200),
    fix=text(max_length=200, required=False, default=""),
    cost_cents=money(default=0),
    completed_at=stamp(required=False),
    status=status("open", ("open", "completed", "void")),
    transitions={"open": ("completed", "void")},
)

SPECS = {s.table: s for s in (RACK_SPEC, PERMIT_SPEC, ABANDONED_SPEC, REPAIR_SPEC)}


# -- service layer ---------------------------------------------------
def issue_permit(
    store: Store, rack_id: int, owner_name: str, frame_number: str, starts_at: str, months: int
) -> Record:
    """Issue a permit inside rack capacity, one per frame."""
    parse_ts(starts_at, "starts_at")
    with store.transaction():
        rack = store.get("cycle_racks", rack_id)
        if rack["status"] != "in_use":
            raise ConflictError(f"rack {rack['code']} is {rack['status']}")
        live = store.count("cycle_permits", {"rack_id": rack_id, "status": "live"})
        if live >= int(rack["capacity"]):
            raise ConflictError(f"rack {rack['code']} holds {rack['capacity']} and is full")
        clash = store.find("cycle_permits", frame_number=frame_number, status="live")
        if clash is not None:
            raise ConflictError(f"frame {frame_number} already holds permit #{clash['id']}")
        entry = store.create(
            "cycle_permits",
            {
                "rack_id": rack_id,
                "owner_name": owner_name,
                "frame_number": frame_number,
                "starts_at": starts_at,
                "ends_at": permit_end(starts_at, months),
                "months": months,
                "price_cents": permit_price_cents(months),
            },
        )
    entry["rack_places_left"] = int(rack["capacity"]) - live - 1
    return entry


def renew_permit(store: Store, permit_id: int, months: int) -> Record:
    """Renew from the old end date at the current rate."""
    old = store.get("cycle_permits", permit_id)
    if old["status"] != "live":
        raise ConflictError(f"permit #{permit_id} is {old['status']}")
    with store.transaction():
        store.transition("cycle_permits", permit_id, "expired")
        entry = store.create(
            "cycle_permits",
            {
                "rack_id": old["rack_id"],
                "owner_name": old["owner_name"],
                "frame_number": old["frame_number"],
                "starts_at": old["ends_at"],
                "ends_at": permit_end(str(old["ends_at"]), months),
                "months": months,
                "price_cents": permit_price_cents(months),
            },
        )
    entry["renewed_from"] = permit_id
    return entry


def notice_abandoned(store: Store, rack_id: int, description: str, noticed_at: str) -> Record:
    """Notice an abandoned bike with its removal date computed."""
    store.get("cycle_racks", rack_id)
    return store.create(
        "abandoned_cycles",
        {
            "rack_id": rack_id,
            "description": description,
            "noticed_at": noticed_at,
            "remove_after_at": removal_date(noticed_at),
        },
    )


def remove_abandoned(
    store: Store, abandoned_id: int, removed_at: str, lock_cut_authorised_by: str
) -> Record:
    """Remove after the notice period, lock cut authorised."""
    if not lock_cut_authorised_by.strip():
        raise ValidationError("cutting a lock needs a named authorisation")
    row = store.get("abandoned_cycles", abandoned_id)
    if row["status"] != "noticed":
        raise ConflictError(f"abandoned bike #{abandoned_id} is {row['status']}")
    if parse_ts(removed_at, "removed_at") < parse_ts(str(row["remove_after_at"])):
        raise ConflictError(f"notice runs to {row['remove_after_at']}; removal is early")
    reclaim_until = format_ts(parse_ts(removed_at) + timedelta(days=RECLAIM_HOLD_DAYS))
    return store.transition(
        "abandoned_cycles",
        abandoned_id,
        "removed",
        {
            "removed_at": removed_at,
            "lock_cut_authorised_by": lock_cut_authorised_by,
            "reclaim_until_at": reclaim_until,
        },
    )


def dispose_abandoned(store: Store, abandoned_id: int, disposed_at: str) -> Record:
    """Dispose only after the reclaim hold has run out."""
    row = store.get("abandoned_cycles", abandoned_id)
    if row["status"] != "removed":
        raise ConflictError(f"abandoned bike #{abandoned_id} is {row['status']}")
    if parse_ts(disposed_at, "disposed_at") < parse_ts(str(row["reclaim_until_at"])):
        raise ConflictError(f"reclaim hold runs to {row['reclaim_until_at']}")
    return store.transition("abandoned_cycles", abandoned_id, "disposed")


def occupancy(store: Store) -> list[Record]:
    """Live permits against capacity per rack, viewer-safe."""
    rows: list[Record] = []
    for rack in store.list("cycle_racks", order="code"):
        live = store.count("cycle_permits", {"rack_id": rack["id"], "status": "live"})
        rows.append(
            {
                "code": rack["code"],
                "kind": rack["kind"],
                "capacity": rack["capacity"],
                "live_permits": live,
                "places_left": int(rack["capacity"]) - live,
                "status": rack["status"],
            }
        )
    return rows


def cycle_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Permits, revenue, abandoned bikes, and rack repairs."""
    return {
        "permits_issued": store.count_between("cycle_permits", "starts_at", start, end),
        "permit_revenue_cents": store.sum_between(
            "cycle_permits", "price_cents", "starts_at", start, end
        ),
        "permits_live": store.count("cycle_permits", {"status": "live"}),
        "abandoned_noticed": store.count_between("abandoned_cycles", "noticed_at", start, end),
        "abandoned_removed": store.count_between(
            "abandoned_cycles", "noticed_at", start, end, {"status": "removed"}
        ),
        "repairs_open": store.count("cycle_rack_repairs", {"status": "open"}),
        "repair_cost_cents": store.sum_between(
            "cycle_rack_repairs", "cost_cents", "reported_at", start, end
        ),
        "racks_by_kind": store.group_counts(
            "cycle_racks", "kind", where={"status": "in_use"}, choices=RACK_KINDS
        ),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    rack_kinds=RACK_KINDS,
    permit_month_cents=PERMIT_MONTH_CENTS,
    abandoned_notice_days=ABANDONED_NOTICE_DAYS,
    reclaim_hold_days=RECLAIM_HOLD_DAYS,
)
add_rack = commands.creator("cycle_racks", ("code", "kind", "capacity", "location"))
list_racks = commands.lister("cycle_racks", order="code", filters=("kind", "status"))
list_permits = commands.lister(
    "cycle_permits", order="ends_at", filters=("status",), int_filters=("rack_id",)
)
report_repair = commands.creator("cycle_rack_repairs", ("rack_id", "reported_at", "fault"))
permit = commands.delegate(
    issue_permit, "rack_id:int", "owner_name", "frame_number", "starts_at", "months:int"
)
renew = commands.delegate(renew_permit, "id:int", "months:int")
notice = commands.delegate(notice_abandoned, "rack_id:int", "description", "noticed_at")
remove = commands.delegate(remove_abandoned, "id:int", "removed_at", "lock_cut_authorised_by")
dispose = commands.delegate(dispose_abandoned, "id:int", "disposed_at")
occupancy_cmd = commands.delegate(occupancy)
summary = commands.delegate(cycle_summary, "window")

COMMANDS = commands.registry(
    "cyclestore",
    ("catalogue", "Rack kinds and permit rate.", catalogue),
    ("rack-add", "Add a rack (manager).", add_rack),
    ("racks", "Cycle racks.", list_racks),
    ("occupancy", "Places left per rack.", occupancy_cmd),
    ("permit", "Issue a permit (manager).", permit),
    ("permits", "Permit register (manager).", list_permits),
    ("permit-renew", "Renew a permit (manager).", renew),
    ("notice-abandoned", "Notice an abandoned bike.", notice),
    ("remove-abandoned", "Remove after notice (manager).", remove),
    ("dispose-abandoned", "Dispose after reclaim hold (manager).", dispose),
    ("repair-report", "Report a rack repair.", report_repair),
    ("summary", "Cycle store summary (manager).", summary),
)
