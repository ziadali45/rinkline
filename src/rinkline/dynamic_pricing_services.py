"""Service layer for dynamic pricing: transactional logic.

Constants, pure rules, validators, and specs live in
``dynamic_pricing_domain``; this module keeps the functions that read
and write through the store.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline.dates import format_ts, parse_ts
from rinkline.dynamic_pricing_domain import (
    LOCK_STATUSES,
    MAX_LOCK_HOURS,
    SESSION_KINDS,
    is_peak,
    quote_price,
)
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store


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
