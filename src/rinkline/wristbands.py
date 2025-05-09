"""Admission wristbands: colour stock for public sessions.

Rules unique to this slice:
- Each session colour is its own stock line. Bands are counted
  exactly — bought, issued to the desk, spoiled, and left — and
  the four numbers must reconcile: a desk issue larger than the
  shelf stock is refused inside its transaction, never allowed
  to drive the count negative and be explained later.
- Spoilage is recorded with a reason (torn, misprinted, wet) so
  a colour that keeps dying in the printer shows up as spoilage,
  not as missing admissions. Spoiled bands cannot pass the
  remaining stock either.
- Reorder point is per colour: the position report names every
  colour at or under its point, judged on stated stock, not on
  a guess about next Saturday.
- Stock lists are viewer-safe; buying and the summary carry
  exact cents and stay manager-only.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import recorded_spec, specs_of

BAND_COLOURS = ("red", "blue", "green", "yellow", "purple", "orange", "pink", "black")
SPOIL_REASONS = ("torn", "misprinted", "wet", "faded")
BAND_KINDS = ("paper", "vinyl", "fabric")


def remaining_bands(bought: int, issued: int, spoiled: int) -> int:
    """Shelf stock left from the three exact counters."""
    if min(bought, issued, spoiled) < 0:
        raise ValidationError("band counters cannot be negative")
    return bought - issued - spoiled


def spoilage_bps(bought: int, spoiled: int) -> int:
    """Spoiled share of everything bought, in basis points."""
    if bought <= 0:
        raise ValidationError("bought must be positive")
    if spoiled < 0:
        raise ValidationError("spoiled cannot be negative")
    return spoiled * 10_000 // bought


STOCK_SPEC = spec(
    "wristband_stock",
    colour=text(choices=BAND_COLOURS),
    kind=text(choices=BAND_KINDS),
    bought=count(maximum=1_000_000, default=0),
    issued=count(maximum=1_000_000, default=0),
    spoiled=count(maximum=1_000_000, default=0),
    reorder_point=count(maximum=100_000, default=500),
    status=status("active", ("active", "discontinued")),
    unique=("colour", "kind"),
    transitions={"active": ("discontinued",)},
)

PURCHASE_SPEC = recorded_spec(
    "wristband_purchases",
    stock_id=ref(),
    bought_at=stamp(),
    bands=count(minimum=1, maximum=1_000_000),
    cost_cents=money(),
    supplier=text(max_length=80),
)

ISSUE_SPEC = recorded_spec(
    "wristband_issues",
    stock_id=ref(),
    issued_at=stamp(),
    bands=count(minimum=1, maximum=100_000),
    desk=text(max_length=40),
    operator_name=text(max_length=80),
)

SPOIL_SPEC = recorded_spec(
    "wristband_spoilage",
    stock_id=ref(),
    spoiled_at=stamp(),
    bands=count(minimum=1, maximum=100_000),
    reason=text(choices=SPOIL_REASONS),
    operator_name=text(max_length=80),
)

SPECS = specs_of(STOCK_SPEC, PURCHASE_SPEC, ISSUE_SPEC, SPOIL_SPEC)


# -- service layer ---------------------------------------------------
def open_stock_line(store: Store, colour: str, kind: str, reorder_point: int) -> Record:
    """Open a colour/kind stock line with its reorder point."""
    return store.add("wristband_stock", colour=colour, kind=kind, reorder_point=reorder_point)


def _shelf(store: Store, stock_id: int) -> tuple[Record, int]:
    stock = store.get_in("wristband_stock", stock_id, ("active",), "wristband stock")
    shelf = remaining_bands(int(stock["bought"]), int(stock["issued"]), int(stock["spoiled"]))
    return stock, shelf


def buy_bands(
    store: Store, stock_id: int, bought_at: str, bands: int, cost_cents: int, supplier: str
) -> Record:
    """Buy bands onto a stock line at exact cents."""
    parse_ts(bought_at, "bought_at")
    with store.transaction():
        stock, shelf = _shelf(store, stock_id)
        entry = store.add(
            "wristband_purchases",
            stock_id=stock_id,
            bought_at=bought_at,
            bands=bands,
            cost_cents=cost_cents,
            supplier=supplier,
        )
        store.update("wristband_stock", stock_id, {"bought": int(stock["bought"]) + bands})
    entry["remaining"] = shelf + bands
    entry["cost_per_band_cents"] = cost_cents // bands
    return entry


def issue_bands(
    store: Store, stock_id: int, issued_at: str, bands: int, desk: str, operator_name: str
) -> Record:
    """Issue bands to a desk; the shelf cannot go negative."""
    parse_ts(issued_at, "issued_at")
    with store.transaction():
        stock, shelf = _shelf(store, stock_id)
        if bands > shelf:
            raise ConflictError(f"issuing {bands} bands passes the {shelf} on the shelf")
        entry = store.add(
            "wristband_issues",
            stock_id=stock_id,
            issued_at=issued_at,
            bands=bands,
            desk=desk,
            operator_name=operator_name,
        )
        store.update("wristband_stock", stock_id, {"issued": int(stock["issued"]) + bands})
    entry["remaining"] = shelf - bands
    return entry


def spoil_bands(
    store: Store, stock_id: int, spoiled_at: str, bands: int, reason: str, operator_name: str
) -> Record:
    """Record spoilage with its reason, bounded by the shelf."""
    parse_ts(spoiled_at, "spoiled_at")
    with store.transaction():
        stock, shelf = _shelf(store, stock_id)
        if bands > shelf:
            raise ConflictError(f"spoiling {bands} bands passes the {shelf} on the shelf")
        entry = store.add(
            "wristband_spoilage",
            stock_id=stock_id,
            spoiled_at=spoiled_at,
            bands=bands,
            reason=reason,
            operator_name=operator_name,
        )
        store.update("wristband_stock", stock_id, {"spoiled": int(stock["spoiled"]) + bands})
    entry["remaining"] = shelf - bands
    return entry


def stock_position(store: Store) -> Record:
    """Every colour's shelf count and reorder flag."""
    lines: list[Record] = []
    for stock in store.list("wristband_stock", order="colour", limit=500):
        shelf = remaining_bands(int(stock["bought"]), int(stock["issued"]), int(stock["spoiled"]))
        lines.append(
            {
                "stock_id": stock["id"],
                "colour": stock["colour"],
                "kind": stock["kind"],
                "remaining": shelf,
                "reorder_point": stock["reorder_point"],
                "reorder_due": shelf <= int(stock["reorder_point"]),
                "spoilage_bps": (
                    spoilage_bps(int(stock["bought"]), int(stock["spoiled"]))
                    if int(stock["bought"]) > 0
                    else 0
                ),
            }
        )
    return {
        "lines": lines,
        "reorder_due": sum(1 for line in lines if line["reorder_due"]),
    }


def band_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Bought, issued, and spoiled bands with purchase money."""
    w = store.window(start, end)
    return {
        "purchases": w.count("wristband_purchases", "bought_at"),
        "bands_bought": w.total("wristband_purchases", "bands", "bought_at"),
        "purchase_cost_cents": w.total("wristband_purchases", "cost_cents", "bought_at"),
        "issues": w.count("wristband_issues", "issued_at"),
        "bands_issued": w.total("wristband_issues", "bands", "issued_at"),
        "spoilage_rows": w.count("wristband_spoilage", "spoiled_at"),
        "bands_spoiled": w.total("wristband_spoilage", "bands", "spoiled_at"),
        "stock_by_colour": w.groups("wristband_stock", "colour", BAND_COLOURS),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    band_colours=BAND_COLOURS, band_kinds=BAND_KINDS, spoil_reasons=SPOIL_REASONS
)
list_stock = commands.lister("wristband_stock", order="colour", filters=("colour", "status"))
open_line = commands.delegate(open_stock_line, "colour", "kind", "reorder_point:int")
buy = commands.delegate(
    buy_bands, "stock_id:int", "bought_at", "bands:int", "cost_cents:int", "supplier"
)
issue = commands.delegate(
    issue_bands, "stock_id:int", "issued_at", "bands:int", "desk", "operator_name"
)
spoil = commands.delegate(
    spoil_bands, "stock_id:int", "spoiled_at", "bands:int", "reason", "operator_name"
)
position = commands.delegate(stock_position)
discontinue = commands.dated_transitioner("wristband_stock", "discontinued")
summary = commands.delegate(band_summary, "window")

COMMANDS = commands.registry(
    "wristbands",
    ("catalogue", "Band colours, kinds, and spoil reasons.", catalogue),
    ("stock", "Wristband stock lines.", list_stock),
    ("open", "Open a stock line (manager).", open_line),
    ("buy", "Buy wristbands (manager).", buy),
    ("issue", "Issue bands to a desk.", issue),
    ("spoil", "Record spoiled bands.", spoil),
    ("position", "Shelf counts and reorder flags.", position),
    ("discontinue", "Discontinue a stock line (manager).", discontinue),
    ("summary", "Wristband summary (manager).", summary),
)
