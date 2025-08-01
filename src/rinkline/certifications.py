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

from rinkline import commands
from rinkline.certifications_services import (
    CERTIFICATE_SPEC,
    CHECK_METHODS,
    CHECK_OUTCOMES,
    CHECK_SPEC,
    DOCUMENT_KINDS,
    DOCUMENT_SPEC,
    RENEWAL_WINDOW_DAYS,
    SPECS,
    SUSPENDING_OUTCOMES,
    audit,
    check_record,
    document_add,
    evidence_audit,
    expiry_for,
    file_document,
    list_certificates,
    list_checks,
    list_documents,
    record_certificate,
    record_check,
    reinstate_certificate,
    reject_document,
    requirements,
    revoke_certificate,
    show_certificate,
    suspend_certificate,
)

__all__ = (
    "CERTIFICATE_SPEC",
    "CHECK_METHODS",
    "CHECK_OUTCOMES",
    "CHECK_SPEC",
    "COMMANDS",
    "DOCUMENT_KINDS",
    "DOCUMENT_SPEC",
    "RENEWAL_WINDOW_DAYS",
    "SPECS",
    "SUSPENDING_OUTCOMES",
    "audit",
    "check_record",
    "document_add",
    "evidence_audit",
    "expiry_for",
    "file_document",
    "list_certificates",
    "list_checks",
    "list_documents",
    "record_certificate",
    "record_check",
    "reinstate_certificate",
    "reject_document",
    "requirements",
    "revoke_certificate",
    "show_certificate",
    "suspend_certificate",
)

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
