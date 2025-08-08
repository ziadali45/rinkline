"""Service layer for season_passes: specs, pure rules, and domain logic.

Split from ``season_passes`` so the declarative and transactional half
reads separately from the CLI wiring; ``season_passes`` re-exports these
names for existing callers.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, email, money, ref, stamp, status, text

PASS_KINDS = ("public_skate", "stick_and_puck", "freestyle", "all_access")
GATES = ("main", "rink_b", "players", "accessible")
MAX_FREEZE_DAYS = 30
DENIALS = ("not_started", "expired", "frozen", "revoked", "entries_exhausted", "wrong_kind")


def prorated_price_cents(price_cents: int, starts_at: str, ends_at: str, sold_at: str) -> int:
    """Exact pro-rata price for the whole days left in the window."""
    start = parse_ts(starts_at, "starts_at")
    end = parse_ts(ends_at, "ends_at")
    sold = parse_ts(sold_at, "sold_at")
    if end <= start:
        raise ValidationError("product window must end after it starts")
    if sold >= end:
        raise ValidationError("cannot sell a pass whose window has ended")
    total_days = (end - start).days
    if total_days < 1:
        raise ValidationError("product window must span at least one whole day")
    if sold <= start:
        return price_cents
    remaining_days = (end - sold).days
    return price_cents * remaining_days // total_days


def frozen_extension_days(frozen_at: str, unfrozen_at: str) -> int:
    """Whole frozen days credited back, capped per freeze."""
    frozen = parse_ts(frozen_at, "frozen_at")
    unfrozen = parse_ts(unfrozen_at, "unfrozen_at")
    if unfrozen < frozen:
        raise ValidationError("unfreeze date is before the freeze date")
    return min((unfrozen - frozen).days, MAX_FREEZE_DAYS)


def _validate_product(_store: Store, values: Record) -> None:
    if parse_ts(str(values["ends_at"])) <= parse_ts(str(values["starts_at"])):
        raise ValidationError("product ends_at must be after starts_at")
    if int(values["max_entries"]) < 1:
        raise ValidationError("max_entries must be at least 1")


def _validate_pass(store: Store, values: Record) -> None:
    product = store.get("season_pass_products", int(values["product_id"]))
    if "id" not in values and product["status"] != "on_sale":  # sale-time gate only
        raise ConflictError(f"product {product['name']} is {product['status']}")
    if parse_ts(str(values["expires_at"])) <= parse_ts(str(values["valid_from"])):
        raise ValidationError("pass expires_at must be after valid_from")
    if int(values["entries_used"]) > int(values["max_entries"]):
        raise ValidationError("entries_used exceeds the pass entry cap")
    for other in store.list("season_passes", where={"holder_email": values["holder_email"]}):
        if other["id"] == values.get("id"):
            continue
        if int(other["product_id"]) == int(values["product_id"]) and other["status"] in (
            "active",
            "frozen",
        ):
            raise ConflictError(
                f"{values['holder_email']} already holds a live pass for this product"
            )


def _validate_scan(store: Store, values: Record) -> None:
    entry = store.get("season_passes", int(values["pass_id"]))
    if values["result"] == "admitted" and entry["status"] != "active":
        raise ConflictError(f"pass #{entry['id']} is {entry['status']}, cannot admit")


PRODUCT_SPEC = Spec(
    table="season_pass_products",
    fields=(
        text("name", max_length=60),
        text("kind", choices=PASS_KINDS),
        stamp("starts_at"),
        stamp("ends_at"),
        money("price_cents"),
        count("max_entries", minimum=1, maximum=10_000),
        count("guest_entries", maximum=100, default=0),
        status("on_sale", ("on_sale", "withdrawn", "archived")),
    ),
    unique=("name",),
    transitions={"on_sale": ("withdrawn", "archived"), "withdrawn": ("on_sale", "archived")},
    validate=_validate_product,
)

PASS_SPEC = Spec(
    table="season_passes",
    fields=(
        ref("product_id"),
        text("holder_name", max_length=80),
        email("holder_email"),
        stamp("sold_at"),
        stamp("valid_from"),
        stamp("expires_at"),
        count("max_entries", minimum=1, maximum=10_000),
        count("entries_used", maximum=10_000, default=0),
        money("paid_cents"),
        stamp("frozen_at", required=False),
        count("frozen_days_total", maximum=365, default=0),
        status("active", ("active", "frozen", "expired", "revoked")),
    ),
    transitions={
        "active": ("frozen", "expired", "revoked"),
        "frozen": ("active", "expired", "revoked"),
    },
    validate=_validate_pass,
)

SCAN_SPEC = Spec(
    table="season_pass_scans",
    fields=(
        ref("pass_id"),
        stamp("scanned_at"),
        text("gate", choices=GATES),
        text("session_kind", choices=PASS_KINDS),
        text("result", choices=("admitted", "denied")),
        text("denial_reason", choices=("", *DENIALS), required=False, default=""),
        count("entries_left_after", maximum=10_000, default=0),
    ),
    validate=_validate_scan,
)

SPECS = {spec.table: spec for spec in (PRODUCT_SPEC, PASS_SPEC, SCAN_SPEC)}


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


def _denial(entry: Record, product: Record, at: str, session_kind: str) -> str:
    moment = parse_ts(at, "scanned_at")
    if entry["status"] == "frozen":
        return "frozen"
    if entry["status"] == "revoked":
        return "revoked"
    if moment < parse_ts(str(entry["valid_from"])):
        return "not_started"
    if moment >= parse_ts(str(entry["expires_at"])) or entry["status"] == "expired":
        return "expired"
    if int(entry["entries_used"]) >= int(entry["max_entries"]):
        return "entries_exhausted"
    if product["kind"] != "all_access" and session_kind != product["kind"]:
        return "wrong_kind"
    return ""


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
