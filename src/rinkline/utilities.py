"""Utility meters and readings: exact units, honest anomalies.

Rules unique to this slice:
- Readings are integers in the meter's own unit (kWh, cubic
  metres, litres) times a whole-number multiplier, so consumption
  and cost are exact integer arithmetic: milli-cents per unit in,
  cents out, rounded half-up once at the end, never floats.
- A reading may not go backwards. A meter exchange is its own
  event: the old meter is retired with a final reading and the new
  meter starts from its own initial reading, so a swapped meter
  cannot manufacture negative consumption.
- Consumption between readings is compared with the previous
  period of similar length; a jump past one hundred and fifty
  percent flags the reading as an anomaly for a manager to check,
  but the reading still records — hiding a spike helps nobody.
- Estimated readings are labelled and excluded from the anomaly
  comparison baseline, because an estimate compared with an
  estimate proves nothing.
- Meter codes and consumption are operational, not personal:
  the register and latest readings are viewer-safe, recording a
  reading needs an operator, retiring a meter needs a manager.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, flag, ref, specs_of, stamp, status, text

KINDS = ("electricity", "gas", "water", "district_heat")
UNITS = {"electricity": "kWh", "gas": "m3", "water": "m3", "district_heat": "kWh"}
ANOMALY_PCT = 150


def cost_cents(units: int, multiplier: int, milli_cents_per_unit: int) -> int:
    """Exact cost: units x multiplier x milli-cents, half-up to cents."""
    if units < 0 or multiplier < 1 or milli_cents_per_unit < 0:
        raise ValidationError("cost inputs must be non-negative with multiplier >= 1")
    milli = units * multiplier * milli_cents_per_unit
    return (milli + 500) // 1000


def _validate_meter(_store: Store, values: Record) -> None:
    if str(values["unit"]) != UNITS[str(values["kind"])]:
        raise ValidationError(
            f"a {values['kind']} meter reads in {UNITS[str(values['kind'])]}, not {values['unit']}"
        )


def _previous_reading(store: Store, meter_id: int, exclude_id: object = None) -> Record | None:
    """The meter's last reading by explicit read date, fetched in SQL."""
    exclude = {"id": exclude_id} if exclude_id is not None else None
    return store.latest(
        "meter_readings",
        where={"meter_id": meter_id, "status": "recorded"},
        order="read_at",
        exclude=exclude,
    )


def _validate_reading(store: Store, values: Record) -> None:
    meter = store.get("utility_meters", int(values["meter_id"]))
    if values["status"] == "recorded" and meter["status"] == "retired":
        raise ConflictError(f"meter {meter['code']} is retired")
    read_at = parse_ts(str(values["read_at"]), "read_at")
    previous = _previous_reading(store, int(meter["id"]), values.get("id"))
    if previous is None:
        if int(values["reading_value"]) < int(meter["initial_reading"]):
            raise ValidationError("first reading is below the meter's initial reading")
        return
    if read_at <= parse_ts(str(previous["read_at"])):
        raise ValidationError("reading must be later than the previous reading")
    if int(values["reading_value"]) < int(previous["reading_value"]):
        raise ValidationError("reading goes backwards; record a meter exchange instead")


def _price_reading(store: Store, values: Record) -> None:
    _validate_reading(store, values)
    meter = store.get("utility_meters", int(values["meter_id"]))
    previous = _previous_reading(store, int(meter["id"]))
    baseline = int(previous["reading_value"]) if previous else int(meter["initial_reading"])
    consumed = (int(values["reading_value"]) - baseline) * int(meter["multiplier"])
    values["consumed_units"] = consumed
    values["cost_cents"] = cost_cents(
        int(values["reading_value"]) - baseline,
        int(meter["multiplier"]),
        int(meter["milli_cents_per_unit"]),
    )
    values["anomaly"] = 1 if _is_anomaly(store, meter, values, consumed) else 0


def _is_anomaly(store: Store, meter: Record, values: Record, consumed: int) -> bool:
    if int(values["estimated"]):
        return False
    latest_actual = store.latest(
        "meter_readings",
        where={"meter_id": meter["id"], "estimated": 0, "status": "recorded"},
        order="read_at",
    )
    if latest_actual is None:
        return False
    previous_consumed = int(latest_actual["consumed_units"])
    if previous_consumed <= 0:
        return consumed > 0
    return consumed * 100 > previous_consumed * ANOMALY_PCT


METER_SPEC = Spec(
    table="utility_meters",
    fields=(
        text("code", max_length=24),
        text("kind", choices=KINDS),
        text("unit", max_length=8),
        count("multiplier", minimum=1, maximum=1_000, default=1),
        count("milli_cents_per_unit", maximum=10_000_000, default=0),
        count("initial_reading", maximum=10**12, default=0),
        stamp("installed_at"),
        status("in_service", ("in_service", "retired")),
    ),
    unique=("code",),
    transitions={"in_service": ("retired",)},
    validate=_validate_meter,
)

READING_SPEC = Spec(
    table="meter_readings",
    fields=(
        ref("meter_id"),
        stamp("read_at"),
        count("reading_value", maximum=10**12),
        flag("estimated"),
        count("consumed_units", maximum=10**12, default=0),
        count("cost_cents", maximum=10**12, default=0),
        flag("anomaly"),
        text("reader_name", max_length=60),
        status("recorded", ("recorded", "void")),
    ),
    transitions={"recorded": ("void",)},
    before_create=_price_reading,
    before_update=_validate_reading,
)

SPECS = specs_of(METER_SPEC, READING_SPEC)


@commands.options()
def catalogue(_ctx: commands.Context, _args: commands.Args) -> Record:
    """Meter kinds, units, and the anomaly rule; viewer-safe."""
    return {
        "kinds": list(KINDS),
        "units": dict(UNITS),
        "anomaly_pct": ANOMALY_PCT,
        "cost_rule": "units x multiplier x milli-cents, half-up to cents",
    }


add_meter = commands.creator(
    "utility_meters",
    (
        "code",
        "kind",
        "unit",
        "multiplier",
        "milli_cents_per_unit",
        "initial_reading",
        "installed_at",
    ),
)
list_meters = commands.lister("utility_meters", order="code", filters=("kind", "status"))
list_readings = commands.lister("meter_readings", order="read_at", filters=("status",))


@commands.options("meter_id", "read_at", "reading_value", "estimated", "reader_name")
def record(ctx: commands.Context, args: commands.Args) -> Record:
    return ctx.store.create(
        "meter_readings",
        {
            "meter_id": commands.require_int(args, "meter_id"),
            "read_at": commands.require(args, "read_at"),
            "reading_value": commands.require_int(args, "reading_value"),
            "estimated": 1 if commands.flag_value(args, "estimated") else 0,
            "reader_name": commands.require(args, "reader_name"),
        },
    )


@commands.options("id", "at")
def void_reading(ctx: commands.Context, args: commands.Args) -> Record:
    """Void a misread; the next reading re-baselines on the prior one."""
    entry = commands.get_guarded(
        ctx, "meter_readings", args, ("recorded",), "reading #{id} is {status}"
    )
    commands.require_date(args, "at")
    latest = _previous_reading(ctx.store, int(entry["meter_id"]))
    if latest is not None and int(latest["id"]) != int(entry["id"]):
        raise ConflictError("only the latest reading can be voided")
    return ctx.store.transition("meter_readings", int(entry["id"]), "void")


@commands.options("id", "at", "final_reading")
def retire(ctx: commands.Context, args: commands.Args) -> Record:
    meter = commands.get_guarded(
        ctx, "utility_meters", args, ("in_service",), "meter #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    final = commands.require_int(args, "final_reading")
    previous = _previous_reading(ctx.store, int(meter["id"]))
    baseline = int(previous["reading_value"]) if previous else int(meter["initial_reading"])
    if final < baseline:
        raise ValidationError("final reading is below the last recorded reading")
    with ctx.store.transaction():
        if final > baseline:
            ctx.store.create(
                "meter_readings",
                {
                    "meter_id": int(meter["id"]),
                    "read_at": args["at"],
                    "reading_value": final,
                    "estimated": 0,
                    "reader_name": ctx.actor.name,
                },
            )
        _ = at
        return ctx.store.transition("utility_meters", int(meter["id"]), "retired")


@commands.options("kind")
def latest(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Latest reading per meter, optionally one kind (viewer)."""
    kind = commands.optional(args, "kind")
    if kind and kind not in KINDS:
        raise ValidationError(f"unknown meter kind {kind!r}")
    rows: list[Record] = []
    # The kind filter and the latest-per-meter pick both run in
    # SQL; no meter history is folded down in Python.
    meters = ctx.store.list("utility_meters", where={"kind": kind} if kind else None, order="code")
    latest_by_meter = ctx.store.latest_by(
        "meter_readings", "meter_id", "read_at", where={"status": "recorded"}
    )
    for meter in meters:
        reading = latest_by_meter.get(int(meter["id"]))
        rows.append(
            {
                "code": meter["code"],
                "kind": meter["kind"],
                "unit": meter["unit"],
                "status": meter["status"],
                "last_reading": reading["reading_value"] if reading else None,
                "last_read_at": reading["read_at"] if reading else None,
                "anomaly": bool(int(reading["anomaly"])) if reading else False,
            }
        )
    return rows


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Consumption and cost by utility kind in a window."""
    start, end = commands.date_window(args)
    window = ctx.store.window(start, end)
    # Per-kind figures aggregate in SQL over that kind's meter
    # ids, bound as a set; no reading rows leave the database.
    by_kind: dict[str, Record] = {}
    for kind in KINDS:
        meter_ids = tuple(
            int(row["id"])
            for row in ctx.store.list("utility_meters", where={"kind": kind}, order="code")
        )
        if not meter_ids:
            continue
        readings = window.count("meter_readings", "read_at", status="recorded", meter_id=meter_ids)
        if not readings:
            continue
        by_kind[kind] = {
            "readings": readings,
            "consumed_units": window.total(
                "meter_readings",
                "consumed_units",
                "read_at",
                status="recorded",
                meter_id=meter_ids,
            ),
            "cost_cents": window.total(
                "meter_readings",
                "cost_cents",
                "read_at",
                status="recorded",
                meter_id=meter_ids,
            ),
        }
    return {
        "readings": window.count("meter_readings", "read_at", status="recorded"),
        "by_kind": by_kind,
        "anomalies": window.total("meter_readings", "anomaly", "read_at", status="recorded"),
        "estimated": window.total("meter_readings", "estimated", "read_at", status="recorded"),
        "total_cost_cents": window.total(
            "meter_readings", "cost_cents", "read_at", status="recorded"
        ),
    }


COMMANDS = (
    commands.cmd("utilities catalogue", "Meter kinds and units.", catalogue),
    commands.cmd("utilities meter-add", "Register a meter (manager).", add_meter),
    commands.cmd("utilities meters", "List meters.", list_meters),
    commands.cmd("utilities record", "Record a reading.", record),
    commands.cmd("utilities readings", "List readings (manager).", list_readings),
    commands.cmd("utilities void", "Void the latest reading (manager).", void_reading),
    commands.cmd("utilities retire", "Retire with a final reading (manager).", retire),
    commands.cmd("utilities latest", "Latest reading per meter.", latest),
    commands.cmd("utilities summary", "Consumption and cost (manager).", summary),
)
