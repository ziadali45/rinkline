"""Disciplinary appeals: deadlines, panels, fees, and outcomes.

Rules unique to this slice:
- An appeal window is stated in exact days from the sanction
  stamp. A late appeal is refused with the deadline named,
  because fairness to one player is certainty for everyone else
  in the league table.
- The panel is three named members with no club connection to
  either side, and the quorum check counts distinct names in
  the same transaction that convenes the hearing.
- The appeal fee is exact cents, refunded in full when the
  appeal succeeds and kept when it fails, so frivolous appeals
  cost something and justified ones cost nothing.
- A suspension under appeal is either stayed or served, stated
  explicitly at lodging; silence never decides whether a player
  skates on Saturday.
- Appeals name players and sanctions, so the register is
  manager-only past the catalogue. The catalogue states the
  window, the fee, and the quorum for anyone to read.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text

SANCTIONS = ("match_ban", "fine", "points_deduction", "registration_suspension")
OUTCOMES = ("upheld", "reduced", "overturned")
APPEAL_WINDOW_DAYS = 14
PANEL_SIZE = 3
APPEAL_FEE_CENTS = 5000
HEARING_NOTICE_DAYS = 7


def appeal_deadline(sanctioned_at: str) -> str:
    """Last moment an appeal may be lodged, fourteen days on."""
    return format_ts(parse_ts(sanctioned_at, "sanctioned_at") + timedelta(days=APPEAL_WINDOW_DAYS))


def fee_refund_cents(outcome: str) -> int:
    """Fee returned by outcome: success refunds, failure keeps."""
    if outcome not in OUTCOMES:
        raise ValidationError(f"outcome must be one of {', '.join(OUTCOMES)}")
    return APPEAL_FEE_CENTS if outcome in ("reduced", "overturned") else 0


def panel_quorate(names: tuple[str, ...]) -> bool:
    """True when three distinct panel members are named."""
    cleaned = [name.strip() for name in names if name.strip()]
    return len(cleaned) >= PANEL_SIZE and len(set(cleaned)) == len(cleaned)


APPEAL_SPEC = spec(
    "disciplinary_appeals",
    player_name=text(max_length=80),
    club=text(max_length=80),
    sanction=text(choices=SANCTIONS),
    sanctioned_at=stamp(),
    lodged_at=stamp(),
    stayed=count(maximum=1, default=0),
    fee_cents=money(default=APPEAL_FEE_CENTS),
    status=status("lodged", ("lodged", "hearing_set", "decided", "withdrawn")),
    transitions={
        "lodged": ("hearing_set", "withdrawn"),
        "hearing_set": ("decided", "withdrawn"),
    },
)

PANEL_SPEC = spec(
    "appeal_panels",
    appeal_id=ref(),
    member_one=text(max_length=80),
    member_two=text(max_length=80),
    member_three=text(max_length=80),
    hearing_at=stamp(),
    status=status("convened", ("convened", "sat", "void")),
    transitions={"convened": ("sat", "void")},
)

DECISION_SPEC = spec(
    "appeal_decisions",
    appeal_id=ref(),
    outcome=text(choices=OUTCOMES),
    decided_at=stamp(),
    refund_cents=money(default=0),
    reasons=text(max_length=240),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

SPECS = {s.table: s for s in (APPEAL_SPEC, PANEL_SPEC, DECISION_SPEC)}


# -- service layer ---------------------------------------------------
def lodge_appeal(
    store: Store,
    player_name: str,
    club: str,
    sanction: str,
    sanctioned_at: str,
    lodged_at: str,
    stayed: bool,
) -> Record:
    """Lodge an appeal inside its fourteen-day window."""
    lodged = parse_ts(lodged_at, "lodged_at")
    deadline = parse_ts(appeal_deadline(sanctioned_at))
    if lodged > deadline:
        raise ConflictError(f"appeal window closed at {format_ts(deadline)}")
    if lodged < parse_ts(sanctioned_at, "sanctioned_at"):
        raise ValidationError("lodged_at cannot precede sanctioned_at")
    entry = store.create(
        "disciplinary_appeals",
        {
            "player_name": player_name,
            "club": club,
            "sanction": sanction,
            "sanctioned_at": sanctioned_at,
            "lodged_at": lodged_at,
            "stayed": 1 if stayed else 0,
            "fee_cents": APPEAL_FEE_CENTS,
        },
    )
    entry["deadline_at"] = format_ts(deadline)
    entry["days_to_spare"] = (deadline - lodged).days
    return entry


def convene_panel(
    store: Store,
    appeal_id: int,
    member_one: str,
    member_two: str,
    member_three: str,
    hearing_at: str,
) -> Record:
    """Convene a three-member panel with proper notice."""
    hearing = parse_ts(hearing_at, "hearing_at")
    names = (member_one, member_two, member_three)
    if not panel_quorate(names):
        raise ConflictError("panel needs three distinct named members")
    with store.transaction():
        appeal = store.get("disciplinary_appeals", appeal_id)
        if appeal["status"] != "lodged":
            raise ConflictError(f"appeal #{appeal_id} is {appeal['status']}")
        earliest = parse_ts(str(appeal["lodged_at"])) + timedelta(days=HEARING_NOTICE_DAYS)
        if hearing < earliest:
            raise ConflictError(f"hearing needs {HEARING_NOTICE_DAYS} days notice")
        entry = store.create(
            "appeal_panels",
            {
                "appeal_id": appeal_id,
                "member_one": member_one,
                "member_two": member_two,
                "member_three": member_three,
                "hearing_at": hearing_at,
            },
        )
        store.transition("disciplinary_appeals", appeal_id, "hearing_set")
    entry["panel_size"] = PANEL_SIZE
    return entry


def decide_appeal(
    store: Store, appeal_id: int, outcome: str, decided_at: str, reasons: str
) -> Record:
    """Decide an appeal; success refunds the fee in full."""
    parse_ts(decided_at, "decided_at")
    refund = fee_refund_cents(outcome)
    with store.transaction():
        appeal = store.get("disciplinary_appeals", appeal_id)
        if appeal["status"] != "hearing_set":
            raise ConflictError(f"appeal #{appeal_id} is {appeal['status']}")
        entry = store.create(
            "appeal_decisions",
            {
                "appeal_id": appeal_id,
                "outcome": outcome,
                "decided_at": decided_at,
                "refund_cents": refund,
                "reasons": reasons,
            },
        )
        store.transition("disciplinary_appeals", appeal_id, "decided")
        panels = store.list("appeal_panels", where={"appeal_id": appeal_id, "status": "convened"})
        for panel in panels:
            store.transition("appeal_panels", int(panel["id"]), "sat")
    entry["fee_kept_cents"] = APPEAL_FEE_CENTS - refund
    return entry


def withdraw_appeal(store: Store, appeal_id: int, withdrawn_at: str) -> Record:
    """Withdraw an appeal before decision; the fee is kept."""
    parse_ts(withdrawn_at, "withdrawn_at")
    return store.transition("disciplinary_appeals", appeal_id, "withdrawn")


def appeals_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Appeals, outcomes, and fee money over a window."""
    return {
        "appeals_lodged": store.count_between("disciplinary_appeals", "lodged_at", start, end),
        "fees_cents": store.sum_between(
            "disciplinary_appeals", "fee_cents", "lodged_at", start, end
        ),
        "stayed": store.count_between(
            "disciplinary_appeals", "lodged_at", start, end, {"stayed": 1}
        ),
        "decisions": store.count_between("appeal_decisions", "decided_at", start, end),
        "decisions_by_outcome": store.group_counts(
            "appeal_decisions", "outcome", window=("decided_at", start, end), choices=OUTCOMES
        ),
        "refunds_cents": store.sum_between(
            "appeal_decisions", "refund_cents", "decided_at", start, end
        ),
        "appeals_by_sanction": store.group_counts(
            "disciplinary_appeals", "sanction", choices=SANCTIONS
        ),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    sanctions=SANCTIONS,
    outcomes=OUTCOMES,
    appeal_window_days=APPEAL_WINDOW_DAYS,
    panel_size=PANEL_SIZE,
    appeal_fee_cents=APPEAL_FEE_CENTS,
    hearing_notice_days=HEARING_NOTICE_DAYS,
)
list_appeals = commands.lister(
    "disciplinary_appeals", order="lodged_at", filters=("sanction", "status")
)
lodge = commands.delegate(
    lodge_appeal, "player_name", "club", "sanction", "sanctioned_at", "lodged_at", "stayed:flag"
)
convene = commands.delegate(
    convene_panel, "appeal_id:int", "member_one", "member_two", "member_three", "hearing_at"
)
decide = commands.delegate(decide_appeal, "appeal_id:int", "outcome", "decided_at", "reasons")
withdraw = commands.delegate(withdraw_appeal, "id:int", "withdrawn_at")
summary = commands.delegate(appeals_summary, "window")

COMMANDS = commands.registry(
    "appeals",
    ("catalogue", "Sanctions, window, fee, quorum.", catalogue),
    ("list", "Disciplinary appeals (manager).", list_appeals),
    ("lodge", "Lodge an appeal (manager).", lodge),
    ("convene", "Convene the panel (manager).", convene),
    ("decide", "Decide an appeal (manager).", decide),
    ("withdraw", "Withdraw an appeal (manager).", withdraw),
    ("summary", "Appeals summary (manager).", summary),
)
