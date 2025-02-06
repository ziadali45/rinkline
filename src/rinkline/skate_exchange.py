"""Skate exchange: second-hand kit listings, checks, and sales.

Rules unique to this slice:
- Safety kit is never resold: helmets and mouthguards are refused
  at listing, whatever their condition, because a crashed helmet
  looks exactly like a sound one. Skates, sticks, pads, and bags
  list only after a condition check grades them A to D; grade D
  is refused as unsellable.
- Valuation is mechanical: the asking price may not pass the
  grade's fraction of the original price (A 60%, B 45%, C 30%),
  computed in exact cents. Commission is 15% of the sale price,
  rounded to the cent, and the seller payout is the remainder;
  both derive from the recorded sale, never typed.
- A listing runs thirty days, then expires unsold back to the
  seller. A sold item cannot be sold again, and a withdrawn
  listing cannot be revived — relist it honestly.
- Seller names and money make listings and the summary
  manager-only. The catalogue and grade fractions are
  viewer-safe; condition checks need an operator.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, money, ref, spec, stamp, status, text

ITEM_KINDS = ("skates", "stick", "pads", "gloves", "bag", "jersey", "helmet", "mouthguard")
REFUSED_KINDS = ("helmet", "mouthguard")
GRADES = ("A", "B", "C", "D")
GRADE_FRACTION_PCT = {"A": 60, "B": 45, "C": 30, "D": 0}
COMMISSION_PCT = 15
LISTING_DAYS = 30


def max_asking_cents(original_cents: int, grade: str) -> int:
    """Highest lawful asking price for a grade, exact cents."""
    if original_cents < 1:
        raise ValidationError("original_cents must be positive")
    try:
        fraction = GRADE_FRACTION_PCT[grade]
    except KeyError:
        raise ValidationError(f"grade must be one of {GRADES}: {grade!r}") from None
    return original_cents * fraction // 100


def commission_cents(sale_cents: int) -> int:
    """Exchange commission at fifteen percent, rounded."""
    if sale_cents < 1:
        raise ValidationError("sale_cents must be positive")
    return round(sale_cents * COMMISSION_PCT / 100)


def listing_expiry(listed_at: str) -> str:
    """Expiry thirty days after listing, exact."""
    return format_ts(parse_ts(listed_at, "listed_at") + timedelta(days=LISTING_DAYS))


def _validate_listing(store: Store, values: Record) -> None:
    if values["kind"] in REFUSED_KINDS:
        raise ValidationError(f"{values['kind']}s are never resold")
    if values["grade"] == "D":
        raise ValidationError("grade D kit is unsellable")
    ceiling = max_asking_cents(int(values["original_cents"]), str(values["grade"]))
    if int(values["asking_cents"]) > ceiling:
        raise ValidationError(f"asking price passes the grade ceiling {ceiling}")
    check = store.get("exchange_checks", int(values["check_id"]))
    if check["status"] != "passed" and "id" not in values:
        raise ConflictError(f"condition check #{check['id']} is {check['status']}")


CHECK_SPEC = spec(
    "exchange_checks",
    kind=text(choices=ITEM_KINDS),
    grade=text(choices=GRADES),
    checked_at=stamp(),
    checker_name=text(max_length=80),
    notes=text(max_length=200, required=False, default=""),
    status=status("passed", ("passed", "failed")),
    transitions={"passed": ("failed",)},
)

LISTING_SPEC = spec(
    "exchange_listings",
    check_id=ref(),
    seller_name=text(max_length=80),
    kind=text(choices=ITEM_KINDS),
    grade=text(choices=GRADES),
    size_label=text(max_length=40),
    original_cents=money(),
    asking_cents=money(),
    listed_at=stamp(),
    expires_at=stamp(),
    sold_at=stamp(required=False),
    sale_cents=money(default=0),
    commission_cents=money(default=0),
    payout_cents=money(default=0),
    status=status("listed", ("listed", "sold", "expired", "withdrawn")),
    transitions={"listed": ("sold", "expired", "withdrawn")},
    validate=_validate_listing,
)

SPECS = {s.table: s for s in (CHECK_SPEC, LISTING_SPEC)}


# -- service layer ---------------------------------------------------
def record_check(
    store: Store, kind: str, grade: str, checked_at: str, checker_name: str, notes: str
) -> Record:
    """Grade an item; safety kit and grade D fail the check."""
    parse_ts(checked_at, "checked_at")
    passed = kind not in REFUSED_KINDS and grade != "D"
    entry = store.create(
        "exchange_checks",
        {
            "kind": kind,
            "grade": grade,
            "checked_at": checked_at,
            "checker_name": checker_name,
            "notes": notes,
            "status": "passed" if passed else "failed",
        },
    )
    entry["sellable"] = passed
    return entry


def list_item(
    store: Store,
    check_id: int,
    seller_name: str,
    kind: str,
    grade: str,
    size_label: str,
    original_cents: int,
    asking_cents: int,
    listed_at: str,
) -> Record:
    """List a checked item inside its grade ceiling."""
    check = store.get("exchange_checks", check_id)
    if check["kind"] != kind or check["grade"] != grade:
        raise ValidationError("listing kind and grade must match the condition check")
    entry = store.create(
        "exchange_listings",
        {
            "check_id": check_id,
            "seller_name": seller_name,
            "kind": kind,
            "grade": grade,
            "size_label": size_label,
            "original_cents": original_cents,
            "asking_cents": asking_cents,
            "listed_at": listed_at,
            "expires_at": listing_expiry(listed_at),
        },
    )
    entry["ceiling_cents"] = max_asking_cents(original_cents, grade)
    return entry


def sell_item(store: Store, listing_id: int, sale_cents: int, sold_at: str) -> Record:
    """Sell once, inside the listing window, commission derived."""
    listing = store.get("exchange_listings", listing_id)
    if listing["status"] != "listed":
        raise ConflictError(f"listing #{listing_id} is {listing['status']}")
    if parse_ts(sold_at, "sold_at") > parse_ts(str(listing["expires_at"])):
        raise ConflictError(f"listing expired at {listing['expires_at']}")
    if sale_cents > int(listing["asking_cents"]):
        raise ValidationError("sale price passes the asking price")
    commission = commission_cents(sale_cents)
    return store.transition(
        "exchange_listings",
        listing_id,
        "sold",
        {
            "sold_at": sold_at,
            "sale_cents": sale_cents,
            "commission_cents": commission,
            "payout_cents": sale_cents - commission,
        },
    )


def expire_listings(store: Store, at: datetime) -> list[Record]:
    """Expire unsold listings past their date at an instant."""
    expired: list[Record] = []
    with store.transaction():
        for row in store.list("exchange_listings", where={"status": "listed"}, order="expires_at"):
            if parse_ts(str(row["expires_at"])) <= at:
                expired.append(store.transition("exchange_listings", int(row["id"]), "expired"))
    return expired


def exchange_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Listings, sales, commission, and payouts over a window."""
    return {
        "listed": store.count_between("exchange_listings", "listed_at", start, end),
        "sold": store.count_between(
            "exchange_listings", "listed_at", start, end, {"status": "sold"}
        ),
        "expired": store.count_between(
            "exchange_listings", "listed_at", start, end, {"status": "expired"}
        ),
        "sales_cents": store.sum_between(
            "exchange_listings", "sale_cents", "listed_at", start, end
        ),
        "commission_cents": store.sum_between(
            "exchange_listings", "commission_cents", "listed_at", start, end
        ),
        "payout_cents": store.sum_between(
            "exchange_listings", "payout_cents", "listed_at", start, end
        ),
        "by_kind": store.group_counts(
            "exchange_listings",
            "kind",
            window=("listed_at", start, end),
            choices=tuple(k for k in ITEM_KINDS if k not in REFUSED_KINDS),
        ),
        "checks_failed": store.count_between(
            "exchange_checks", "checked_at", start, end, {"status": "failed"}
        ),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    item_kinds=ITEM_KINDS,
    refused_kinds=REFUSED_KINDS,
    grades=GRADES,
    grade_fraction_pct=dict(GRADE_FRACTION_PCT),
    commission_pct=COMMISSION_PCT,
    listing_days=LISTING_DAYS,
)
list_listings = commands.lister(
    "exchange_listings", order="listed_at", filters=("status", "kind", "grade")
)
check = commands.delegate(record_check, "kind", "grade", "checked_at", "checker_name", "notes?")
list_cmd = commands.delegate(
    list_item,
    "check_id:int",
    "seller_name",
    "kind",
    "grade",
    "size_label",
    "original_cents:int",
    "asking_cents:int",
    "listed_at",
)
sell = commands.delegate(sell_item, "id:int", "sale_cents:int", "sold_at")
expire = commands.delegate(expire_listings, "at:date")
withdraw = commands.dated_transitioner("exchange_listings", "withdrawn")
summary = commands.delegate(exchange_summary, "window")

COMMANDS = commands.registry(
    "exchange",
    ("catalogue", "Kinds, grades, commission.", catalogue),
    ("check", "Condition-check an item.", check),
    ("list", "List an item (manager).", list_cmd),
    ("listings", "Listing register (manager).", list_listings),
    ("sell", "Sell a listing (manager).", sell),
    ("expire", "Expire stale listings (manager).", expire),
    ("withdraw", "Withdraw a listing (manager).", withdraw),
    ("summary", "Exchange summary (manager).", summary),
)
