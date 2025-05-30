"""Dynamic session pricing: rules, quotes, and price locks.

Rules unique to this slice:
- A pricing rule prices one session kind from a base in exact
  cents. Adjustments apply in a fixed order — peak multiplier,
  then occupancy uplift, then early-bird discount — each step
  rounded half-up to the cent in integer basis points, and the
  result is clamped between the rule's floor and cap. The same
  inputs always quote the same price; there is no typed price.
- Peak means a weekend session or a weekday start from 17:00 to
  21:00 UTC. Occupancy uplift only bites once occupancy reaches
  the rule's threshold; one basis point under it quotes flat.
- Early-bird needs whole days between quote and session at or
  past the rule's window; quoting after the session starts is
  refused outright.
- A price lock freezes a quoted price for a named customer for
  at most 72 hours and never past the session start. Redeeming
  after expiry is refused; expiring is an explicit sweep at an
  operator-supplied stamp, never a background guess.
- Rules retire, never delete, so old quotes stay explainable.
  Customer names and emails on locks are sensitive: the lock
  list and summary need a manager; the rule list is viewer-safe.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import recorded_spec, specs_of

SESSION_KINDS = ("public", "training", "league", "party", "school")
PEAK_START_HOUR = 17
PEAK_END_HOUR = 21
MAX_LOCK_HOURS = 72
LOCK_STATUSES = ("active", "redeemed", "expired", "cancelled")


def is_peak(session_at: datetime) -> bool:
    """Weekends and weekday evenings price as peak."""
    return session_at.weekday() >= 5 or PEAK_START_HOUR <= session_at.hour < PEAK_END_HOUR


def _apply_bps(cents: int, basis_points: int) -> int:
    return (cents * basis_points + 5_000) // 10_000


def quote_price(
    base_cents: int,
    peak_multiplier_bps: int,
    occupancy_threshold_bps: int,
    occupancy_uplift_bps: int,
    early_bird_discount_bps: int,
    early_bird_days: int,
    floor_cents: int,
    cap_cents: int,
    *,
    peak: bool,
    occupancy_bps: int,
    days_ahead: int,
) -> tuple[int, tuple[str, ...]]:
    """Price one session; returns the cents and adjustments applied."""
    if base_cents <= 0:
        raise ValidationError("base_cents must be positive")
    if floor_cents > cap_cents:
        raise ValidationError("floor_cents cannot exceed cap_cents")
    if not 0 <= occupancy_bps <= 10_000:
        raise ValidationError("occupancy_bps must be between 0 and 10000")
    price = base_cents
    applied: list[str] = []
    if peak and peak_multiplier_bps != 10_000:
        price = _apply_bps(price, peak_multiplier_bps)
        applied.append("peak")
    if occupancy_bps >= occupancy_threshold_bps and occupancy_uplift_bps:
        price = _apply_bps(price, 10_000 + occupancy_uplift_bps)
        applied.append("occupancy")
    if days_ahead >= early_bird_days and early_bird_discount_bps:
        price = _apply_bps(price, 10_000 - early_bird_discount_bps)
        applied.append("early_bird")
    clamped = min(max(price, floor_cents), cap_cents)
    if clamped != price:
        applied.append("floor" if clamped == floor_cents else "cap")
    return clamped, tuple(applied)


def _check_rule(store: Store, values: Record) -> None:
    if int(values["floor_cents"]) > int(values["cap_cents"]):
        raise ValidationError("floor_cents cannot exceed cap_cents")
    if not int(values["floor_cents"]) <= int(values["base_cents"]) <= int(values["cap_cents"]):
        raise ValidationError("base_cents must sit between floor and cap")


RULE_SPEC = spec(
    "pricing_rules",
    name=text(max_length=60),
    session_kind=text(choices=SESSION_KINDS),
    base_cents=count(minimum=1, maximum=1_000_000),
    peak_multiplier_bps=count(minimum=10_000, maximum=30_000, default=12_500),
    occupancy_threshold_bps=count(maximum=10_000, default=8_000),
    occupancy_uplift_bps=count(maximum=10_000, default=1_500),
    early_bird_discount_bps=count(maximum=9_000, default=1_000),
    early_bird_days=count(minimum=1, maximum=90, default=7),
    floor_cents=money(default=0),
    cap_cents=count(minimum=1, maximum=2_000_000),
    status=status("active", ("active", "retired")),
    unique=("name",),
    transitions={"active": ("retired",)},
    validate=_check_rule,
)

QUOTE_SPEC = recorded_spec(
    "price_quotes",
    rule_id=ref(),
    session_at=stamp(),
    quoted_at=stamp(),
    occupancy_bps=count(maximum=10_000),
    price_cents=money(),
    adjustments=text(max_length=60, required=False, default=""),
    operator_name=text(max_length=80),
)

LOCK_SPEC = spec(
    "price_locks",
    rule_id=ref(),
    customer_name=text(max_length=80),
    customer_email=email(),
    session_at=stamp(),
    locked_price_cents=money(),
    locked_at=stamp(),
    expires_at=stamp(),
    status=status("active", LOCK_STATUSES),
    transitions={"active": ("redeemed", "expired", "cancelled")},
)

SPECS = specs_of(RULE_SPEC, QUOTE_SPEC, LOCK_SPEC)


def add_rule(
    store: Store,
    name: str,
    session_kind: str,
    base_cents: int,
    cap_cents: int,
    peak_multiplier_bps: int,
    occupancy_threshold_bps: int,
    occupancy_uplift_bps: int,
    early_bird_discount_bps: int,
    early_bird_days: int,
    floor_cents: int,
) -> Record:
    """Add a pricing rule; the spec hook pins floor/base/cap order."""
    return store.add(
        "pricing_rules",
        name=name,
        session_kind=session_kind,
        base_cents=base_cents,
        cap_cents=cap_cents,
        peak_multiplier_bps=peak_multiplier_bps,
        occupancy_threshold_bps=occupancy_threshold_bps,
        occupancy_uplift_bps=occupancy_uplift_bps,
        early_bird_discount_bps=early_bird_discount_bps,
        early_bird_days=early_bird_days,
        floor_cents=floor_cents,
    )


def _priced(rule: Record, session_at: str, quoted_at: str, occupancy_bps: int) -> tuple[int, str]:
    session = parse_ts(session_at, "session_at")
    quoted = parse_ts(quoted_at, "quoted_at")
    if quoted >= session:
        raise ValidationError("a quote must precede the session start")
    days_ahead = (session - quoted).days
    price, applied = quote_price(
        int(rule["base_cents"]),
        int(rule["peak_multiplier_bps"]),
        int(rule["occupancy_threshold_bps"]),
        int(rule["occupancy_uplift_bps"]),
        int(rule["early_bird_discount_bps"]),
        int(rule["early_bird_days"]),
        int(rule["floor_cents"]),
        int(rule["cap_cents"]),
        peak=is_peak(session),
        occupancy_bps=occupancy_bps,
        days_ahead=days_ahead,
    )
    return price, ",".join(applied)


def quote_session(
    store: Store,
    rule_id: int,
    session_at: str,
    quoted_at: str,
    occupancy_bps: int,
    operator_name: str,
) -> Record:
    """Quote and record a session price under an active rule."""
    rule = store.get_in("pricing_rules", rule_id, ("active",), "pricing rule")
    price, adjustments = _priced(rule, session_at, quoted_at, occupancy_bps)
    return store.add(
        "price_quotes",
        rule_id=rule_id,
        session_at=session_at,
        quoted_at=quoted_at,
        occupancy_bps=occupancy_bps,
        price_cents=price,
        adjustments=adjustments,
        operator_name=operator_name,
    )


def lock_price(
    store: Store,
    rule_id: int,
    customer_name: str,
    customer_email: str,
    session_at: str,
    locked_at: str,
    occupancy_bps: int,
) -> Record:
    """Freeze today's quote for a customer, at most 72 hours."""
    rule = store.get_in("pricing_rules", rule_id, ("active",), "pricing rule")
    price, _adjustments = _priced(rule, session_at, locked_at, occupancy_bps)
    session = parse_ts(session_at, "session_at")
    locked = parse_ts(locked_at, "locked_at")
    expires = min(locked + timedelta(hours=MAX_LOCK_HOURS), session)
    return store.add(
        "price_locks",
        rule_id=rule_id,
        customer_name=customer_name,
        customer_email=customer_email,
        session_at=session_at,
        locked_price_cents=price,
        locked_at=locked_at,
        expires_at=format_ts(expires),
    )


def redeem_lock(store: Store, lock_id: int, at: str) -> Record:
    """Redeem a lock at an explicit stamp, never after expiry."""
    lock = store.get_in("price_locks", lock_id, ("active",), "price lock")
    moment = parse_ts(at, "at")
    if moment > parse_ts(str(lock["expires_at"]), "expires_at"):
        raise ConflictError(f"price lock #{lock_id} expired at {lock['expires_at']}")
    if moment < parse_ts(str(lock["locked_at"]), "locked_at"):
        raise ConflictError(f"price lock #{lock_id} cannot redeem before it was locked")
    return store.transition("price_locks", lock_id, "redeemed")


def expire_locks(store: Store, at: str) -> Record:
    """Sweep active locks whose expiry has passed by ``at``."""
    moment = parse_ts(at, "at")
    expired = 0
    for lock in store.list("price_locks", where={"status": "active"}, limit=500):
        if parse_ts(str(lock["expires_at"]), "expires_at") < moment:
            store.transition("price_locks", int(lock["id"]), "expired")
            expired += 1
    return {"expired": expired, "at": format_ts(moment)}


def pricing_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Quotes, average price, and lock outcomes over a window."""
    w = store.window(start, end)
    quotes = w.count("price_quotes", "quoted_at")
    total = w.total("price_quotes", "price_cents", "quoted_at")
    return {
        "rules_by_kind": w.groups("pricing_rules", "session_kind", SESSION_KINDS),
        "quotes": quotes,
        "average_quote_cents": total // quotes if quotes else 0,
        "locks_by_status": w.groups("price_locks", "status", LOCK_STATUSES),
        "locked_cents": w.total("price_locks", "locked_price_cents", "locked_at"),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    session_kinds=SESSION_KINDS,
    peak_start_hour=PEAK_START_HOUR,
    peak_end_hour=PEAK_END_HOUR,
    max_lock_hours=MAX_LOCK_HOURS,
)
list_rules = commands.lister("pricing_rules", order="name", filters=("session_kind", "status"))
add = commands.delegate(
    add_rule,
    "name",
    "session_kind",
    "base_cents:int",
    "cap_cents:int",
    "peak_multiplier_bps:int",
    "occupancy_threshold_bps:int",
    "occupancy_uplift_bps:int",
    "early_bird_discount_bps:int",
    "early_bird_days:int",
    "floor_cents:int",
)
retire = commands.dated_transitioner("pricing_rules", "retired")
quote = commands.delegate(
    quote_session, "rule_id:int", "session_at", "quoted_at", "occupancy_bps:int", "@actor"
)
list_locks = commands.lister("price_locks", order="expires_at", filters=("status",))
lock = commands.delegate(
    lock_price,
    "rule_id:int",
    "customer_name",
    "customer_email",
    "session_at",
    "locked_at",
    "occupancy_bps:int",
)
redeem = commands.delegate(redeem_lock, "lock_id:int", "at")
expire = commands.delegate(expire_locks, "at")
summary = commands.delegate(pricing_summary, "window")

COMMANDS = commands.registry(
    "pricing",
    ("catalogue", "Session kinds and peak hours.", catalogue),
    ("rules", "Pricing rules.", list_rules),
    ("add-rule", "Add a pricing rule (manager).", add),
    ("retire-rule", "Retire a pricing rule (manager).", retire),
    ("quote", "Quote a session price.", quote),
    ("locks", "Price locks (manager).", list_locks),
    ("lock", "Lock a quoted price for a customer.", lock),
    ("redeem", "Redeem a price lock.", redeem),
    ("expire-locks", "Expire lapsed price locks.", expire),
    ("summary", "Pricing summary (manager).", summary),
)
