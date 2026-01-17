"""Season pass domain: proration, freezes, and gate specs.

Pass kinds, prorated pricing, frozen-day extension, denial
reasons, validators, and specs, split from selling and scanning.
"""

from __future__ import annotations

from rinkline.dates import parse_ts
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
