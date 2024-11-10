"""Coach certifications: validity, documents, and verification.

Rules unique to this slice:
- Each kind carries a fixed validity in days from its issue date
  (concussion training a year, first aid and background checks
  two, coaching level and safeguarding three); expiry is computed,
  never typed in, so a certificate cannot be quietly lengthened.
- A coaching-level certificate carries a level 1-8; every other
  kind must carry level 0, so a first-aid card cannot masquerade
  as a coaching grade. Certificate numbers are sensitive and the
  whole register sits at manager, except the clearance answer.
- Recording is not verifying: a manager verifies against the
  physical certificate, stamping who verified and when, inside
  the validity window. Only verified, unexpired, unsuspended
  certificates clear a coach, and renewal is a new row inside the
  last 90 days of the old validity.
- The evidence trail is explicit: a document row (scan, original
  seen, or issuer letter, with its reference) is filed against the
  certificate, and a verification check records how the issuer
  was asked — portal, phone, email, or in person — and what came
  back. A mismatch or not-found outcome against a verified
  certificate suspends it in the same transaction, because a
  certificate the issuer cannot find must not keep clearing a
  coach while paperwork catches up.
- The audit names verified certificates with no filed document
  and no confirmed check, so "verified" without evidence is a
  visible list, not a quiet assumption.
- The service functions take a store and typed values; the CLI
  handlers only parse and delegate. Everything here except the
  requirements catalogue and clearance answer is manager-only.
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
from rinkline.store import Record, Store, count, ref, spec, stamp, status, text
from rinkline.store_spec import creating

__all__ = [
    "coach_status",
    "expire",
    "expiring",
    "is_current",
    "verify",
]

RENEWAL_WINDOW_DAYS = 90
DOCUMENT_KINDS = ("scan", "original_seen", "issuer_letter")
CHECK_METHODS = ("issuer_portal", "phone", "email", "in_person")
CHECK_OUTCOMES = ("confirmed", "not_found", "mismatch", "pending")
SUSPENDING_OUTCOMES = ("not_found", "mismatch")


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


def _validate_document(store: Store, values: Record) -> None:
    certificate = store.get("coach_certifications", int(values["certificate_id"]))
    if creating(values):
        if certificate["status"] in ("expired", "revoked"):
            raise ConflictError(
                f"certificate #{certificate['id']} is {certificate['status']}; "
                "evidence belongs on a live certificate"
            )
        if parse_ts(str(values["received_at"])) < parse_ts(str(certificate["issued_at"])):
            raise ValidationError("document received before the certificate was issued")
        for other in store.list(
            "certificate_documents", where={"certificate_id": certificate["id"]}
        ):
            if other["reference"] == values["reference"] and other["status"] == "filed":
                raise ConflictError(f"document {values['reference']!r} is already filed")


def _validate_check(store: Store, values: Record) -> None:
    certificate = store.get("coach_certifications", int(values["certificate_id"]))
    if creating(values) and parse_ts(str(values["checked_at"])) < parse_ts(
        str(certificate["issued_at"])
    ):
        raise ValidationError("check predates the certificate it checks")


CERTIFICATE_SPEC = spec(
    "coach_certifications",
    coach_id=count(minimum=1),
    kind=text(choices=REQUIRED_KINDS),
    level=count(maximum=MAX_LEVEL, default=0),
    certificate_number=text(max_length=60),
    issued_at=stamp(),
    expires_at=stamp(required=False),
    status=status("recorded", ("recorded", "verified", "suspended", "expired", "revoked")),
    verified_by=text(required=False),
    verified_at=stamp(required=False),
    transitions={
        "recorded": ("verified", "expired", "revoked"),
        "verified": ("suspended", "expired", "revoked"),
        "suspended": ("verified", "expired", "revoked"),
    },
    before_create=_validate_certificate,
)

DOCUMENT_SPEC = spec(
    "certificate_documents",
    certificate_id=ref(),
    document_kind=text(choices=DOCUMENT_KINDS),
    reference=text(max_length=80),
    received_at=stamp(),
    received_by=text(),
    status=status("filed", ("filed", "rejected")),
    notes=text(max_length=300, required=False, default=""),
    transitions={"filed": ("rejected",)},
    validate=_validate_document,
)

CHECK_SPEC = spec(
    "certificate_verification_checks",
    certificate_id=ref(),
    checked_at=stamp(),
    checker_name=text(),
    method=text(choices=CHECK_METHODS),
    outcome=text(choices=CHECK_OUTCOMES),
    notes=text(max_length=300, required=False, default=""),
    status=status("recorded", ("recorded",)),
    validate=_validate_check,
)

SPECS = {s.table: s for s in (CERTIFICATE_SPEC, DOCUMENT_SPEC, CHECK_SPEC)}


# -- service layer ---------------------------------------------------
def file_document(
    store: Store,
    certificate_id: int,
    document_kind: str,
    reference: str,
    received_at: str,
    received_by: str,
    notes: str = "",
) -> Record:
    """File evidence against a certificate, receiver stamped."""
    parse_ts(received_at, "received_at")
    return store.create(
        "certificate_documents",
        {
            "certificate_id": certificate_id,
            "document_kind": document_kind,
            "reference": reference,
            "received_at": received_at,
            "received_by": received_by,
            "notes": notes,
        },
    )


def record_check(
    store: Store,
    certificate_id: int,
    checked_at: str,
    checker_name: str,
    method: str,
    outcome: str,
    notes: str = "",
) -> Record:
    """Record an issuer check; a bad outcome suspends at once."""
    parse_ts(checked_at, "checked_at")
    certificate = store.get("coach_certifications", certificate_id)
    with store.transaction():
        entry = store.create(
            "certificate_verification_checks",
            {
                "certificate_id": certificate_id,
                "checked_at": checked_at,
                "checker_name": checker_name,
                "method": method,
                "outcome": outcome,
                "notes": notes,
            },
        )
        entry["certificate_suspended"] = False
        if outcome in SUSPENDING_OUTCOMES and certificate["status"] == "verified":
            store.transition("coach_certifications", certificate_id, "suspended")
            entry["certificate_suspended"] = True
    return entry


def evidence_audit(store: Store) -> Record:
    """Verified certificates missing documents or confirmed checks."""
    certificates = store.list("coach_certifications")
    documents = store.list("certificate_documents", where={"status": "filed"})
    checks = store.list("certificate_verification_checks")
    documented = {int(row["certificate_id"]) for row in documents}
    confirmed = {int(row["certificate_id"]) for row in checks if row["outcome"] == "confirmed"}
    verified = [row for row in certificates if row["status"] == "verified"]
    return {
        "certificates": len(certificates),
        "by_status": commands.counts_by(
            certificates,
            "status",
            ("recorded", "verified", "suspended", "expired", "revoked"),
        ),
        "documents_filed": len(documents),
        "checks_by_outcome": commands.counts_by(checks, "outcome", CHECK_OUTCOMES),
        "verified_without_document": [
            int(row["id"]) for row in verified if int(row["id"]) not in documented
        ],
        "verified_without_confirmed_check": [
            int(row["id"]) for row in verified if int(row["id"]) not in confirmed
        ],
    }


# -- CLI layer -------------------------------------------------------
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
list_documents = commands.lister(
    "certificate_documents",
    order="received_at",
    filters=("status",),
    int_filters=("certificate_id",),
)
list_checks = commands.lister(
    "certificate_verification_checks",
    order="checked_at",
    filters=("outcome",),
    int_filters=("certificate_id",),
)
reject_document = commands.transitioner("certificate_documents", "rejected")


def requirements(_ctx: commands.Context, _args: commands.Args) -> list[Record]:
    return [
        {"kind": kind, "validity_days": days, "required": True}
        for kind, days in sorted(VALIDITY_DAYS.items())
    ]


@commands.options("certificate_id", "document_kind", "reference", "received_at", "notes")
def document_add(ctx: commands.Context, args: commands.Args) -> Record:
    """File certificate evidence (manager)."""
    return file_document(
        ctx.store,
        commands.require_int(args, "certificate_id"),
        commands.require(args, "document_kind"),
        commands.require(args, "reference"),
        commands.require(args, "received_at"),
        ctx.actor.name,
        args.get("notes", ""),
    )


@commands.options("certificate_id", "checked_at", "method", "outcome", "notes")
def check_record(ctx: commands.Context, args: commands.Args) -> Record:
    """Record an issuer verification check (manager)."""
    return record_check(
        ctx.store,
        commands.require_int(args, "certificate_id"),
        commands.require(args, "checked_at"),
        ctx.actor.name,
        commands.require(args, "method"),
        commands.require(args, "outcome"),
        args.get("notes", ""),
    )


@commands.options()
def audit(ctx: commands.Context, _args: commands.Args) -> Record:
    """Evidence audit for verified certificates (manager)."""
    return evidence_audit(ctx.store)


COMMANDS = commands.registry(
    "certifications",
    ("record", "Record a certificate; expiry computed.", record_certificate),
    ("list", "List certificates (numbers sensitive).", list_certificates),
    ("show", "Show one certificate (manager).", show_certificate),
    ("suspend", "Suspend a verified certificate.", suspend_certificate),
    ("reinstate", "Reinstate a suspended certificate.", reinstate_certificate),
    ("revoke", "Revoke a certificate for good.", revoke_certificate),
    ("requirements", "Required kinds and validity.", requirements),
    ("document-add", "File certificate evidence (manager).", document_add),
    ("documents", "Certificate documents (manager).", list_documents),
    ("document-reject", "Reject a filed document (manager).", reject_document),
    ("check-record", "Record an issuer check (manager).", check_record),
    ("checks", "Verification checks (manager).", list_checks),
    ("audit", "Evidence audit (manager).", audit),
)
