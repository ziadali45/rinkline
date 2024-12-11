"""Tryouts: squad selection with scored, auditable evaluations.

Rules unique to this slice:
- Every skater is scored by at least two evaluators on skating,
  skills, and game sense, each 0-10. The composite is weighted
  40/35/25 and kept in basis points, so 8/7/9 is exactly
  7,900 bps and ties are real ties, not rounding artefacts.
- An evaluator cannot score their own child: the relationship is
  declared on the evaluation and a parent scoring their skater is
  refused in the transaction.
- Offers go to the top of the composite ranking up to the squad
  size for the age group; offering below the cut while a higher
  ranked skater has no offer is refused, because selection must
  follow the scores it claims to follow.
- An offer expires after seven days; an expired or declined offer
  frees the place for the next ranked skater.
- Scores and offers are sensitive for minors: manager-only, with
  only the tryout catalogue public.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, flag, ref, spec, stamp, status, text
from rinkline.store_spec import creating

AGE_GROUPS = ("u11", "u13", "u15", "u18", "senior")
SQUAD_SIZES = {"u11": 20, "u13": 20, "u15": 22, "u18": 23, "senior": 25}
WEIGHTS_BPS = {"skating": 4_000, "skills": 3_500, "game_sense": 2_500}
MIN_EVALUATORS = 2
OFFER_EXPIRY_DAYS = 7
RELATIONSHIPS = ("none", "parent", "relative", "coach")


def composite_bps(skating: int, skills: int, game_sense: int) -> int:
    """Weighted score in basis points; each mark is 0-10."""
    marks = {"skating": skating, "skills": skills, "game_sense": game_sense}
    for name, mark in marks.items():
        if not 0 <= mark <= 10:
            raise ValidationError(f"{name} mark must be 0-10: {mark}")
    weighted = sum(marks[name] * WEIGHTS_BPS[name] for name in marks)
    return weighted // 10


def offer_expiry(offered_at: str) -> str:
    return format_ts(parse_ts(offered_at, "offered_at") + timedelta(days=OFFER_EXPIRY_DAYS))


def _validate_session(_store: Store, values: Record) -> None:
    if parse_ts(str(values["ends_at"])) <= parse_ts(str(values["starts_at"])):
        raise ValidationError("tryout session ends_at must be after starts_at")


def _validate_evaluation(store: Store, values: Record) -> None:
    if values["relationship"] == "parent":
        raise ConflictError("a parent cannot evaluate their own skater")
    values["composite_bps"] = composite_bps(
        int(values["skating"]), int(values["skills"]), int(values["game_sense"])
    )
    if creating(values):
        session = store.get("tryout_sessions", int(values["session_id"]))
        if session["status"] != "open":
            raise ConflictError(f"tryout session #{session['id']} is {session['status']}")
        for row in store.list("tryout_evaluations", where={"session_id": session["id"]}):
            same_skater = str(row["skater_name"]).lower() == str(values["skater_name"]).lower()
            same_evaluator = (
                str(row["evaluator_name"]).lower() == str(values["evaluator_name"]).lower()
            )
            if same_skater and same_evaluator and row["status"] == "recorded":
                raise ConflictError("this evaluator has already scored this skater")


def rankings(store: Store, session_id: int) -> list[Record]:
    """Skaters ranked by mean composite, evaluators counted."""
    rows = [
        row
        for row in store.list("tryout_evaluations", where={"session_id": session_id})
        if row["status"] == "recorded"
    ]
    by_skater: dict[str, list[Record]] = {}
    for row in rows:
        by_skater.setdefault(str(row["skater_name"]), []).append(row)
    ranked: list[Record] = [
        {
            "skater_name": name,
            "evaluators": len(evals),
            "composite_bps": sum(int(e["composite_bps"]) for e in evals) // len(evals),
            "eligible": len(evals) >= MIN_EVALUATORS,
        }
        for name, evals in by_skater.items()
    ]
    ranked.sort(key=lambda row: (-int(row["composite_bps"]), str(row["skater_name"])))
    for index, row in enumerate(ranked, start=1):
        row["rank"] = index
    return ranked


def _validate_offer(store: Store, values: Record) -> None:
    if not creating(values):
        return
    session = store.get("tryout_sessions", int(values["session_id"]))
    ranked = rankings(store, int(session["id"]))
    mine = [row for row in ranked if row["skater_name"] == values["skater_name"]]
    if not mine:
        raise ConflictError(f"{values['skater_name']!r} has no evaluations in this session")
    if not mine[0]["eligible"]:
        raise ConflictError(f"{values['skater_name']!r} has fewer than {MIN_EVALUATORS} evaluators")
    values["rank_at_offer"] = mine[0]["rank"]
    values["composite_bps"] = mine[0]["composite_bps"]
    values["expires_at"] = offer_expiry(str(values["offered_at"]))
    offers = [
        row
        for row in store.list("tryout_offers", where={"session_id": session["id"]})
        if row["status"] in ("offered", "accepted")
    ]
    if any(row["skater_name"] == values["skater_name"] for row in offers):
        raise ConflictError(f"{values['skater_name']!r} already holds an offer")
    squad = SQUAD_SIZES[str(session["age_group"])]
    if len(offers) >= squad:
        raise ConflictError(f"the {session['age_group']} squad of {squad} is full")
    offered_names = {str(row["skater_name"]) for row in offers}
    for row in ranked:
        if row["eligible"] and row["skater_name"] not in offered_names:
            if row["skater_name"] != values["skater_name"]:
                raise ConflictError(f"{row['skater_name']!r} ranks above and has no offer yet")
            break


SESSION_SPEC = spec(
    "tryout_sessions",
    age_group=text(choices=AGE_GROUPS),
    season=text(max_length=20),
    starts_at=stamp(),
    ends_at=stamp(),
    sheet_id=ref(),
    status=status("open", ("open", "closed")),
    transitions={"open": ("closed",)},
    validate=_validate_session,
)

EVALUATION_SPEC = spec(
    "tryout_evaluations",
    session_id=ref(),
    skater_name=text(),
    evaluator_name=text(),
    relationship=text(choices=RELATIONSHIPS),
    skating=count(minimum=0, maximum=10),
    skills=count(minimum=0, maximum=10),
    game_sense=count(minimum=0, maximum=10),
    composite_bps=count(minimum=0, maximum=10_000, default=0),
    evaluated_at=stamp(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_evaluation,
)

OFFER_SPEC = spec(
    "tryout_offers",
    session_id=ref(),
    skater_name=text(),
    offered_at=stamp(),
    expires_at=stamp(required=False),
    rank_at_offer=count(minimum=0, maximum=500, default=0),
    composite_bps=count(minimum=0, maximum=10_000, default=0),
    guardian_contacted=flag(),
    status=status("offered", ("offered", "accepted", "declined", "expired")),
    transitions={"offered": ("accepted", "declined", "expired")},
    validate=_validate_offer,
)

SPECS = {s.table: s for s in (SESSION_SPEC, EVALUATION_SPEC, OFFER_SPEC)}


# -- service layer ---------------------------------------------------
def respond_offer(store: Store, offer_id: int, response: str, at: str) -> Record:
    """Accept or decline before expiry; late answers expire it."""
    moment = parse_ts(at, "at")
    offer = store.get("tryout_offers", offer_id)
    if offer["status"] != "offered":
        raise ConflictError(f"offer #{offer_id} is {offer['status']}")
    if response not in ("accepted", "declined"):
        raise ValidationError(f"response must be accepted or declined: {response!r}")
    if moment > parse_ts(str(offer["expires_at"])):
        store.transition("tryout_offers", offer_id, "expired")
        raise ConflictError(f"offer #{offer_id} expired at {offer['expires_at']}")
    return store.transition("tryout_offers", offer_id, response)


def expire_offers(store: Store, session_id: int, at: datetime) -> Record:
    """Expire every stale offer in a session at an explicit date."""
    expired = []
    with store.transaction():
        for row in store.list(
            "tryout_offers", where={"session_id": session_id, "status": "offered"}
        ):
            if at > parse_ts(str(row["expires_at"])):
                store.transition("tryout_offers", int(row["id"]), "expired")
                expired.append(row["skater_name"])
    return {"session_id": session_id, "expired": expired, "expired_count": len(expired)}


def tryouts_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Sessions, evaluations, and offers over a window (manager)."""
    sessions = store.list_between("tryout_sessions", "starts_at", format_ts(start), format_ts(end))
    offers = store.list_between("tryout_offers", "offered_at", format_ts(start), format_ts(end))
    return {
        "sessions": len(sessions),
        "by_age_group": commands.counts_by(sessions, "age_group", AGE_GROUPS),
        "offers": len(offers),
        "accepted": commands.count_where(offers, "status", "accepted"),
        "declined": commands.count_where(offers, "status", "declined"),
        "expired": commands.count_where(offers, "status", "expired"),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    age_groups=AGE_GROUPS,
    squad_sizes=SQUAD_SIZES,
    weights_bps=WEIGHTS_BPS,
    min_evaluators=MIN_EVALUATORS,
    offer_expiry_days=OFFER_EXPIRY_DAYS,
)
list_sessions = commands.lister(
    "tryout_sessions", order="starts_at", filters=("age_group", "season", "status")
)
add_session = commands.creator(
    "tryout_sessions", ("age_group", "season", "starts_at", "ends_at", "sheet_id")
)
close_session = commands.dated_transitioner("tryout_sessions", "closed")
evaluate = commands.creator(
    "tryout_evaluations",
    (
        "session_id",
        "skater_name",
        "evaluator_name",
        "relationship",
        "skating",
        "skills",
        "game_sense",
        "evaluated_at",
    ),
)
list_evaluations = commands.lister(
    "tryout_evaluations", order="skater_name", int_filters=("session_id",)
)
offer = commands.creator(
    "tryout_offers", ("session_id", "skater_name", "offered_at", "guardian_contacted")
)
list_offers = commands.lister(
    "tryout_offers", order="rank_at_offer", filters=("status",), int_filters=("session_id",)
)


@commands.options("session_id")
def ranking(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Composite ranking for a session (manager)."""
    return rankings(ctx.store, commands.require_int(args, "session_id"))


@commands.options("id", "response", "at")
def respond(ctx: commands.Context, args: commands.Args) -> Record:
    """Accept or decline an offer before expiry (manager)."""
    return respond_offer(
        ctx.store,
        commands.require_int(args, "id"),
        commands.require(args, "response"),
        commands.require(args, "at"),
    )


@commands.options("session_id", "at")
def expire(ctx: commands.Context, args: commands.Args) -> Record:
    """Expire stale offers in a session (manager)."""
    return expire_offers(
        ctx.store, commands.require_int(args, "session_id"), commands.require_date(args, "at")
    )


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Tryout summary over a window (manager)."""
    start, end = commands.date_window(args)
    return tryouts_summary(ctx.store, start, end)


COMMANDS = commands.registry(
    "tryouts",
    ("catalogue", "Age groups, squad sizes, scoring weights.", catalogue),
    ("sessions", "Tryout sessions.", list_sessions),
    ("session-add", "Open a tryout session (manager).", add_session),
    ("session-close", "Close a tryout session (manager).", close_session),
    ("evaluate", "Score a skater (manager).", evaluate),
    ("evaluations", "Evaluation register (manager).", list_evaluations),
    ("ranking", "Composite ranking (manager).", ranking),
    ("offer", "Offer a squad place in rank order (manager).", offer),
    ("offers", "Offer register (manager).", list_offers),
    ("respond", "Accept or decline an offer (manager).", respond),
    ("expire", "Expire stale offers (manager).", expire),
    ("summary", "Tryout summary over a window (manager).", summary),
)
