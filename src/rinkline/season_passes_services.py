"""Service layer for season_passes: transactional logic over ``season_passes_domain``.

Split from ``season_passes`` so the declarative and transactional half
reads separately from the CLI wiring; ``season_passes`` re-exports these
names for existing callers.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError
from rinkline.season_passes_domain import DENIALS as DENIALS
from rinkline.season_passes_domain import GATES as GATES
from rinkline.season_passes_domain import MAX_FREEZE_DAYS as MAX_FREEZE_DAYS
from rinkline.season_passes_domain import PASS_KINDS as PASS_KINDS
from rinkline.season_passes_domain import PASS_SPEC as PASS_SPEC
from rinkline.season_passes_domain import PRODUCT_SPEC as PRODUCT_SPEC
from rinkline.season_passes_domain import SCAN_SPEC as SCAN_SPEC
from rinkline.season_passes_domain import SPECS as SPECS
from rinkline.season_passes_domain import _denial as _denial
from rinkline.season_passes_domain import _validate_pass as _validate_pass
from rinkline.season_passes_domain import _validate_product as _validate_product
from rinkline.season_passes_domain import _validate_scan as _validate_scan
from rinkline.season_passes_domain import frozen_extension_days as frozen_extension_days
from rinkline.season_passes_domain import prorated_price_cents as prorated_price_cents
from rinkline.store import Record


@commands.options()
def catalogue(_ctx: commands.Context, _args: commands.Args) -> Record:
    """Pass kinds, gates, and the freeze cap; viewer-safe."""
    return {
        "kinds": list(PASS_KINDS),
        "gates": list(GATES),
        "max_freeze_days": MAX_FREEZE_DAYS,
        "denial_reasons": list(DENIALS),
    }


add_product = commands.creator(
    "season_pass_products",
    ("name", "kind", "starts_at", "ends_at", "price_cents", "max_entries", "guest_entries"),
)
list_products = commands.lister(
    "season_pass_products", order="starts_at", filters=("kind", "status")
)
list_passes = commands.lister("season_passes", order="expires_at", filters=("status",))
list_scans = commands.lister("season_pass_scans", order="scanned_at", filters=("result", "gate"))


@commands.options("product_id", "at")
def quote(ctx: commands.Context, args: commands.Args) -> Record:
    """Pro-rated price of a product if sold at an explicit instant."""
    product = ctx.store.get("season_pass_products", commands.require_int(args, "product_id"))
    at = commands.require(args, "at")
    commands.require_date(args, "at")
    return {
        "product": product["name"],
        "kind": product["kind"],
        "full_price_cents": product["price_cents"],
        "price_cents": prorated_price_cents(
            int(product["price_cents"]), str(product["starts_at"]), str(product["ends_at"]), at
        ),
        "max_entries": product["max_entries"],
        "expires_at": product["ends_at"],
    }


@commands.options("product_id", "holder_name", "holder_email", "sold_at")
def sell(ctx: commands.Context, args: commands.Args) -> Record:
    """Sell one pass at the exact pro-rated price for the sale date."""
    product = ctx.store.get("season_pass_products", commands.require_int(args, "product_id"))
    if product["status"] != "on_sale":
        raise ConflictError(f"product {product['name']} is {product['status']}")
    sold_at = commands.require(args, "sold_at")
    price = prorated_price_cents(
        int(product["price_cents"]), str(product["starts_at"]), str(product["ends_at"]), sold_at
    )
    return ctx.store.create(
        "season_passes",
        {
            "product_id": product["id"],
            "holder_name": commands.require(args, "holder_name"),
            "holder_email": commands.require(args, "holder_email"),
            "sold_at": sold_at,
            "valid_from": product["starts_at"],
            "expires_at": product["ends_at"],
            "max_entries": product["max_entries"],
            "paid_cents": price,
        },
    )


@commands.options("pass_id", "scanned_at", "gate", "session_kind")
def scan(ctx: commands.Context, args: commands.Args) -> Record:
    """Record one gate scan; admission consumes exactly one entry."""
    entry = ctx.store.get("season_passes", commands.require_int(args, "pass_id"))
    product = ctx.store.get("season_pass_products", int(entry["product_id"]))
    scanned_at = commands.require(args, "scanned_at")
    commands.require_date(args, "scanned_at")
    reason = _denial(entry, product, scanned_at, commands.require(args, "session_kind"))
    with ctx.store.transaction():
        if reason:
            return ctx.store.create(
                "season_pass_scans",
                {
                    "pass_id": entry["id"],
                    "scanned_at": scanned_at,
                    "gate": commands.require(args, "gate"),
                    "session_kind": commands.require(args, "session_kind"),
                    "result": "denied",
                    "denial_reason": reason,
                    "entries_left_after": int(entry["max_entries"]) - int(entry["entries_used"]),
                },
            )
        used = int(entry["entries_used"]) + 1
        ctx.store.update("season_passes", int(entry["id"]), {"entries_used": used})
        return ctx.store.create(
            "season_pass_scans",
            {
                "pass_id": entry["id"],
                "scanned_at": scanned_at,
                "gate": commands.require(args, "gate"),
                "session_kind": commands.require(args, "session_kind"),
                "result": "admitted",
                "entries_left_after": int(entry["max_entries"]) - used,
            },
        )


@commands.options("id", "at")
def freeze(ctx: commands.Context, args: commands.Args) -> Record:
    """Freeze a live pass from an explicit date (manager)."""
    commands.require_date(args, "at")
    return ctx.store.transition(
        "season_passes", commands.require_int(args, "id"), "frozen", {"frozen_at": args["at"]}
    )


@commands.options("id", "at")
def unfreeze(ctx: commands.Context, args: commands.Args) -> Record:
    """Unfreeze, extending expiry by the capped frozen days."""
    entry = commands.get_guarded(
        ctx, "season_passes", args, ("frozen",), "pass #{id} is {status}, not frozen"
    )
    at = commands.require(args, "at")
    credited = frozen_extension_days(str(entry["frozen_at"]), at)
    new_expiry = parse_ts(str(entry["expires_at"])) + timedelta(days=credited)
    return ctx.store.transition(
        "season_passes",
        int(entry["id"]),
        "active",
        {
            "expires_at": format_ts(new_expiry),
            "frozen_at": None,
            "frozen_days_total": int(entry["frozen_days_total"]) + credited,
        },
    )


@commands.options("at")
def expire(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Expire live passes whose window ended by an explicit date."""
    at = commands.require_date(args, "at")
    expired: list[Record] = []
    with ctx.store.transaction():
        due = ctx.store.list_between(
            "season_passes",
            "expires_at",
            "0001-01-01T00:00:00Z",
            format_ts(at + timedelta(seconds=1)),
        )
        for entry in due:
            if entry["status"] in ("active", "frozen"):
                expired.append(ctx.store.transition("season_passes", int(entry["id"]), "expired"))
    return expired


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Sales, scans, and unused-entry liability over a window."""
    sold = commands.window_rows(ctx.store, "season_passes", "sold_at", args)
    scans = commands.window_rows(ctx.store, "season_pass_scans", "scanned_at", args)
    live = [row for row in ctx.store.list("season_passes") if row["status"] in ("active", "frozen")]
    unused = sum(int(row["max_entries"]) - int(row["entries_used"]) for row in live)
    return {
        "passes_sold": len(sold),
        "revenue_cents": commands.total_cents(sold, "paid_cents"),
        "admissions": sum(1 for row in scans if row["result"] == "admitted"),
        "denials": sum(1 for row in scans if row["result"] == "denied"),
        "live_passes": len(live),
        "unused_entries": unused,
    }
