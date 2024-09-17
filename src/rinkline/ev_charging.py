"""EV charging in the car park: energy, tariffs, and overstay.

Rules unique to this slice:
- Energy is metered in tenths of a kWh and priced in exact cents
  per kWh by tariff band; the charge is integer arithmetic with
  the rounding rule stated once here: half a cent rounds up.
- A bay has one live session. Starting a second session on a bay,
  or ending a session before it started, is refused; the meter
  reading at the end cannot be below the reading at the start.
- Overstay is separate from energy: minutes past the grace period
  after charging completes are billed per started quarter hour,
  so a driver who leaves the car all day pays for the bay, not
  just the electrons.
- A faulted charger cannot start sessions until cleared, and its
  fault is recorded with the session history intact.
- Charger locations and tariffs are viewer-safe. Starting and
  ending sessions need an operator; chargers, refunds, and the
  revenue summary need a manager.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, money, ref, stamp, status, text

CONNECTOR_KINDS = ("type2", "ccs", "chademo")
TARIFF_CENTS_PER_KWH = {"standard": 45, "peak": 65, "off_peak": 30, "staff": 20}
GRACE_MINUTES = 30
OVERSTAY_CENTS_PER_QUARTER = 150
MAX_POWER_KW_TENTHS = 1500


def energy_charge_cents(kwh_tenths: int, tariff: str) -> int:
    """Exact energy charge: tenths of kWh at cents per kWh, half up."""
    if tariff not in TARIFF_CENTS_PER_KWH:
        raise ValidationError(f"unknown tariff {tariff!r}")
    if kwh_tenths < 0:
        raise ValidationError("kwh_tenths must not be negative")
    return (kwh_tenths * TARIFF_CENTS_PER_KWH[tariff] + 5) // 10


def overstay_cents(minutes_past_grace: int) -> int:
    """Overstay per started quarter hour past the grace period."""
    if minutes_past_grace <= 0:
        return 0
    quarters = -(-minutes_past_grace // 15)
    return quarters * OVERSTAY_CENTS_PER_QUARTER


def _validate_charger(_store: Store, values: Record) -> None:
    if int(values["power_kw_tenths"]) > MAX_POWER_KW_TENTHS:
        raise ValidationError("charger power passes the site supply limit")


def _validate_session(store: Store, values: Record) -> None:
    charger = store.get("ev_chargers", int(values["charger_id"]))
    if charger["status"] != "available" and "id" not in values:
        raise ConflictError(f"charger {charger['code']} is {charger['status']}")
    if values.get("ended_at") and parse_ts(str(values["ended_at"])) < parse_ts(
        str(values["started_at"])
    ):
        raise ValidationError("session ended_at is before started_at")
    if int(values["meter_end_tenths"]) and int(values["meter_end_tenths"]) < int(
        values["meter_start_tenths"]
    ):
        raise ValidationError("meter reading went backwards")


CHARGER_SPEC = Spec(
    table="ev_chargers",
    fields=(
        text("code", max_length=20),
        text("bay", max_length=20),
        text("connector", choices=CONNECTOR_KINDS),
        count("power_kw_tenths", minimum=10, maximum=MAX_POWER_KW_TENTHS),
        status("available", ("available", "charging", "fault", "out_of_service")),
    ),
    unique=("code", "bay"),
    transitions={
        "available": ("charging", "fault", "out_of_service"),
        "charging": ("available", "fault"),
        "fault": ("available", "out_of_service"),
        "out_of_service": ("available",),
    },
    validate=_validate_charger,
)

SESSION_SPEC = Spec(
    table="ev_sessions",
    fields=(
        ref("charger_id"),
        text("vehicle_ref", max_length=30),
        stamp("started_at"),
        stamp("ended_at", required=False),
        count("meter_start_tenths", maximum=10_000_000),
        count("meter_end_tenths", maximum=10_000_000, default=0),
        text("tariff", choices=tuple(TARIFF_CENTS_PER_KWH)),
        money("energy_cents", default=0),
        money("overstay_cents", default=0),
        money("paid_cents", default=0),
        status("charging", ("charging", "complete", "paid", "refunded")),
    ),
    transitions={
        "charging": ("complete",),
        "complete": ("paid", "refunded"),
        "paid": ("refunded",),
    },
    validate=_validate_session,
)

FAULT_SPEC = Spec(
    table="ev_faults",
    fields=(
        ref("charger_id"),
        stamp("reported_at"),
        text("fault", max_length=80),
        stamp("cleared_at", required=False),
        status("open", ("open", "cleared")),
    ),
    transitions={"open": ("cleared",)},
)

SPECS = {s.table: s for s in (CHARGER_SPEC, SESSION_SPEC, FAULT_SPEC)}

catalogue = commands.catalogue_of(
    connectors=CONNECTOR_KINDS,
    tariffs_cents_per_kwh=dict(TARIFF_CENTS_PER_KWH),
    grace_minutes=GRACE_MINUTES,
    overstay_cents_per_quarter=OVERSTAY_CENTS_PER_QUARTER,
)
add_charger = commands.creator("ev_chargers", ("code", "bay", "connector", "power_kw_tenths"))
list_chargers = commands.lister("ev_chargers", order="code", filters=("status", "connector"))


@commands.options("charger_id", "vehicle_ref", "started_at", "meter_start_tenths", "tariff")
def start(ctx: commands.Context, args: commands.Args) -> Record:
    """Start a charging session on a free bay."""
    charger = ctx.store.get("ev_chargers", commands.require_int(args, "charger_id"))
    commands.require_date(args, "started_at")
    with ctx.store.transaction():
        session = ctx.store.create(
            "ev_sessions",
            {
                "charger_id": charger["id"],
                "vehicle_ref": commands.require(args, "vehicle_ref"),
                "started_at": args["started_at"],
                "meter_start_tenths": commands.require_int(args, "meter_start_tenths"),
                "tariff": commands.require(args, "tariff"),
            },
        )
        ctx.store.transition("ev_chargers", int(charger["id"]), "charging")
    return session


@commands.options("id", "ended_at", "meter_end_tenths", "charge_complete_at")
def end(ctx: commands.Context, args: commands.Args) -> Record:
    """End a session: energy plus any overstay past grace, exact."""
    session = ctx.store.get("ev_sessions", commands.require_int(args, "id"))
    if session["status"] != "charging":
        raise ConflictError(f"session is {session['status']}")
    ended = commands.require_date(args, "ended_at")
    meter_end = commands.require_int(args, "meter_end_tenths")
    kwh_tenths = meter_end - int(session["meter_start_tenths"])
    if kwh_tenths < 0:
        raise ValidationError("meter reading went backwards")
    complete_raw = commands.optional(args, "charge_complete_at") or args["ended_at"]
    complete = parse_ts(complete_raw, "charge_complete_at")
    past_grace = int((ended - complete).total_seconds() // 60) - GRACE_MINUTES
    energy = energy_charge_cents(kwh_tenths, str(session["tariff"]))
    overstay = overstay_cents(past_grace)
    with ctx.store.transaction():
        done = ctx.store.transition(
            "ev_sessions",
            int(session["id"]),
            "complete",
            {
                "ended_at": args["ended_at"],
                "meter_end_tenths": meter_end,
                "energy_cents": energy,
                "overstay_cents": overstay,
            },
        )
        ctx.store.transition("ev_chargers", int(session["charger_id"]), "available")
    done["kwh_tenths"] = kwh_tenths
    done["total_cents"] = energy + overstay
    return done


@commands.options("id", "amount_cents", "at")
def pay(ctx: commands.Context, args: commands.Args) -> Record:
    """Pay a completed session exactly; overpayment is refused."""
    session = ctx.store.get("ev_sessions", commands.require_int(args, "id"))
    amount = commands.require_payment_cents(args)
    total = int(session["energy_cents"]) + int(session["overstay_cents"])
    if amount != total:
        raise ValidationError(f"payment must be the exact total {total} cents")
    return ctx.store.transition("ev_sessions", int(session["id"]), "paid", {"paid_cents": amount})


@commands.options("charger_id", "reported_at", "fault")
def report_fault(ctx: commands.Context, args: commands.Args) -> Record:
    """Report a charger fault, taking it out of service."""
    charger = ctx.store.get("ev_chargers", commands.require_int(args, "charger_id"))
    commands.require_date(args, "reported_at")
    if charger["status"] == "charging":
        raise ConflictError("charger is mid-session; end the session first")
    with ctx.store.transaction():
        entry = ctx.store.create(
            "ev_faults",
            {
                "charger_id": charger["id"],
                "reported_at": args["reported_at"],
                "fault": commands.require(args, "fault"),
            },
        )
        ctx.store.transition("ev_chargers", int(charger["id"]), "fault")
    return entry


@commands.options("id", "cleared_at")
def clear_fault(ctx: commands.Context, args: commands.Args) -> Record:
    """Clear a charger fault and return it to service (manager)."""
    commands.require_date(args, "cleared_at")
    fault = ctx.store.get("ev_faults", commands.require_int(args, "id"))
    with ctx.store.transaction():
        done = ctx.store.transition(
            "ev_faults", int(fault["id"]), "cleared", {"cleared_at": args["cleared_at"]}
        )
        ctx.store.transition("ev_chargers", int(fault["charger_id"]), "available")
    return done


@commands.options("id", "at")
def refund(ctx: commands.Context, args: commands.Args) -> Record:
    """Refund a paid session in full (manager)."""
    commands.require_date(args, "at")
    session = ctx.store.get("ev_sessions", commands.require_int(args, "id"))
    if session["status"] != "paid":
        raise ConflictError("only a paid session can be refunded")
    return ctx.store.transition("ev_sessions", int(session["id"]), "refunded")


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Energy sold and revenue by tariff over a window (manager)."""
    sessions = commands.window_rows(ctx.store, "ev_sessions", "started_at", args)
    paid = [row for row in sessions if row["status"] == "paid"]
    chargers = ctx.store.list("ev_chargers")
    return {
        "sessions": len(sessions),
        "paid_sessions": len(paid),
        "kwh_tenths": sum(
            int(r["meter_end_tenths"]) - int(r["meter_start_tenths"])
            for r in sessions
            if r["status"] in ("complete", "paid")
        ),
        "energy_cents": commands.total_cents(paid, "energy_cents"),
        "overstay_cents": commands.total_cents(paid, "overstay_cents"),
        "revenue_cents": commands.total_cents(paid, "paid_cents"),
        "chargers_available": commands.count_where(chargers, "status", "available"),
        "chargers_fault": commands.count_where(chargers, "status", "fault"),
        "by_tariff": commands.group_totals(paid, "tariff", "paid_cents"),
    }


COMMANDS = (
    commands.cmd("ev catalogue", "Connectors and tariffs.", catalogue),
    commands.cmd("ev chargers", "List chargers and bays.", list_chargers),
    commands.cmd("ev charger-add", "Add a charger (manager).", add_charger),
    commands.cmd("ev start", "Start a charging session.", start),
    commands.cmd("ev end", "End a session and price it.", end),
    commands.cmd("ev pay", "Pay a completed session.", pay),
    commands.cmd("ev fault", "Report a charger fault.", report_fault),
    commands.cmd("ev clear-fault", "Clear a fault (manager).", clear_fault),
    commands.cmd("ev refund", "Refund a session (manager).", refund),
    commands.cmd("ev summary", "Charging revenue summary (manager).", summary),
)
