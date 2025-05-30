"""Guest wifi: vouchers, device sessions, and abuse control.

Rules unique to this slice:
- Vouchers come in three tiers with fixed minutes, device caps,
  and bandwidth: basic is one device for an hour, streaming two
  devices for four hours, team ten devices for a full event day.
  The operator picks a tier; the numbers are never typed.
- A voucher code is two groups of four capitals/digits, unique,
  and expires at most thirty days after issue. Starting a session
  after expiry, or on a revoked or exhausted voucher, refuses.
- Concurrent open sessions may never exceed the tier's device
  cap, checked inside the write transaction, so a shared code
  cannot quietly seat a whole stand.
- Session minutes are whole started minutes. Ending a session
  that overran the remaining balance consumes exactly the
  balance and exhausts the voucher; it never goes negative.
- Three abuse reports against one voucher revoke it in the same
  transaction as the third report. Voucher codes are credentials:
  the voucher list and summary need a manager.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, ref, spec, stamp, status, text
from rinkline.store_spec import recorded_spec, specs_of

TIERS: dict[str, dict[str, int]] = {
    "basic": {"minutes": 60, "max_devices": 1, "mbps": 10},
    "streaming": {"minutes": 240, "max_devices": 2, "mbps": 50},
    "team": {"minutes": 480, "max_devices": 10, "mbps": 100},
}
MAX_VALIDITY_DAYS = 30
ABUSE_REVOKE_AT = 3
VOUCHER_STATUSES = ("issued", "active", "exhausted", "expired", "revoked")
ABUSE_KINDS = ("sharing", "overuse", "blocked_content")


def remaining_minutes(total_minutes: int, used_minutes: int) -> int:
    """Balance left on a voucher, never below zero."""
    if total_minutes <= 0:
        raise ValidationError("total_minutes must be positive")
    if used_minutes < 0:
        raise ValidationError("used_minutes cannot be negative")
    return max(0, total_minutes - used_minutes)


def session_minutes(started_at: datetime, ended_at: datetime) -> int:
    """Whole started minutes between two stamps."""
    if ended_at < started_at:
        raise ValidationError("a session cannot end before it starts")
    seconds = (ended_at - started_at).total_seconds()
    return int(-(-seconds // 60))


VOUCHER_SPEC = spec(
    "wifi_vouchers",
    code=text(max_length=9, pattern=r"[A-Z0-9]{4}-[A-Z0-9]{4}"),
    tier=text(choices=tuple(TIERS)),
    total_minutes=count(minimum=1, maximum=10_000),
    max_devices=count(minimum=1, maximum=50),
    used_minutes=count(maximum=10_000, default=0),
    issued_at=stamp(),
    expires_at=stamp(),
    status=status("issued", VOUCHER_STATUSES),
    unique=("code",),
    transitions={
        "issued": ("active", "expired", "revoked"),
        "active": ("exhausted", "expired", "revoked"),
    },
)

SESSION_SPEC = spec(
    "wifi_sessions",
    voucher_id=ref(),
    device_label=text(max_length=60),
    started_at=stamp(),
    ended_at=text(max_length=40, required=False, default=""),
    minutes_used=count(maximum=10_000, default=0),
    status=status("open", ("open", "closed", "void")),
    transitions={"open": ("closed", "void")},
)

ABUSE_SPEC = recorded_spec(
    "wifi_abuse_reports",
    voucher_id=ref(),
    kind=text(choices=ABUSE_KINDS),
    reported_at=stamp(),
    reporter_name=text(max_length=80),
    detail=text(max_length=200, required=False, default=""),
)

SPECS = specs_of(VOUCHER_SPEC, SESSION_SPEC, ABUSE_SPEC)


def issue_voucher(store: Store, code: str, tier: str, issued_at: str, expires_at: str) -> Record:
    """Issue a voucher; tier numbers come from the catalogue."""
    if tier not in TIERS:
        raise ValidationError(f"unknown wifi tier {tier!r}")
    issued = parse_ts(issued_at, "issued_at")
    expires = parse_ts(expires_at, "expires_at")
    if expires <= issued:
        raise ValidationError("expires_at must be after issued_at")
    if expires - issued > timedelta(days=MAX_VALIDITY_DAYS):
        raise ValidationError(f"a voucher lasts at most {MAX_VALIDITY_DAYS} days")
    return store.add(
        "wifi_vouchers",
        code=code,
        tier=tier,
        total_minutes=TIERS[tier]["minutes"],
        max_devices=TIERS[tier]["max_devices"],
        issued_at=issued_at,
        expires_at=expires_at,
    )


def start_session(store: Store, voucher_id: int, device_label: str, started_at: str) -> Record:
    """Open a device session against a live voucher."""
    voucher = store.get_in("wifi_vouchers", voucher_id, ("issued", "active"), "wifi voucher")
    started = parse_ts(started_at, "started_at")
    if started < parse_ts(str(voucher["issued_at"]), "issued_at"):
        raise ConflictError(f"voucher #{voucher_id} is not issued yet")
    if started >= parse_ts(str(voucher["expires_at"]), "expires_at"):
        raise ConflictError(f"voucher #{voucher_id} expired at {voucher['expires_at']}")
    if remaining_minutes(int(voucher["total_minutes"]), int(voucher["used_minutes"])) == 0:
        raise ConflictError(f"voucher #{voucher_id} has no minutes left")
    open_now = store.count("wifi_sessions", {"voucher_id": voucher_id, "status": "open"})
    if open_now >= int(voucher["max_devices"]):
        raise ConflictError(f"voucher #{voucher_id} already has {open_now} devices connected")
    session = store.add(
        "wifi_sessions",
        voucher_id=voucher_id,
        device_label=device_label,
        started_at=started_at,
    )
    if voucher["status"] == "issued":
        store.transition("wifi_vouchers", voucher_id, "active")
    return session


def end_session(store: Store, session_id: int, ended_at: str) -> Record:
    """Close a session, debiting whole started minutes."""
    session = store.get_in("wifi_sessions", session_id, ("open",), "wifi session")
    voucher = store.get("wifi_vouchers", int(session["voucher_id"]))
    elapsed = session_minutes(
        parse_ts(str(session["started_at"]), "started_at"), parse_ts(ended_at, "ended_at")
    )
    balance = remaining_minutes(int(voucher["total_minutes"]), int(voucher["used_minutes"]))
    debited = min(elapsed, balance)
    closed = store.transition(
        "wifi_sessions",
        session_id,
        "closed",
        {"ended_at": ended_at, "minutes_used": debited},
    )
    used = int(voucher["used_minutes"]) + debited
    store.patch("wifi_vouchers", int(voucher["id"]), used_minutes=used)
    if used >= int(voucher["total_minutes"]) and voucher["status"] == "active":
        store.transition("wifi_vouchers", int(voucher["id"]), "exhausted")
    return closed


def report_abuse(
    store: Store, voucher_id: int, kind: str, reported_at: str, reporter_name: str, detail: str
) -> Record:
    """Report abuse; the third report revokes the voucher."""
    voucher = store.get("wifi_vouchers", voucher_id)
    report = store.add(
        "wifi_abuse_reports",
        voucher_id=voucher_id,
        kind=kind,
        reported_at=reported_at,
        reporter_name=reporter_name,
        detail=detail,
    )
    reports = store.count("wifi_abuse_reports", {"voucher_id": voucher_id, "status": "recorded"})
    if reports >= ABUSE_REVOKE_AT and voucher["status"] in ("issued", "active"):
        store.transition("wifi_vouchers", voucher_id, "revoked")
    return report


def extend_voucher(store: Store, voucher_id: int, expires_at: str) -> Record:
    """Extend a live voucher, still inside the thirty-day cap."""
    voucher = store.get_in("wifi_vouchers", voucher_id, ("issued", "active"), "wifi voucher")
    expires = parse_ts(expires_at, "expires_at")
    if expires <= parse_ts(str(voucher["expires_at"]), "expires_at"):
        raise ValidationError("the new expiry must be later than the current one")
    issued = parse_ts(str(voucher["issued_at"]), "issued_at")
    if expires - issued > timedelta(days=MAX_VALIDITY_DAYS):
        raise ValidationError(f"a voucher lasts at most {MAX_VALIDITY_DAYS} days")
    return store.patch("wifi_vouchers", voucher_id, expires_at=expires_at)


def revoke_voucher(store: Store, voucher_id: int) -> Record:
    """Revoke a live voucher immediately (manager)."""
    store.get_in("wifi_vouchers", voucher_id, ("issued", "active"), "wifi voucher")
    return store.transition("wifi_vouchers", voucher_id, "revoked")


def voucher_position(store: Store, voucher_id: int) -> Record:
    """One voucher's balance and connected devices."""
    voucher = store.get("wifi_vouchers", voucher_id)
    return {
        "voucher_id": voucher_id,
        "tier": voucher["tier"],
        "status": voucher["status"],
        "total_minutes": voucher["total_minutes"],
        "used_minutes": voucher["used_minutes"],
        "remaining_minutes": remaining_minutes(
            int(voucher["total_minutes"]), int(voucher["used_minutes"])
        ),
        "open_sessions": store.count("wifi_sessions", {"voucher_id": voucher_id, "status": "open"}),
        "max_devices": voucher["max_devices"],
        "expires_at": voucher["expires_at"],
    }


def wifi_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Vouchers, minutes, and abuse over a window."""
    w = store.window(start, end)
    return {
        "vouchers_by_tier": w.groups("wifi_vouchers", "tier", tuple(TIERS)),
        "vouchers_by_status": w.groups("wifi_vouchers", "status", VOUCHER_STATUSES),
        "sessions": w.count("wifi_sessions", "started_at"),
        "minutes_used": w.total("wifi_sessions", "minutes_used", "started_at"),
        "abuse_reports": w.count("wifi_abuse_reports", "reported_at"),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    tiers=TIERS, max_validity_days=MAX_VALIDITY_DAYS, abuse_revoke_at=ABUSE_REVOKE_AT
)
list_vouchers = commands.lister("wifi_vouchers", order="expires_at", filters=("tier", "status"))
issue = commands.delegate(issue_voucher, "code", "tier", "issued_at", "expires_at")
start = commands.delegate(start_session, "voucher_id:int", "device_label", "started_at")
end = commands.delegate(end_session, "session_id:int", "ended_at")
abuse = commands.delegate(
    report_abuse, "voucher_id:int", "kind", "reported_at", "@actor", "detail?"
)
revoke = commands.delegate(revoke_voucher, "voucher_id:int")
extend = commands.delegate(extend_voucher, "voucher_id:int", "expires_at")
position = commands.delegate(voucher_position, "voucher_id:int")
summary = commands.delegate(wifi_summary, "window")

COMMANDS = commands.registry(
    "wifi",
    ("catalogue", "Wifi tiers and limits.", catalogue),
    ("vouchers", "Wifi vouchers (manager).", list_vouchers),
    ("issue", "Issue a wifi voucher.", issue),
    ("start-session", "Start a device session.", start),
    ("end-session", "End a device session.", end),
    ("report-abuse", "Report voucher abuse.", abuse),
    ("revoke", "Revoke a voucher (manager).", revoke),
    ("extend", "Extend a voucher (manager).", extend),
    ("position", "One voucher's balance (manager).", position),
    ("summary", "Wifi summary (manager).", summary),
)
