"""Mycology club: woodland forays, bookings, and identified finds.

A foray takes at most its stated places: the booked count is
checked in SQL inside the booking transaction, so the last place
cannot be sold twice. Fees are exact cents by member kind, never
typed onto the booking. Finds attach only to a foray that is not
cancelled and never predate its start; a toxic or unknown find
needs a named identifier before it can be verified, and edible
weight is summed in SQL only over verified edible finds, so an
unverified basket never reads as food. Leader, member, and
identifier names make the registers manager-only; booking and
recording finds are operator work; catalogue and quote are open.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, require_computed, specs_of

MEMBER_KINDS = ("member", "guest", "junior")
FEE_CENTS = {"member": 800, "guest": 1_500, "junior": 400}
EDIBILITIES = ("edible", "toxic", "unknown")
MAX_PLACES = 40
MAX_FIND_GRAMS = 20_000


def fee_cents(member_kind: str) -> int:
    """Exact foray fee for one booking, by member kind."""
    try:
        return FEE_CENTS[member_kind]
    except KeyError:
        raise ValidationError(f"member_kind must be one of {', '.join(MEMBER_KINDS)}") from None


def party_fee_cents(members: int, guests: int, juniors: int) -> int:
    """Exact fee for a mixed party, each head counted once."""
    for label, heads in (("members", members), ("guests", guests), ("juniors", juniors)):
        if heads < 0:
            raise ValidationError(f"{label} cannot be negative")
    return (
        members * FEE_CENTS["member"] + guests * FEE_CENTS["guest"] + juniors * FEE_CENTS["junior"]
    )


def _check_booking(store: Store, values: Record) -> None:
    require_computed(values, "fee_cents", fee_cents(str(values["member_kind"])))
    if creating(values):
        foray = store.get("mycology_forays", int(values["foray_id"]))
        if foray["status"] != "planned":
            raise ConflictError(f"foray {foray['code']} is {foray['status']}")


def _check_find(store: Store, values: Record) -> None:
    if creating(values):
        foray = store.get("mycology_forays", int(values["foray_id"]))
        if foray["status"] == "cancelled":
            raise ConflictError(f"foray {foray['code']} is cancelled")
        if parse_ts(str(values["found_at"])) < parse_ts(str(foray["starts_at"])):
            raise ValidationError("find predates the foray start")
        if values["edibility"] != "edible" and not str(values.get("identifier_name") or "").strip():
            raise ValidationError("a toxic or unknown find needs a named identifier")


FORAY_SPEC = spec(
    "mycology_forays",
    code=text(max_length=20),
    wood=text(max_length=60),
    leader_name=text(max_length=80),
    starts_at=stamp(),
    places=count(minimum=1, maximum=MAX_PLACES),
    status=status("planned", ("planned", "completed", "cancelled")),
    unique=("code",),
    transitions={"planned": ("completed", "cancelled")},
)
BOOKING_SPEC = spec(
    "mycology_bookings",
    foray_id=ref(),
    member_name=text(max_length=80),
    member_kind=text(choices=MEMBER_KINDS),
    booked_at=stamp(),
    fee_cents=money(),
    status=status("booked", ("booked", "attended", "cancelled")),
    transitions={"booked": ("attended", "cancelled")},
    validate=_check_booking,
)
FIND_SPEC = spec(
    "mycology_finds",
    foray_id=ref(),
    species=text(max_length=80),
    edibility=text(choices=EDIBILITIES),
    weight_grams=count(minimum=1, maximum=MAX_FIND_GRAMS),
    found_at=stamp(),
    identifier_name=text(max_length=80, required=False, default=""),
    status=status("recorded", ("recorded", "verified", "rejected")),
    transitions={"recorded": ("verified", "rejected")},
    validate=_check_find,
)
SPECS = specs_of(FORAY_SPEC, BOOKING_SPEC, FIND_SPEC)


# -- service layer ---------------------------------------------------
def add_foray(
    store: Store, code: str, wood: str, leader_name: str, starts_at: str, places: int
) -> Record:
    """Plan a foray with a stated number of places."""
    parse_ts(starts_at, "starts_at")
    return store.add(
        "mycology_forays",
        code=code,
        wood=wood,
        leader_name=leader_name,
        starts_at=starts_at,
        places=places,
    )


def book_place(
    store: Store, foray_id: int, member_name: str, member_kind: str, booked_at: str
) -> Record:
    """Book one place; capacity and fee settle in one transaction."""
    parse_ts(booked_at, "booked_at")
    with store.transaction():
        foray = store.get("mycology_forays", foray_id)
        if foray["status"] != "planned":
            raise ConflictError(f"foray {foray['code']} is {foray['status']}")
        taken = store.count("mycology_bookings", {"foray_id": foray_id, "status": "booked"})
        if taken >= int(foray["places"]):
            raise ConflictError(f"foray {foray['code']} is full at {foray['places']} places")
        entry = store.add(
            "mycology_bookings",
            foray_id=foray_id,
            member_name=member_name,
            member_kind=member_kind,
            booked_at=booked_at,
            fee_cents=fee_cents(member_kind),
        )
    entry["places_left"] = int(foray["places"]) - taken - 1
    return entry


def record_find(
    store: Store,
    foray_id: int,
    species: str,
    edibility: str,
    weight_grams: int,
    found_at: str,
    identifier_name: str = "",
) -> Record:
    """Record a find; toxic and unknown finds name an identifier."""
    parse_ts(found_at, "found_at")
    return store.add(
        "mycology_finds",
        foray_id=foray_id,
        species=species,
        edibility=edibility,
        weight_grams=weight_grams,
        found_at=found_at,
        identifier_name=identifier_name,
    )


def verify_find(store: Store, find_id: int) -> Record:
    """Verify a recorded find; unnamed toxic finds stay recorded."""
    with store.transaction():
        find = store.get("mycology_finds", find_id)
        if find["status"] != "recorded":
            raise ConflictError(f"find #{find_id} is {find['status']}")
        if find["edibility"] != "edible" and not str(find["identifier_name"]).strip():
            raise ConflictError(f"find #{find_id} has no named identifier")
        return store.transition("mycology_finds", find_id, "verified")


def mycology_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Forays, fees, and verified edible weight in a window."""
    window = store.window(start, end)
    return {
        "forays": window.count("mycology_forays", "starts_at"),
        "bookings": window.count("mycology_bookings", "booked_at", status="booked"),
        "fees_cents": window.total("mycology_bookings", "fee_cents", "booked_at", status="booked"),
        "finds_by_edibility": window.groups("mycology_finds", "edibility", EDIBILITIES, "found_at"),
        "verified_edible_grams": window.total(
            "mycology_finds", "weight_grams", "found_at", status="verified", edibility="edible"
        ),
        "unverified_finds": store.count("mycology_finds", {"status": "recorded"}),
    }


def quote_mycology(members: int, guests: int, juniors: int) -> Record:
    """Exact party fee with the per-kind split stated."""
    return {
        "members": members,
        "guests": guests,
        "juniors": juniors,
        "fee_cents": party_fee_cents(members, guests, juniors),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(member_kinds=MEMBER_KINDS, edibilities=EDIBILITIES)
list_forays = commands.lister("mycology_forays", order="code", filters=("wood", "status"))
list_finds = commands.lister("mycology_finds", filters=("edibility", "status"))
foray_add = commands.delegate(add_foray, "code", "wood", "leader_name", "starts_at", "places:int")
foray_complete = commands.transitioner("mycology_forays", "completed")
foray_cancel = commands.transitioner("mycology_forays", "cancelled")
book = commands.delegate(book_place, "foray_id:int", "member_name", "member_kind", "booked_at")
find = commands.delegate(
    record_find,
    "foray_id:int",
    "species",
    "edibility",
    "weight_grams:int",
    "found_at",
    "identifier_name?",
)
find_verify = commands.delegate(verify_find, "id:int")
quote = commands.calculator(quote_mycology, "members:int", "guests:int", "juniors:int")
summary = commands.delegate(mycology_summary, "window")

COMMANDS = commands.registry(
    "mycology",
    ("catalogue", "Member kinds and edibilities.", catalogue),
    ("quote", "Exact party fee.", quote),
    ("forays", "Forays with leader names (manager).", list_forays),
    ("finds", "Finds with identifier names (manager).", list_finds),
    ("foray-add", "Plan a foray (manager).", foray_add),
    ("foray-complete", "Complete a foray (manager).", foray_complete),
    ("foray-cancel", "Cancel a foray (manager).", foray_cancel),
    ("find-verify", "Verify a find (manager).", find_verify),
    ("summary", "Mycology summary (manager).", summary),
    ("book", "Book a foray place.", book),
    ("find", "Record a find.", find),
)
