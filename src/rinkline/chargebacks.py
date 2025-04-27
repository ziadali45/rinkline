"""Card chargebacks: disputes, evidence deadlines, and fees.

Rules unique to this slice:
- A dispute states the original transaction reference, the
  disputed cents, and the acquirer's evidence deadline as an
  explicit date. Evidence filed after that deadline is refused
  in its transaction — the acquirer will not read it, so the
  register must not pretend it was sent in time.
- Fees are exact: the acquirer charges a flat dispute fee plus
  a basis-point share when the dispute is lost, and a won
  dispute returns the disputed cents less nothing. The net
  position is derived from those recorded figures, never typed.
- A transaction reference can be disputed once. A second row
  for the same reference is a duplicate keying, refused by the
  unique column inside the creating transaction.
- Everything here is money and card references: manager-only
  past the viewer catalogue, and no full card number is ever a
  field — references only.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import recorded_spec, specs_of

DISPUTE_REASONS = ("fraud", "not_received", "duplicate", "cancelled", "not_as_described")
FLAT_FEE_CENTS = 1_500
LOST_FEE_BPS = 100


def lost_fee_cents(disputed_cents: int) -> int:
    """Flat fee plus the basis-point share on a lost dispute."""
    if disputed_cents < 0:
        raise ValidationError("disputed_cents cannot be negative")
    return FLAT_FEE_CENTS + disputed_cents * LOST_FEE_BPS // 10_000


def net_position_cents(outcome: str, disputed_cents: int) -> int:
    """Net cents to the rink once a dispute is decided."""
    if outcome == "won":
        return disputed_cents
    if outcome == "lost":
        return -lost_fee_cents(disputed_cents)
    if outcome == "accepted":
        return -disputed_cents - FLAT_FEE_CENTS
    raise ValidationError(f"outcome must be won, lost, or accepted: {outcome!r}")


DISPUTE_SPEC = spec(
    "card_disputes",
    transaction_ref=text(max_length=40),
    reason=text(choices=DISPUTE_REASONS),
    disputed_cents=money(),
    opened_at=stamp(),
    evidence_due_at=stamp(),
    decided_at=stamp(required=False),
    net_cents=count(minimum=-10_000_000, maximum=10_000_000, default=0),
    status=status("open", ("open", "evidence_sent", "won", "lost", "accepted")),
    unique=("transaction_ref",),
    transitions={
        "open": ("evidence_sent", "accepted"),
        "evidence_sent": ("won", "lost", "accepted"),
    },
)

EVIDENCE_SPEC = recorded_spec(
    "dispute_evidence",
    dispute_id=ref(),
    sent_at=stamp(),
    kind=text(choices=("receipt", "booking", "cctv_still", "terms", "correspondence")),
    reference=text(max_length=80),
)

FEE_SPEC = recorded_spec(
    "dispute_fees",
    dispute_id=ref(),
    charged_at=stamp(),
    fee_cents=money(),
    kind=text(choices=("flat", "lost_share", "refund")),
)

SPECS = specs_of(DISPUTE_SPEC, EVIDENCE_SPEC, FEE_SPEC)


# -- service layer ---------------------------------------------------
def open_dispute(
    store: Store,
    transaction_ref: str,
    reason: str,
    disputed_cents: int,
    opened_at: str,
    evidence_due_at: str,
) -> Record:
    """Open a dispute with its explicit evidence deadline."""
    opened = parse_ts(opened_at, "opened_at")
    due = parse_ts(evidence_due_at, "evidence_due_at")
    if due <= opened:
        raise ValidationError("evidence_due_at must sit after opened_at")
    if disputed_cents <= 0:
        raise ValidationError("disputed_cents must be positive")
    return store.add(
        "card_disputes",
        transaction_ref=transaction_ref,
        reason=reason,
        disputed_cents=disputed_cents,
        opened_at=opened_at,
        evidence_due_at=evidence_due_at,
    )


def send_evidence(store: Store, dispute_id: int, sent_at: str, kind: str, reference: str) -> Record:
    """Send one evidence item before the acquirer's deadline."""
    sent = parse_ts(sent_at, "sent_at")
    with store.transaction():
        dispute = store.get_in(
            "card_disputes", dispute_id, ("open", "evidence_sent"), "card dispute"
        )
        if sent > parse_ts(str(dispute["evidence_due_at"])):
            raise ConflictError(
                f"evidence deadline {dispute['evidence_due_at']} has passed; "
                "the acquirer will not read late evidence"
            )
        entry = store.add(
            "dispute_evidence",
            dispute_id=dispute_id,
            sent_at=sent_at,
            kind=kind,
            reference=reference,
        )
        if dispute["status"] == "open":
            store.transition("card_disputes", dispute_id, "evidence_sent")
    return entry


def decide_dispute(store: Store, dispute_id: int, outcome: str, decided_at: str) -> Record:
    """Decide a dispute and record its exact fee rows."""
    parse_ts(decided_at, "decided_at")
    with store.transaction():
        dispute = store.get_in(
            "card_disputes", dispute_id, ("open", "evidence_sent"), "card dispute"
        )
        if outcome in ("won", "lost") and dispute["status"] != "evidence_sent":
            raise ConflictError("a dispute is won or lost on evidence, not on silence")
        net = net_position_cents(outcome, int(dispute["disputed_cents"]))
        entry = store.transition(
            "card_disputes",
            dispute_id,
            outcome,
            {"decided_at": decided_at, "net_cents": net},
        )
        if outcome == "lost":
            store.add(
                "dispute_fees",
                dispute_id=dispute_id,
                charged_at=decided_at,
                fee_cents=FLAT_FEE_CENTS,
                kind="flat",
            )
            store.add(
                "dispute_fees",
                dispute_id=dispute_id,
                charged_at=decided_at,
                fee_cents=int(dispute["disputed_cents"]) * LOST_FEE_BPS // 10_000,
                kind="lost_share",
            )
        if outcome == "accepted":
            store.add(
                "dispute_fees",
                dispute_id=dispute_id,
                charged_at=decided_at,
                fee_cents=FLAT_FEE_CENTS,
                kind="flat",
            )
    entry["net_cents"] = net
    return entry


def dispute_position(store: Store, dispute_id: int) -> Record:
    """One dispute's evidence count, fees, and net position."""
    dispute = store.get("card_disputes", dispute_id)
    return {
        "dispute_id": dispute_id,
        "transaction_ref": dispute["transaction_ref"],
        "status": dispute["status"],
        "disputed_cents": dispute["disputed_cents"],
        "evidence_items": store.count("dispute_evidence", {"dispute_id": dispute_id}),
        "fees_cents": store.sum_field("dispute_fees", "fee_cents", {"dispute_id": dispute_id}),
        "net_cents": dispute["net_cents"],
        "evidence_due_at": dispute["evidence_due_at"],
    }


def dispute_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Disputes by outcome, disputed and net cents, fee money."""
    w = store.window(start, end)
    return {
        "opened": w.count("card_disputes", "opened_at"),
        "won": w.count("card_disputes", "opened_at", status="won"),
        "lost": w.count("card_disputes", "opened_at", status="lost"),
        "accepted": w.count("card_disputes", "opened_at", status="accepted"),
        "disputed_cents": w.total("card_disputes", "disputed_cents", "opened_at"),
        "net_cents": w.total("card_disputes", "net_cents", "opened_at"),
        "evidence_items": w.count("dispute_evidence", "sent_at"),
        "fees_cents": w.total("dispute_fees", "fee_cents", "charged_at"),
        "by_reason": w.groups("card_disputes", "reason", DISPUTE_REASONS),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    dispute_reasons=DISPUTE_REASONS,
    flat_fee_cents=FLAT_FEE_CENTS,
    lost_fee_bps=LOST_FEE_BPS,
)
list_disputes = commands.lister("card_disputes", order="opened_at", filters=("reason", "status"))
open_cmd = commands.delegate(
    open_dispute,
    "transaction_ref",
    "reason",
    "disputed_cents:int",
    "opened_at",
    "evidence_due_at",
)
evidence = commands.delegate(send_evidence, "dispute_id:int", "sent_at", "kind", "reference")
decide = commands.delegate(decide_dispute, "id:int", "outcome", "decided_at")
position = commands.delegate(dispute_position, "dispute_id:int")
summary = commands.delegate(dispute_summary, "window")

COMMANDS = commands.registry(
    "chargebacks",
    ("catalogue", "Dispute reasons and fee rates.", catalogue),
    ("disputes", "Card dispute register (manager).", list_disputes),
    ("open", "Open a card dispute (manager).", open_cmd),
    ("evidence", "Send dispute evidence (manager).", evidence),
    ("decide", "Decide a dispute (manager).", decide),
    ("position", "One dispute's net position (manager).", position),
    ("summary", "Chargeback summary (manager).", summary),
)
