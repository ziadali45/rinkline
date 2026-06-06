"""Mailing lists: consent, campaigns, and bounce hygiene.

Rules unique to this slice:
- A subscriber joins with a recorded consent basis (explicit
  signup, membership, ticket purchase) and the date it was given;
  there is no "imported from somewhere" basis, because that is
  how lists become spam.
- Unsubscribing is immediate and permanent for that list: a
  resubscribe needs a fresh consent record dated after the
  unsubscribe, not a status flip.
- A campaign records recipients, bounces, and unsubscribes as
  exact counts; bounce rate is basis points, and a campaign over
  500 bps bounces flags the list for cleaning before the next
  send.
- Hard-bounced addresses are suppressed in the same transaction
  as the campaign result that revealed them.
- Addresses are personal data: every register is manager-only,
  and exports do not exist as a command at all.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, ref, spec, stamp, status, text
from rinkline.store_spec import creating

CONSENT_BASES = ("explicit_signup", "membership", "ticket_purchase", "event_registration")
BOUNCE_FLAG_BPS = 500
MAX_SEND_PER_DAY = 5_000


def bounce_rate_bps(recipients: int, bounces: int) -> int:
    if recipients < 1:
        raise ValidationError("recipients must be at least 1")
    if not 0 <= bounces <= recipients:
        raise ValidationError("bounces must be between 0 and recipients")
    return bounces * 10_000 // recipients


def _list(store: Store, list_id: int) -> Record:
    return store.get("mailing_lists", list_id)


def _validate_list(_store: Store, values: Record) -> None:
    if int(values["send_cap_per_day"]) > MAX_SEND_PER_DAY:
        raise ValidationError(f"send cap is at most {MAX_SEND_PER_DAY} a day")


def _validate_subscriber(store: Store, values: Record) -> None:
    if not creating(values):
        return
    mailing_list = _list(store, int(values["list_id"]))
    if mailing_list["status"] != "active":
        raise ConflictError(f"list #{mailing_list['id']} is {mailing_list['status']}")
    # Case-insensitive address match runs in SQL (LOWER on both
    # sides, value bound); only same-address rows on this list
    # ever leave the database, however large the list grows.
    rows = store.list_lower(
        "mailing_subscribers",
        "address",
        str(values["address"]),
        where={"list_id": mailing_list["id"]},
    )
    for row in rows:
        if row["status"] == "subscribed":
            raise ConflictError("that address is already subscribed")
        if (
            row["status"] == "unsubscribed"
            and row["unsubscribed_at"]
            and parse_ts(str(values["consent_at"])) <= parse_ts(str(row["unsubscribed_at"]))
        ):
            raise ConflictError("resubscribing needs fresh consent dated after the unsubscribe")
        if row["status"] == "suppressed":
            raise ConflictError("that address is suppressed after a hard bounce")


def _validate_campaign(store: Store, values: Record) -> None:
    mailing_list = _list(store, int(values["list_id"]))
    if mailing_list["status"] != "active":
        raise ConflictError(f"list #{mailing_list['id']} is {mailing_list['status']}")
    rate = bounce_rate_bps(int(values["recipients"]), int(values["bounces"]))
    values["bounce_rate_bps"] = rate
    if int(values["unsubscribes"]) > int(values["recipients"]):
        raise ValidationError("unsubscribes cannot exceed recipients")


LIST_SPEC = spec(
    "mailing_lists",
    name=text(max_length=60),
    purpose=text(max_length=200),
    send_cap_per_day=count(minimum=1, maximum=MAX_SEND_PER_DAY, default=1_000),
    status=status("active", ("active", "paused", "retired")),
    transitions={"active": ("paused", "retired"), "paused": ("active", "retired")},
    validate=_validate_list,
)

SUBSCRIBER_SPEC = spec(
    "mailing_subscribers",
    list_id=ref(),
    address=email(name="address"),
    consent_basis=text(choices=CONSENT_BASES),
    consent_at=stamp(),
    unsubscribed_at=stamp(required=False),
    status=status("subscribed", ("subscribed", "unsubscribed", "suppressed")),
    transitions={
        "subscribed": ("unsubscribed", "suppressed"),
        "unsubscribed": ("subscribed",),
    },
    validate=_validate_subscriber,
)

CAMPAIGN_SPEC = spec(
    "mailing_campaigns",
    list_id=ref(),
    subject=text(max_length=120),
    sent_at=stamp(),
    recipients=count(minimum=1, maximum=1_000_000),
    bounces=count(minimum=0, maximum=1_000_000, default=0),
    unsubscribes=count(minimum=0, maximum=1_000_000, default=0),
    bounce_rate_bps=count(minimum=0, maximum=10_000, default=0),
    status=status("sent", ("sent", "flagged", "void")),
    transitions={"sent": ("flagged", "void"), "flagged": ("void",)},
    validate=_validate_campaign,
)

SPECS = {s.table: s for s in (LIST_SPEC, SUBSCRIBER_SPEC, CAMPAIGN_SPEC)}


# -- service layer ---------------------------------------------------
def unsubscribe(store: Store, subscriber_id: int, unsubscribed_at: str) -> Record:
    """Unsubscribe immediately; the date guards any resubscribe."""
    parse_ts(unsubscribed_at, "unsubscribed_at")
    subscriber = store.get("mailing_subscribers", subscriber_id)
    if parse_ts(unsubscribed_at) < parse_ts(str(subscriber["consent_at"])):
        raise ValidationError("unsubscribed_at cannot precede consent_at")
    return store.transition(
        "mailing_subscribers",
        subscriber_id,
        "unsubscribed",
        {"unsubscribed_at": unsubscribed_at},
    )


def record_campaign(
    store: Store,
    list_id: int,
    subject: str,
    sent_at: str,
    recipients: int,
    bounces: int,
    unsubscribes: int,
    hard_bounced: list[str],
) -> Record:
    """Record a send; hard bounces suppress, high rate flags."""
    parse_ts(sent_at, "sent_at")
    with store.transaction():
        campaign = store.create(
            "mailing_campaigns",
            {
                "list_id": list_id,
                "subject": subject,
                "sent_at": sent_at,
                "recipients": recipients,
                "bounces": bounces,
                "unsubscribes": unsubscribes,
            },
        )
        suppressed = 0
        for address in hard_bounced:
            # One bound LOWER match per bounced address, not a scan
            # of every subscribed row per address.
            rows = store.list_lower(
                "mailing_subscribers",
                "address",
                address,
                where={"list_id": list_id, "status": "subscribed"},
            )
            for row in rows:
                store.transition("mailing_subscribers", int(row["id"]), "suppressed")
                suppressed += 1
        if int(campaign["bounce_rate_bps"]) > BOUNCE_FLAG_BPS:
            campaign = store.transition("mailing_campaigns", int(campaign["id"]), "flagged")
    campaign["suppressed"] = suppressed
    campaign["needs_cleaning"] = int(campaign["bounce_rate_bps"]) > BOUNCE_FLAG_BPS
    return campaign


def list_position(store: Store, list_id: int) -> Record:
    """Subscriber counts by state for one list."""
    mailing_list = _list(store, list_id)
    by_status = store.group_counts(
        "mailing_subscribers",
        "status",
        where={"list_id": list_id},
        choices=("subscribed", "unsubscribed", "suppressed"),
    )
    return {
        "list_id": list_id,
        "name": mailing_list["name"],
        "status": mailing_list["status"],
        "subscribed": by_status["subscribed"],
        "unsubscribed": by_status["unsubscribed"],
        "suppressed": by_status["suppressed"],
        "by_consent_basis": store.group_counts(
            "mailing_subscribers",
            "consent_basis",
            where={"list_id": list_id},
            choices=CONSENT_BASES,
        ),
    }


def mailing_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Campaigns and list health over a window (manager)."""
    window = store.window(start, end)
    recipients = window.total("mailing_campaigns", "recipients", "sent_at")
    bounces = window.total("mailing_campaigns", "bounces", "sent_at")
    return {
        "campaigns": window.count("mailing_campaigns", "sent_at"),
        "flagged": window.count("mailing_campaigns", "sent_at", status="flagged"),
        "recipients": recipients,
        "bounces": bounces,
        "bounce_rate_bps": bounce_rate_bps(recipients, bounces) if recipients else 0,
        "unsubscribes": window.total("mailing_campaigns", "unsubscribes", "sent_at"),
        "lists_active": store.count("mailing_lists", {"status": "active"}),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    consent_bases=CONSENT_BASES,
    bounce_flag_bps=BOUNCE_FLAG_BPS,
    max_send_per_day=MAX_SEND_PER_DAY,
)
list_lists = commands.lister("mailing_lists", order="name", filters=("status",))
add_list = commands.creator("mailing_lists", ("name", "purpose", "send_cap_per_day"))
pause_list = commands.dated_transitioner("mailing_lists", "paused")
list_subscribers = commands.lister(
    "mailing_subscribers",
    order="consent_at",
    filters=("status", "consent_basis"),
    int_filters=("list_id",),
)
subscribe = commands.creator(
    "mailing_subscribers", ("list_id", "address", "consent_basis", "consent_at")
)
list_campaigns = commands.lister(
    "mailing_campaigns", order="sent_at", filters=("status",), int_filters=("list_id",)
)


@commands.options("id", "unsubscribed_at")
def unsubscribe_cmd(ctx: commands.Context, args: commands.Args) -> Record:
    """Unsubscribe an address immediately (manager)."""
    return unsubscribe(
        ctx.store,
        commands.require_int(args, "id"),
        commands.require(args, "unsubscribed_at"),
    )


@commands.options(
    "list_id",
    "subject",
    "sent_at",
    "recipients",
    "bounces",
    "unsubscribes",
    "hard_bounced",
)
def campaign(ctx: commands.Context, args: commands.Args) -> Record:
    """Record a campaign send and its bounces (manager)."""
    hard = [part.strip() for part in args.get("hard_bounced", "").split(",") if part.strip()]
    return record_campaign(
        ctx.store,
        commands.require_int(args, "list_id"),
        commands.require(args, "subject"),
        commands.require(args, "sent_at"),
        commands.require_int(args, "recipients"),
        commands.optional_int(args, "bounces", 0),
        commands.optional_int(args, "unsubscribes", 0),
        hard,
    )


@commands.options("list_id")
def position(ctx: commands.Context, args: commands.Args) -> Record:
    """Subscriber position of one list (manager)."""
    return list_position(ctx.store, commands.require_int(args, "list_id"))


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Mailing summary over a window (manager)."""
    start, end = commands.date_window(args)
    return mailing_summary(ctx.store, start, end)


COMMANDS = commands.registry(
    "mailing",
    ("catalogue", "Consent bases and bounce threshold.", catalogue),
    ("lists", "Mailing list register (manager).", list_lists),
    ("list-add", "Create a mailing list (manager).", add_list),
    ("list-pause", "Pause a mailing list (manager).", pause_list),
    ("subscribe", "Subscribe with recorded consent (manager).", subscribe),
    ("subscribers", "Subscriber register (manager).", list_subscribers),
    ("unsubscribe", "Unsubscribe an address (manager).", unsubscribe_cmd),
    ("campaign", "Record a campaign send (manager).", campaign),
    ("campaigns", "Campaign register (manager).", list_campaigns),
    ("position", "List subscriber position (manager).", position),
    ("summary", "Mailing summary over a window (manager).", summary),
)
