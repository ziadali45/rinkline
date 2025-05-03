"""Two-way radios: handsets, channels, batteries, and licences.

Rules unique to this slice:
- Handsets transmit on licensed channels only. The channel
  licence states its expiry date, and issuing a handset tuned
  to a channel whose licence has expired at the stated issue
  date is refused inside the transaction.
- Battery health is exact cycles: a pack past 500 charge
  cycles is retired from matchday use, and a handset whose
  pack is spent cannot be issued until the pack is swapped —
  the swap is recorded with the new pack's cycle count.
- Issue and return name the holder, so the issue register is
  manager-only; the handset list itself is viewer-safe. A lost
  handset is charged at its recorded replacement cents.
- Every date is an explicit operator stamp.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import recorded_spec, specs_of

RADIO_BANDS = ("uhf", "vhf", "pmr446")
MAX_BATTERY_CYCLES = 500
MIN_BATTERY_PCT = 80


def battery_spent(cycles: int) -> bool:
    """True once a pack passes its matchday cycle ceiling."""
    if cycles < 0:
        raise ValidationError("cycles cannot be negative")
    return cycles > MAX_BATTERY_CYCLES


def battery_ok(cycles: int, charge_pct: int) -> bool:
    """Issuable only unspent and charged to the floor."""
    if not 0 <= charge_pct <= 100:
        raise ValidationError(f"charge_pct must be 0-100: {charge_pct}")
    return not battery_spent(cycles) and charge_pct >= MIN_BATTERY_PCT


CHANNEL_SPEC = spec(
    "radio_channels",
    name=text(max_length=40),
    band=text(choices=RADIO_BANDS),
    frequency_khz=count(minimum=1, maximum=10_000_000),
    licence_expires_at=stamp(),
    status=status("licensed", ("licensed", "expired", "surrendered")),
    unique=("name",),
    transitions={"licensed": ("expired", "surrendered")},
)

HANDSET_SPEC = spec(
    "radio_handsets",
    serial=text(max_length=40),
    channel_id=ref(),
    battery_cycles=count(maximum=100_000, default=0),
    replacement_cents=money(),
    status=status("in_store", ("in_store", "issued", "faulty", "lost", "retired")),
    unique=("serial",),
    transitions={
        "in_store": ("issued", "faulty", "retired"),
        "issued": ("in_store", "lost", "faulty"),
        "faulty": ("in_store", "retired"),
    },
)

ISSUE_SPEC = spec(
    "radio_issues",
    handset_id=ref(),
    holder_name=text(max_length=80),
    issued_at=stamp(),
    due_at=stamp(),
    returned_at=stamp(required=False),
    charge_pct=count(maximum=100),
    charge_cents=money(default=0),
    status=status("out", ("out", "returned", "lost")),
    transitions={"out": ("returned", "lost")},
)

BATTERY_SPEC = recorded_spec(
    "radio_battery_swaps",
    handset_id=ref(),
    swapped_at=stamp(),
    old_cycles=count(maximum=100_000),
    new_cycles=count(maximum=100_000),
    operator_name=text(max_length=80),
)

SPECS = specs_of(CHANNEL_SPEC, HANDSET_SPEC, ISSUE_SPEC, BATTERY_SPEC)


# -- service layer ---------------------------------------------------
def license_channel(
    store: Store, name: str, band: str, frequency_khz: int, licence_expires_at: str
) -> Record:
    """Record a licensed channel with its expiry date."""
    parse_ts(licence_expires_at, "licence_expires_at")
    return store.add(
        "radio_channels",
        name=name,
        band=band,
        frequency_khz=frequency_khz,
        licence_expires_at=licence_expires_at,
    )


def register_handset(
    store: Store, serial: str, channel_id: int, battery_cycles: int, replacement_cents: int
) -> Record:
    """Register a handset on a licensed channel."""
    with store.transaction():
        store.get_in("radio_channels", channel_id, ("licensed",), "radio channel")
        return store.add(
            "radio_handsets",
            serial=serial,
            channel_id=channel_id,
            battery_cycles=battery_cycles,
            replacement_cents=replacement_cents,
        )


def issue_handset(
    store: Store,
    handset_id: int,
    holder_name: str,
    issued_at: str,
    due_at: str,
    charge_pct: int,
) -> Record:
    """Issue a handset, licence- and battery-checked."""
    issued = parse_ts(issued_at, "issued_at")
    if parse_ts(due_at, "due_at") <= issued:
        raise ValidationError("due_at must sit after issued_at")
    with store.transaction():
        handset = store.get_in("radio_handsets", handset_id, ("in_store",), "handset")
        channel = store.get("radio_channels", int(handset["channel_id"]))
        if channel["status"] != "licensed" or issued > parse_ts(str(channel["licence_expires_at"])):
            raise ConflictError(
                f"channel {channel['name']!r} licence expired "
                f"{channel['licence_expires_at']}; handset stays in store"
            )
        if not battery_ok(int(handset["battery_cycles"]), charge_pct):
            raise ConflictError(
                f"battery at {handset['battery_cycles']} cycles and {charge_pct}% "
                "is not matchday-issuable; swap or charge it first"
            )
        entry = store.add(
            "radio_issues",
            handset_id=handset_id,
            holder_name=holder_name,
            issued_at=issued_at,
            due_at=due_at,
            charge_pct=charge_pct,
        )
        store.transition("radio_handsets", handset_id, "issued")
    return entry


def return_handset(store: Store, issue_id: int, returned_at: str) -> Record:
    """Take a handset back into store."""
    parse_ts(returned_at, "returned_at")
    with store.transaction():
        issue = store.get_in("radio_issues", issue_id, ("out",), "radio issue")
        entry = store.transition("radio_issues", issue_id, "returned", {"returned_at": returned_at})
        store.transition("radio_handsets", int(issue["handset_id"]), "in_store")
    return entry


def mark_lost(store: Store, issue_id: int, at: str) -> Record:
    """Write a handset off at its replacement cents."""
    parse_ts(at, "at")
    with store.transaction():
        issue = store.get_in("radio_issues", issue_id, ("out",), "radio issue")
        handset = store.get("radio_handsets", int(issue["handset_id"]))
        entry = store.transition(
            "radio_issues",
            issue_id,
            "lost",
            {"returned_at": at, "charge_cents": int(handset["replacement_cents"])},
        )
        store.transition("radio_handsets", int(issue["handset_id"]), "lost")
    return entry


def swap_battery(
    store: Store, handset_id: int, swapped_at: str, new_cycles: int, operator_name: str
) -> Record:
    """Swap a battery pack, recording both cycle counts."""
    parse_ts(swapped_at, "swapped_at")
    with store.transaction():
        handset = store.get_in("radio_handsets", handset_id, ("in_store", "faulty"), "handset")
        entry = store.add(
            "radio_battery_swaps",
            handset_id=handset_id,
            swapped_at=swapped_at,
            old_cycles=int(handset["battery_cycles"]),
            new_cycles=new_cycles,
            operator_name=operator_name,
        )
        store.update("radio_handsets", handset_id, {"battery_cycles": new_cycles})
        if handset["status"] == "faulty":
            store.transition("radio_handsets", handset_id, "in_store")
    return entry


def radio_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Issues, losses and their charges, battery swaps."""
    w = store.window(start, end)
    return {
        "issues": w.count("radio_issues", "issued_at"),
        "returned": w.count("radio_issues", "issued_at", status="returned"),
        "lost": w.count("radio_issues", "issued_at", status="lost"),
        "lost_charge_cents": w.total("radio_issues", "charge_cents", "issued_at"),
        "battery_swaps": w.count("radio_battery_swaps", "swapped_at"),
        "handsets_by_status": w.groups(
            "radio_handsets",
            "status",
            ("in_store", "issued", "faulty", "lost", "retired"),
        ),
        "channels_by_band": w.groups("radio_channels", "band", RADIO_BANDS),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    radio_bands=RADIO_BANDS,
    max_battery_cycles=MAX_BATTERY_CYCLES,
    min_battery_pct=MIN_BATTERY_PCT,
)
list_channels = commands.lister("radio_channels", order="name", filters=("band", "status"))
list_handsets = commands.lister("radio_handsets", order="serial", filters=("status",))
list_issues = commands.lister(
    "radio_issues", order="issued_at", filters=("status",), int_filters=("handset_id",)
)
license_cmd = commands.delegate(
    license_channel, "name", "band", "frequency_khz:int", "licence_expires_at"
)
register = commands.delegate(
    register_handset, "serial", "channel_id:int", "battery_cycles:int", "replacement_cents:int"
)
issue = commands.delegate(
    issue_handset, "handset_id:int", "holder_name", "issued_at", "due_at", "charge_pct:int"
)
return_cmd = commands.delegate(return_handset, "id:int", "returned_at")
lost = commands.delegate(mark_lost, "id:int", "at")
swap = commands.delegate(
    swap_battery, "handset_id:int", "swapped_at", "new_cycles:int", "operator_name"
)
summary = commands.delegate(radio_summary, "window")

COMMANDS = commands.registry(
    "radios",
    ("catalogue", "Radio bands and battery limits.", catalogue),
    ("channels", "Licensed radio channels.", list_channels),
    ("license", "License a channel (manager).", license_cmd),
    ("handsets", "Radio handsets.", list_handsets),
    ("register", "Register a handset (manager).", register),
    ("issue", "Issue a handset to a holder.", issue),
    ("issues", "Radio issue register (names, manager).", list_issues),
    ("return", "Take a handset back.", return_cmd),
    ("lost", "Write a handset off (manager).", lost),
    ("swap-battery", "Swap a battery pack.", swap),
    ("summary", "Radio summary (manager).", summary),
)
