"""Fixed asset register: depreciation, impairment, disposal.

Rules unique to this slice:
- Every asset depreciates from purchase cost toward a salvage
  floor over a declared life in whole months, by one of two
  methods: straight line spreads cost-minus-salvage evenly,
  double-declining takes twice the straight rate off the
  falling balance. Book value is computed from the explicit
  valuation stamp, never typed, and never drops below salvage
  through depreciation alone.
- Whole months elapsed drive the curve: a valuation one day
  short of a month boundary still reads the previous month.
- Impairment is separate from depreciation: a damaged
  resurfacer writes down by a stated amount against the book
  value at that stamp, and may take the book below salvage but
  never below zero. Impairing past the book refuses.
- Disposal records proceeds and computes gain or loss against
  the impaired book value at disposal. Write-off is only for
  assets at salvage or past their life; a young asset with
  book value left must be sold or impaired, not vanished.
- Costs and proceeds are financial data: the register, every
  valuation, and the summary need a manager.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import recorded_spec, specs_of

CATEGORIES = ("plant", "vehicles", "skates", "furniture", "it")
METHODS = ("straight_line", "declining")
ASSET_STATUSES = ("in_use", "disposed", "written_off")


def months_elapsed(purchased_at: datetime, at: datetime) -> int:
    """Whole calendar months between purchase and a stamp."""
    if at < purchased_at:
        raise ValidationError("valuation cannot precede purchase")
    months = (at.year - purchased_at.year) * 12 + (at.month - purchased_at.month)
    if at.day < purchased_at.day:
        months -= 1
    return max(0, months)


def book_value_cents(
    cost_cents: int, salvage_cents: int, life_months: int, method: str, months: int
) -> int:
    """Depreciated book value after whole months, floored at salvage."""
    if cost_cents <= 0:
        raise ValidationError("cost_cents must be positive")
    if not 0 <= salvage_cents < cost_cents:
        raise ValidationError("salvage_cents must sit below cost")
    if life_months <= 0:
        raise ValidationError("life_months must be positive")
    if months < 0:
        raise ValidationError("months cannot be negative")
    if method == "straight_line":
        taken = (cost_cents - salvage_cents) * min(months, life_months) // life_months
        return cost_cents - taken
    if method == "declining":
        if months >= life_months:
            return salvage_cents
        value = cost_cents
        for _ in range(min(months, life_months)):
            value -= max(1, value * 2 // life_months)
            if value <= salvage_cents:
                return salvage_cents
        return max(salvage_cents, value)
    raise ValidationError(f"unknown depreciation method {method!r}")


def _check_asset(store: Store, values: Record) -> None:
    if int(values["salvage_cents"]) >= int(values["cost_cents"]):
        raise ValidationError("salvage_cents must sit below cost_cents")


ASSET_SPEC = spec(
    "fixed_assets",
    code=text(max_length=20),
    name=text(max_length=80),
    category=text(choices=CATEGORIES),
    purchased_at=stamp(),
    cost_cents=count(minimum=1, maximum=100_000_000),
    salvage_cents=money(default=0),
    life_months=count(minimum=12, maximum=240),
    method=text(choices=METHODS),
    disposed_at=text(max_length=40, required=False, default=""),
    disposal_cents=money(default=0),
    status=status("in_use", ASSET_STATUSES),
    unique=("code",),
    transitions={"in_use": ("disposed", "written_off")},
    validate=_check_asset,
)

VALUATION_SPEC = recorded_spec(
    "asset_valuations",
    asset_id=ref(),
    valued_at=stamp(),
    book_cents=money(),
    operator_name=text(max_length=80),
)

IMPAIRMENT_SPEC = recorded_spec(
    "asset_impairments",
    asset_id=ref(),
    impaired_at=stamp(),
    amount_cents=count(minimum=1, maximum=100_000_000),
    reason=text(max_length=120),
    operator_name=text(max_length=80),
)

SPECS = specs_of(ASSET_SPEC, VALUATION_SPEC, IMPAIRMENT_SPEC)


def register_asset(
    store: Store,
    code: str,
    name: str,
    category: str,
    purchased_at: str,
    cost_cents: int,
    salvage_cents: int,
    life_months: int,
    method: str,
) -> Record:
    """Register a fixed asset with its depreciation terms."""
    return store.add(
        "fixed_assets",
        code=code,
        name=name,
        category=category,
        purchased_at=purchased_at,
        cost_cents=cost_cents,
        salvage_cents=salvage_cents,
        life_months=life_months,
        method=method,
    )


def impaired_cents(store: Store, asset_id: int) -> int:
    """Total impairments standing against an asset."""
    return store.sum_field(
        "asset_impairments", "amount_cents", {"asset_id": asset_id, "status": "recorded"}
    )


def current_book_cents(store: Store, asset: Record, at: str) -> int:
    """Depreciated book at a stamp, net of impairments, floored at 0."""
    months = months_elapsed(
        parse_ts(str(asset["purchased_at"]), "purchased_at"), parse_ts(at, "at")
    )
    depreciated = book_value_cents(
        int(asset["cost_cents"]),
        int(asset["salvage_cents"]),
        int(asset["life_months"]),
        str(asset["method"]),
        months,
    )
    return max(0, depreciated - impaired_cents(store, int(asset["id"])))


def value_asset(store: Store, asset_id: int, valued_at: str, operator_name: str) -> Record:
    """Record a valuation at the computed book value."""
    asset = store.get_in("fixed_assets", asset_id, ("in_use",), "fixed asset")
    return store.add(
        "asset_valuations",
        asset_id=asset_id,
        valued_at=valued_at,
        book_cents=current_book_cents(store, asset, valued_at),
        operator_name=operator_name,
    )


def impair_asset(
    store: Store,
    asset_id: int,
    impaired_at: str,
    amount_cents: int,
    reason: str,
    operator_name: str,
) -> Record:
    """Write an asset down, never past its current book."""
    asset = store.get_in("fixed_assets", asset_id, ("in_use",), "fixed asset")
    book = current_book_cents(store, asset, impaired_at)
    if amount_cents > book:
        raise ValidationError(f"impairment {amount_cents} exceeds book value {book}")
    return store.add(
        "asset_impairments",
        asset_id=asset_id,
        impaired_at=impaired_at,
        amount_cents=amount_cents,
        reason=reason,
        operator_name=operator_name,
    )


def dispose_asset(store: Store, asset_id: int, disposed_at: str, disposal_cents: int) -> Record:
    """Dispose an asset; gain/loss is proceeds minus book."""
    asset = store.get_in("fixed_assets", asset_id, ("in_use",), "fixed asset")
    book = current_book_cents(store, asset, disposed_at)
    disposed = store.transition(
        "fixed_assets",
        asset_id,
        "disposed",
        {"disposed_at": disposed_at, "disposal_cents": disposal_cents},
    )
    return {**disposed, "book_cents": book, "gain_loss_cents": disposal_cents - book}


def write_off_asset(store: Store, asset_id: int, at: str) -> Record:
    """Write off only an asset at salvage or past its life."""
    asset = store.get_in("fixed_assets", asset_id, ("in_use",), "fixed asset")
    months = months_elapsed(
        parse_ts(str(asset["purchased_at"]), "purchased_at"), parse_ts(at, "at")
    )
    book = current_book_cents(store, asset, at)
    if months < int(asset["life_months"]) and book > int(asset["salvage_cents"]):
        raise ConflictError(f"asset #{asset_id} still carries {book} cents of book value")
    return store.transition("fixed_assets", asset_id, "written_off", {"disposed_at": at})


def asset_position(store: Store, asset_id: int, at: str) -> Record:
    """One asset's book position at an explicit stamp."""
    asset = store.get("fixed_assets", asset_id)
    return {
        "asset_id": asset_id,
        "code": asset["code"],
        "status": asset["status"],
        "cost_cents": asset["cost_cents"],
        "salvage_cents": asset["salvage_cents"],
        "impaired_cents": impaired_cents(store, asset_id),
        "book_cents": current_book_cents(store, asset, at),
    }


def assets_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Register totals, impairments, and disposals over a window."""
    w = store.window(start, end)
    return {
        "assets_by_category": w.groups("fixed_assets", "category", CATEGORIES),
        "assets_by_status": w.groups("fixed_assets", "status", ASSET_STATUSES),
        "cost_cents": w.total("fixed_assets", "cost_cents", "purchased_at"),
        "valuations": w.count("asset_valuations", "valued_at"),
        "impairment_cents": w.total("asset_impairments", "amount_cents", "impaired_at"),
        "disposal_cents": w.total("fixed_assets", "disposal_cents", "purchased_at"),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(categories=CATEGORIES, methods=METHODS)
list_assets = commands.lister("fixed_assets", order="code", filters=("category", "status"))
register = commands.delegate(
    register_asset,
    "code",
    "name",
    "category",
    "purchased_at",
    "cost_cents:int",
    "salvage_cents:int",
    "life_months:int",
    "method",
)
value = commands.delegate(value_asset, "asset_id:int", "valued_at", "@actor")
impair = commands.delegate(
    impair_asset, "asset_id:int", "impaired_at", "amount_cents:int", "reason", "@actor"
)
dispose = commands.delegate(dispose_asset, "asset_id:int", "disposed_at", "disposal_cents:int")
write_off = commands.delegate(write_off_asset, "asset_id:int", "at")
position = commands.delegate(asset_position, "asset_id:int", "at")
summary = commands.delegate(assets_summary, "window")

COMMANDS = commands.registry(
    "assets",
    ("catalogue", "Asset categories and methods.", catalogue),
    ("register-list", "Fixed asset register (manager).", list_assets),
    ("register", "Register a fixed asset (manager).", register),
    ("value", "Value an asset (manager).", value),
    ("impair", "Impair an asset (manager).", impair),
    ("dispose", "Dispose an asset (manager).", dispose),
    ("write-off", "Write off an asset (manager).", write_off),
    ("position", "One asset's book position (manager).", position),
    ("summary", "Asset summary (manager).", summary),
)
