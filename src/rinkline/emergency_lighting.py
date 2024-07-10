"""Emergency lighting: monthly flick tests and annual duration.

Rules unique to this slice:
- Two test kinds with different meanings: a monthly functional
  test proves the lamp strikes, an annual duration test proves
  the battery holds for its rated minutes. A duration test that
  stops short of the rating is a failure even if the lamp lit.
- A fitting with no functional test inside thirty-five days, or
  no duration test inside thirteen months, is overdue; the two
  clocks are reported separately because they fail differently.
- A failed test opens a remedial defect with a due date seven
  days out for escape-route fittings and twenty-eight for the
  rest; closing it needs a passing retest, not a note.
- Battery age is tracked from installation: fittings older than
  eight years are flagged for replacement planning before they
  start failing duration tests in a batch.
- Fitting codes and overdue state are viewer-safe. Recording a
  test needs an operator; defects and replacement planning need
  a manager.
"""

from __future__ import annotations

from datetime import timedelta

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Spec, Store, count, flag, ref, stamp, status, text

ZONES = ("escape_route", "concourse", "rink_side", "changing", "plant_room", "car_park")
TEST_KINDS = ("functional", "duration")
FUNCTIONAL_INTERVAL_DAYS = 35
DURATION_INTERVAL_DAYS = 395
BATTERY_PLAN_YEARS = 8


def remedial_due_days(zone: str) -> int:
    return 7 if zone == "escape_route" else 28


def _validate_fitting(_store: Store, values: Record) -> None:
    if int(values["rated_minutes"]) not in (60, 90, 120, 180):
        raise ValidationError("rated_minutes must be a standard 60, 90, 120, or 180")


def _validate_test(store: Store, values: Record) -> None:
    fitting = store.get("light_fittings", int(values["fitting_id"]))
    if values["status"] in ("passed", "failed") and fitting["status"] == "retired":
        raise ConflictError(f"fitting {fitting['code']} is retired")
    if str(values["kind"]) == "functional" and int(values["held_minutes"]) > 5:
        raise ValidationError("a functional test holds at most 5 minutes; use duration")


def _classify_test(store: Store, values: Record) -> None:
    _validate_test(store, values)
    fitting = store.get("light_fittings", int(values["fitting_id"]))
    if not int(values["lamp_lit"]) or (
        str(values["kind"]) == "duration"
        and int(values["held_minutes"]) < int(fitting["rated_minutes"])
    ):
        values["status"] = "failed"
    else:
        values["status"] = "passed"


FITTING_SPEC = Spec(
    table="light_fittings",
    fields=(
        text("code", max_length=24),
        text("zone", choices=ZONES),
        count("rated_minutes", minimum=1, maximum=600),
        stamp("installed_at"),
        status("in_service", ("in_service", "defective", "retired")),
    ),
    unique=("code",),
    transitions={
        "in_service": ("defective", "retired"),
        "defective": ("in_service", "retired"),
    },
    validate=_validate_fitting,
)

TEST_SPEC = Spec(
    table="light_tests",
    fields=(
        ref("fitting_id"),
        text("kind", choices=TEST_KINDS),
        stamp("tested_at"),
        flag("lamp_lit"),
        count("held_minutes", maximum=600, default=0),
        text("tester_name", max_length=60),
        stamp("remedial_due_at", required=False),
        status("passed", ("passed", "failed", "void")),
    ),
    transitions={"passed": ("void",), "failed": ("void",)},
    before_create=_classify_test,
    before_update=_validate_test,
)

SPECS = {spec.table: spec for spec in (FITTING_SPEC, TEST_SPEC)}


@commands.options()
def policy(_ctx: commands.Context, _args: commands.Args) -> Record:
    """Test intervals and remedial clocks; viewer-safe."""
    return {
        "zones": list(ZONES),
        "functional_interval_days": FUNCTIONAL_INTERVAL_DAYS,
        "duration_interval_days": DURATION_INTERVAL_DAYS,
        "escape_route_remedial_days": remedial_due_days("escape_route"),
        "other_remedial_days": remedial_due_days("concourse"),
        "battery_plan_years": BATTERY_PLAN_YEARS,
    }


add_fitting = commands.creator("light_fittings", ("code", "zone", "rated_minutes", "installed_at"))
list_fittings = commands.lister("light_fittings", order="code", filters=("zone", "status"))


@commands.options("fitting_id", "kind", "tested_at", "lamp_lit", "held_minutes", "tester_name")
def record_test(ctx: commands.Context, args: commands.Args) -> Record:
    values: Record = {
        "fitting_id": commands.require_int(args, "fitting_id"),
        "kind": commands.require(args, "kind"),
        "tested_at": commands.require(args, "tested_at"),
        "lamp_lit": 1 if commands.flag_value(args, "lamp_lit") else 0,
        "held_minutes": commands.optional_int(args, "held_minutes", 0),
        "tester_name": commands.require(args, "tester_name"),
    }
    with ctx.store.transaction():
        entry = ctx.store.create("light_tests", values)
        fitting = ctx.store.get("light_fittings", int(values["fitting_id"]))
        if entry["status"] == "failed":
            from rinkline.dates import format_ts

            due = parse_ts(str(values["tested_at"])) + timedelta(
                days=remedial_due_days(str(fitting["zone"]))
            )
            entry = ctx.store.update(
                "light_tests", int(entry["id"]), {"remedial_due_at": format_ts(due)}
            )
            if fitting["status"] == "in_service":
                ctx.store.transition("light_fittings", int(fitting["id"]), "defective")
        elif fitting["status"] == "defective" and str(values["kind"]) == "duration":
            ctx.store.transition("light_fittings", int(fitting["id"]), "in_service")
        return entry


def _tests(store: Store, fitting_id: int, kind: str) -> list[Record]:
    return [
        row
        for row in store.list("light_tests", where={"fitting_id": fitting_id}, order="tested_at")
        if row["kind"] == kind and row["status"] == "passed"
    ]


@commands.options("at")
def overdue(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Fittings past either test clock at an instant (viewer)."""
    at = commands.require_date(args, "at")
    rows: list[Record] = []
    for fitting in ctx.store.list("light_fittings", order="code"):
        if fitting["status"] == "retired":
            continue
        clocks: list[str] = []
        functional = _tests(ctx.store, int(fitting["id"]), "functional")
        if not functional or at > parse_ts(str(functional[-1]["tested_at"])) + timedelta(
            days=FUNCTIONAL_INTERVAL_DAYS
        ):
            clocks.append("functional")
        duration = _tests(ctx.store, int(fitting["id"]), "duration")
        if not duration or at > parse_ts(str(duration[-1]["tested_at"])) + timedelta(
            days=DURATION_INTERVAL_DAYS
        ):
            clocks.append("duration")
        if clocks:
            rows.append(
                {
                    "code": fitting["code"],
                    "zone": fitting["zone"],
                    "status": fitting["status"],
                    "overdue_clocks": clocks,
                }
            )
    return rows


@commands.options("at")
def defects(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Open failed tests with remedial due dates (manager)."""
    at = commands.require_date(args, "at")
    codes = {int(row["id"]): row for row in ctx.store.list("light_fittings")}
    rows: list[Record] = []
    for row in ctx.store.list("light_tests", where={"status": "failed"}, order="tested_at"):
        fitting = codes[int(row["fitting_id"])]
        if fitting["status"] != "defective":
            continue
        due = parse_ts(str(row["remedial_due_at"])) if row["remedial_due_at"] else None
        rows.append(
            {
                "code": fitting["code"],
                "zone": fitting["zone"],
                "kind": row["kind"],
                "tested_at": row["tested_at"],
                "remedial_due_at": row["remedial_due_at"],
                "days_overdue": (at - due).days if due and at > due else 0,
            }
        )
    return rows


@commands.options("at")
def replacement_plan(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Fittings whose batteries pass the planning age (manager)."""
    at = commands.require_date(args, "at")
    rows: list[Record] = []
    for fitting in ctx.store.list("light_fittings", order="installed_at"):
        if fitting["status"] == "retired":
            continue
        installed = parse_ts(str(fitting["installed_at"]))
        age_days = (at - installed).days
        if age_days >= BATTERY_PLAN_YEARS * 365:
            rows.append(
                {
                    "code": fitting["code"],
                    "zone": fitting["zone"],
                    "installed_at": fitting["installed_at"],
                    "age_years": age_days // 365,
                }
            )
    return rows


@commands.options("id", "at")
def retire(ctx: commands.Context, args: commands.Args) -> Record:
    fitting = commands.get_guarded(
        ctx, "light_fittings", args, ("in_service", "defective"), "fitting #{id} is {status}"
    )
    commands.require_date(args, "at")
    return ctx.store.transition("light_fittings", int(fitting["id"]), "retired")


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    rows = [
        row
        for row in commands.window_rows(ctx.store, "light_tests", "tested_at", args)
        if row["status"] != "void"
    ]
    return {
        "tests": len(rows),
        "passed": sum(1 for row in rows if row["status"] == "passed"),
        "failed": sum(1 for row in rows if row["status"] == "failed"),
        "duration_tests": sum(1 for row in rows if row["kind"] == "duration"),
        "fittings_defective": ctx.store.count("light_fittings", where={"status": "defective"}),
        "fittings_in_service": ctx.store.count("light_fittings", where={"status": "in_service"}),
    }


COMMANDS = (
    commands.cmd("lighting policy", "Test intervals and clocks.", policy),
    commands.cmd("lighting fitting-add", "Add a fitting (manager).", add_fitting),
    commands.cmd("lighting fittings", "List fittings.", list_fittings),
    commands.cmd("lighting test", "Record a functional/duration test.", record_test),
    commands.cmd("lighting overdue", "Fittings past a test clock.", overdue),
    commands.cmd("lighting defects", "Open defects with due dates (manager).", defects),
    commands.cmd("lighting replacement-plan", "Ageing batteries (manager).", replacement_plan),
    commands.cmd("lighting retire", "Retire a fitting (manager).", retire),
    commands.cmd("lighting summary", "Test totals (manager).", summary),
)
