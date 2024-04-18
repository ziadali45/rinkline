"""Coach certifications: validity windows and the clearance check.

Rules unique to this slice:
- Each kind carries a fixed validity in days from its issue date
  (concussion training a year, first aid and background checks two,
  coaching level and safeguarding three); expiry is computed,
  never typed in, so a certificate cannot be quietly lengthened.
- A coaching-level certificate carries a level 1-8; every other
  kind must carry level 0, so a first-aid card cannot masquerade
  as a coaching grade. Certificate numbers are sensitive and the
  whole register sits at manager, except the clearance answer.
- Recording is not verifying: a manager verifies against the
  physical certificate, stamping who verified and when, inside
  the validity window. Only verified, unexpired, unsuspended
  certificates clear a coach.
- A coach is cleared to teach when every required kind is verified
  and current at an explicit date, and the verified coaching
  level reaches the level on the coach record. The check names
  exactly what is missing or stale instead of a bare yes/no.
- Renewal is a new row. A second live certificate of the same kind
  overlapping the old validity is refused unless it was issued in
  the last 90 days of the old one, the normal renewal window.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.coach_education import (
    LIVE_STATUSES,
    REQUIRED_KINDS,
    VALIDITY_DAYS,
    coach_status,
    expire,
    expiring,
    is_current,
    verify,
)
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.lessons import MAX_LEVEL, MIN_LEVEL
from rinkline.store import Record, Spec, Store, count, stamp, status, text

__all__ = [
    "coach_status",
    "expire",
    "expiring",
    "is_current",
    "verify",
]

RENEWAL_WINDOW_DAYS = 90


def expiry_for(kind: str, issued_at: str) -> str:
    try:
        days = VALIDITY_DAYS[kind]
    except KeyError:
        raise ValidationError(f"unknown certification kind {kind!r}") from None
    return format_ts(parse_ts(issued_at, "issued_at") + timedelta(days=days))


def _validate_certificate(store: Store, values: Record) -> None:
    coach = store.get("coaches", int(values["coach_id"]))
    kind = str(values["kind"])
    level = int(values["level"])
    if kind == "coaching_level":
        if not MIN_LEVEL <= level <= MAX_LEVEL:
            raise ValidationError(f"coaching_level level must be {MIN_LEVEL}-{MAX_LEVEL}: {level}")
    elif level != 0:
        raise ValidationError(f"{kind} carries no level; level must be 0")
    if not values.get("expires_at"):
        values["expires_at"] = expiry_for(kind, str(values["issued_at"]))
    issued = parse_ts(str(values["issued_at"]), "issued_at")
    for other in store.list("coach_certifications", where={"coach_id": coach["id"]}):
        if other["kind"] != kind or other["status"] not in LIVE_STATUSES:
            continue
        if other["id"] == values.get("id"):
            continue
        other_expiry = parse_ts(str(other["expires_at"]))
        renewal_opens = other_expiry - timedelta(days=RENEWAL_WINDOW_DAYS)
        if issued < renewal_opens:
            raise ConflictError(
                f"coach already holds a live {kind} certificate "
                f"until {other['expires_at']}; renewal opens {format_ts(renewal_opens)}"
            )


CERTIFICATE_SPEC = Spec(
    table="coach_certifications",
    fields=(
        count("coach_id", minimum=1),
        text("kind", choices=REQUIRED_KINDS),
        count("level", maximum=MAX_LEVEL, default=0),
        text("certificate_number", 60),
        stamp("issued_at"),
        stamp("expires_at", required=False),
        status(
            "recorded",
            ("recorded", "verified", "suspended", "expired", "revoked"),
        ),
        text("verified_by", required=False),
        stamp("verified_at", required=False),
    ),
    transitions={
        "recorded": ("verified", "expired", "revoked"),
        "verified": ("suspended", "expired", "revoked"),
        "suspended": ("verified", "expired", "revoked"),
    },
    before_create=_validate_certificate,
)

SPECS = {CERTIFICATE_SPEC.table: CERTIFICATE_SPEC}

record_certificate = commands.creator(
    "coach_certifications",
    ("coach_id", "kind", "level", "certificate_number", "issued_at"),
)
list_certificates = commands.lister(
    "coach_certifications",
    order="expires_at",
    filters=("kind", "status"),
    int_filters=("coach_id",),
)
show_certificate = commands.shower("coach_certifications")
suspend_certificate = commands.transitioner("coach_certifications", "suspended")
reinstate_certificate = commands.transitioner("coach_certifications", "verified")
revoke_certificate = commands.transitioner("coach_certifications", "revoked")


def requirements(_ctx: commands.Context, _args: commands.Args) -> list[Record]:
    return [
        {"kind": kind, "validity_days": days, "required": True}
        for kind, days in sorted(VALIDITY_DAYS.items())
    ]


COMMANDS = (
    commands.cmd(
        "certifications record", "Record a certificate; expiry computed.", record_certificate
    ),
    commands.cmd(
        "certifications list", "List certificates (numbers sensitive).", list_certificates
    ),
    commands.cmd("certifications show", "Show one certificate (manager).", show_certificate),
    commands.cmd("certifications suspend", "Suspend a verified certificate.", suspend_certificate),
    commands.cmd(
        "certifications reinstate", "Reinstate a suspended certificate.", reinstate_certificate
    ),
    commands.cmd("certifications revoke", "Revoke a certificate for good.", revoke_certificate),
    commands.cmd("certifications requirements", "Required kinds and validity.", requirements),
)
