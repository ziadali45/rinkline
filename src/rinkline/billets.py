"""Billets: host families for junior players living away from home.

Rules unique to this slice:
- A host family is approved only with a safeguarding check dated
  within three years and a spare bedroom count that caps how many
  players the house may take; one player per spare bedroom, never
  a sofa counted as a bed.
- A placement runs for explicit dates inside one season (at most
  300 nights) and cannot start before the family's check date or
  run past its expiry, because a lapsed check mid-placement is
  exactly the gap safeguarding exists to close.
- The stipend is exact cents per night, paid monthly in arrears:
  a 31-night month at 1,800 cents is 55,800 cents, and a part
  month is nights actually stayed, not a rounded fraction.
- A player may hold one active placement at a time; moving house
  ends the old placement first, with the reason recorded.
- Family addresses, player names, and stipends are sensitive:
  every register here is manager-only.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating

CHECK_VALID_DAYS = 3 * 365
MAX_PLACEMENT_NIGHTS = 300
STIPEND_MIN_CENTS = 800
STIPEND_MAX_CENTS = 4_000
MEAL_PLANS = ("full_board", "half_board", "room_only")


def placement_nights(starts_at: str, ends_at: str) -> int:
    start = parse_ts(starts_at, "starts_at")
    end = parse_ts(ends_at, "ends_at")
    nights = (end - start).days
    if nights < 1:
        raise ValidationError("a placement must run at least one night")
    if nights > MAX_PLACEMENT_NIGHTS:
        raise ValidationError(f"a placement runs at most {MAX_PLACEMENT_NIGHTS} nights")
    return nights


def stipend_cents(nights: int, nightly_cents: int) -> int:
    if nights < 0:
        raise ValidationError("nights must not be negative")
    if not STIPEND_MIN_CENTS <= nightly_cents <= STIPEND_MAX_CENTS:
        raise ValidationError(
            f"nightly stipend must be {STIPEND_MIN_CENTS}-{STIPEND_MAX_CENTS} cents"
        )
    return nights * nightly_cents


def check_expiry(checked_at: str) -> str:
    return format_ts(parse_ts(checked_at, "checked_at") + timedelta(days=CHECK_VALID_DAYS))


def _family(store: Store, family_id: int) -> Record:
    return store.get("billet_families", family_id)


def _validate_family(_store: Store, values: Record) -> None:
    if int(values["spare_bedrooms"]) < 1:
        raise ValidationError("a billet family needs at least one spare bedroom")


def _validate_placement(store: Store, values: Record) -> None:
    if not creating(values):
        return
    family = _family(store, int(values["family_id"]))
    if family["status"] != "approved":
        raise ConflictError(f"family #{family['id']} is {family['status']}, not approved")
    nights = placement_nights(str(values["starts_at"]), str(values["ends_at"]))
    values["nights"] = nights
    values["stipend_total_cents"] = stipend_cents(nights, int(values["nightly_cents"]))
    if parse_ts(str(values["starts_at"])) < parse_ts(str(family["checked_at"])):
        raise ConflictError("placement starts before the family's safeguarding check")
    if parse_ts(str(values["ends_at"])) > parse_ts(check_expiry(str(family["checked_at"]))):
        raise ConflictError("placement runs past the family's safeguarding check expiry")
    active = [
        row
        for row in store.list("billet_placements", where={"family_id": family["id"]})
        if row["status"] == "active"
        and parse_ts(str(row["starts_at"])) < parse_ts(str(values["ends_at"]))
        and parse_ts(str(values["starts_at"])) < parse_ts(str(row["ends_at"]))
    ]
    if len(active) >= int(family["spare_bedrooms"]):
        raise ConflictError(
            f"family #{family['id']} has {family['spare_bedrooms']} spare bedrooms, all taken"
        )
    for row in store.list("billet_placements", where={"status": "active"}):
        if str(row["player_name"]).lower() == str(values["player_name"]).lower():
            raise ConflictError(
                f"{values['player_name']!r} already holds active placement #{row['id']}"
            )


def _validate_payment(store: Store, values: Record) -> None:
    if not creating(values):
        return
    placement = store.get("billet_placements", int(values["placement_id"]))
    expected = stipend_cents(int(values["nights"]), int(placement["nightly_cents"]))
    if int(values["amount_cents"]) != expected:
        raise ValidationError(f"amount_cents must be the computed {expected}")
    paid_nights = sum(
        int(row["nights"])
        for row in store.list("billet_payments", where={"placement_id": placement["id"]})
        if row["status"] == "paid"
    )
    if paid_nights + int(values["nights"]) > int(placement["nights"]):
        raise ConflictError("payments would exceed the placement's nights")


FAMILY_SPEC = spec(
    "billet_families",
    family_name=text(),
    contact_email=email(),
    address=text(max_length=200),
    spare_bedrooms=count(minimum=1, maximum=6),
    checked_at=stamp(),
    check_reference=text(max_length=40),
    meal_plan=text(choices=MEAL_PLANS),
    status=status("pending", ("pending", "approved", "suspended", "withdrawn")),
    transitions={
        "pending": ("approved", "withdrawn"),
        "approved": ("suspended", "withdrawn"),
        "suspended": ("approved", "withdrawn"),
    },
    validate=_validate_family,
)

PLACEMENT_SPEC = spec(
    "billet_placements",
    family_id=ref(),
    player_name=text(),
    player_age=count(minimum=14, maximum=21),
    starts_at=stamp(),
    ends_at=stamp(),
    nightly_cents=money(),
    nights=count(minimum=0, maximum=MAX_PLACEMENT_NIGHTS, default=0),
    stipend_total_cents=money(default=0),
    status=status("active", ("active", "ended", "moved")),
    transitions={"active": ("ended", "moved")},
    validate=_validate_placement,
)

PAYMENT_SPEC = spec(
    "billet_payments",
    placement_id=ref(),
    paid_at=stamp(),
    nights=count(minimum=1, maximum=31),
    amount_cents=money(),
    method=text(choices=("bank_transfer", "cheque")),
    status=status("paid", ("paid", "void")),
    transitions={"paid": ("void",)},
    validate=_validate_payment,
)

SPECS = {s.table: s for s in (FAMILY_SPEC, PLACEMENT_SPEC, PAYMENT_SPEC)}


# -- service layer ---------------------------------------------------
def family_position(store: Store, family_id: int, at: datetime) -> Record:
    """Beds taken, check expiry, and stipend owed for one family."""
    family = _family(store, family_id)
    placements = store.list("billet_placements", where={"family_id": family_id})
    active = [row for row in placements if row["status"] == "active"]
    owed = 0
    for placement in placements:
        paid = store.sum_field(
            "billet_payments",
            "amount_cents",
            where={"placement_id": placement["id"], "status": "paid"},
        )
        owed += int(placement["stipend_total_cents"]) - paid
    expiry = check_expiry(str(family["checked_at"]))
    return {
        "family_id": family_id,
        "status": family["status"],
        "spare_bedrooms": family["spare_bedrooms"],
        "active_placements": len(active),
        "beds_free": int(family["spare_bedrooms"]) - len(active),
        "check_expires_at": expiry,
        "check_current": at < parse_ts(expiry),
        "stipend_owed_cents": owed,
    }


def end_placement(
    store: Store, placement_id: int, ended_at: str, reason: str, moved: bool
) -> Record:
    """End or move a placement; reason is part of the record."""
    parse_ts(ended_at, "ended_at")
    if not reason.strip():
        raise ValidationError("ending a placement needs a recorded reason")
    placement = store.get("billet_placements", placement_id)
    if parse_ts(ended_at) < parse_ts(str(placement["starts_at"])):
        raise ValidationError("ended_at cannot precede the placement start")
    target = "moved" if moved else "ended"
    updated = store.transition("billet_placements", placement_id, target)
    updated["ended_at"] = ended_at
    updated["end_reason"] = reason
    return updated


def billets_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Placements and stipend spend over a window (manager)."""
    placements = store.list_between(
        "billet_placements", "starts_at", format_ts(start), format_ts(end)
    )
    payments = store.list_between(
        "billet_payments",
        "paid_at",
        format_ts(start),
        format_ts(end),
        where={"status": "paid"},
    )
    return {
        "families_approved": store.count("billet_families", {"status": "approved"}),
        "placements_started": len(placements),
        "placements_active": store.count("billet_placements", {"status": "active"}),
        "nights_booked": commands.total_cents(placements, "nights"),
        "stipend_committed_cents": commands.total_cents(placements, "stipend_total_cents"),
        "stipend_paid_cents": commands.total_cents(payments, "amount_cents"),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    meal_plans=MEAL_PLANS,
    check_valid_days=CHECK_VALID_DAYS,
    max_placement_nights=MAX_PLACEMENT_NIGHTS,
    stipend_min_cents=STIPEND_MIN_CENTS,
    stipend_max_cents=STIPEND_MAX_CENTS,
)
list_families = commands.lister("billet_families", order="family_name", filters=("status",))
add_family = commands.creator(
    "billet_families",
    (
        "family_name",
        "contact_email",
        "address",
        "spare_bedrooms",
        "checked_at",
        "check_reference",
        "meal_plan",
    ),
)
approve_family = commands.dated_transitioner("billet_families", "approved")
list_placements = commands.lister(
    "billet_placements", order="starts_at", filters=("status",), int_filters=("family_id",)
)
place = commands.creator(
    "billet_placements",
    ("family_id", "player_name", "player_age", "starts_at", "ends_at", "nightly_cents"),
)
list_payments = commands.lister("billet_payments", order="paid_at", int_filters=("placement_id",))
pay = commands.creator(
    "billet_payments", ("placement_id", "paid_at", "nights", "amount_cents", "method")
)


@commands.options("family_id", "at")
def family_show(ctx: commands.Context, args: commands.Args) -> Record:
    """Family position at an explicit date (manager)."""
    return family_position(
        ctx.store,
        commands.require_int(args, "family_id"),
        commands.require_date(args, "at"),
    )


@commands.options("id", "ended_at", "reason", "moved")
def end(ctx: commands.Context, args: commands.Args) -> Record:
    """End or move a placement with a reason (manager)."""
    return end_placement(
        ctx.store,
        commands.require_int(args, "id"),
        commands.require(args, "ended_at"),
        commands.require(args, "reason"),
        commands.flag_value(args, "moved"),
    )


@commands.options("nights", "nightly_cents")
def quote(_ctx: commands.Context, args: commands.Args) -> Record:
    nights = commands.require_int(args, "nights")
    nightly = commands.require_int(args, "nightly_cents")
    return {
        "nights": nights,
        "nightly_cents": nightly,
        "stipend_cents": stipend_cents(nights, nightly),
    }


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Billet summary over a window (manager)."""
    start, end = commands.date_window(args)
    return billets_summary(ctx.store, start, end)


COMMANDS = commands.registry(
    "billets",
    ("catalogue", "Meal plans, check validity, stipend band.", catalogue),
    ("quote", "Stipend for nights at a nightly rate.", quote),
    ("family-add", "Register a host family (manager).", add_family),
    ("families", "Host family register (manager).", list_families),
    ("family-approve", "Approve a checked family (manager).", approve_family),
    ("family", "Family position at a date (manager).", family_show),
    ("place", "Place a player with a family (manager).", place),
    ("placements", "Placement register (manager).", list_placements),
    ("end", "End or move a placement (manager).", end),
    ("pay", "Pay a month of stipend (manager).", pay),
    ("payments", "Stipend payment register (manager).", list_payments),
    ("summary", "Billet summary over a window (manager).", summary),
)
