"""Curling: stone sets, pebbling, and sheet preparation.

Rules unique to this slice:
- A competition stone weighs 17,240-19,960 grams (38-44 lb); a set
  is 16 stones, and a set whose heaviest-to-lightest spread exceeds
  500 grams is not match-ready, however legal each stone is alone.
- Pebbling lays a measured film of droplets: 40 ml per square
  metre of sheet, so a 1,500 m2 sheet takes exactly 60,000 ml.
  A pebble run records water temperature in tenths of a degree;
  water below 40.0 C makes flat pebble and is refused for matches.
- The nipper pass that levels pebble tops is timed in seconds and
  must follow a pebble run on the same sheet within four hours;
  nipping yesterday's pebble is grooming, not preparation, and the
  record says so by refusing the link.
- Stone handles are colour-paired (red/yellow); a set cannot hold
  more than eight stones of one colour.
- Match sheets are prepared by named staff; the preparation
  register and stone valuations are manager-only because a set of
  stones is five figures of granite.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline import commands
from rinkline.dates import format_ts, parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.sheets import sheet_area_m2
from rinkline.store import Record, Store, count, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating

STONE_MIN_GRAMS = 17_240
STONE_MAX_GRAMS = 19_960
SET_STONES = 16
SET_MAX_SPREAD_GRAMS = 500
HANDLE_COLOURS = ("red", "yellow")
PEBBLE_ML_PER_M2 = 40
PEBBLE_MIN_WATER_TENTHS_C = 400
NIPPER_WINDOW_HOURS = 4
SHEET_LENGTH_MM = 45_720
HACK_TO_HOG_MM = 6_401


def pebble_water_ml(area_m2: int) -> int:
    """Exact millilitres of pebble water for a sheet area."""
    if area_m2 < 1:
        raise ValidationError("area_m2 must be at least 1")
    return area_m2 * PEBBLE_ML_PER_M2


def stone_legal(weight_grams: int) -> bool:
    return STONE_MIN_GRAMS <= weight_grams <= STONE_MAX_GRAMS


def set_spread_grams(weights: list[int]) -> int:
    if not weights:
        raise ValidationError("a stone set needs at least one weighed stone")
    return max(weights) - min(weights)


def match_ready(weights: list[int]) -> bool:
    """Sixteen legal stones inside the spread limit, nothing less."""
    return (
        len(weights) == SET_STONES
        and all(stone_legal(w) for w in weights)
        and set_spread_grams(weights) <= SET_MAX_SPREAD_GRAMS
    )


def _validate_stone(store: Store, values: Record) -> None:
    if not stone_legal(int(values["weight_grams"])):
        raise ValidationError(
            f"stone weight must be {STONE_MIN_GRAMS}-{STONE_MAX_GRAMS} grams: "
            f"{values['weight_grams']}"
        )
    if creating(values):
        same_colour = store.count(
            "curling_stones",
            {"set_code": values["set_code"], "handle_colour": values["handle_colour"]},
        )
        if same_colour >= SET_STONES // 2:
            raise ConflictError(
                f"set {values['set_code']} already holds eight {values['handle_colour']} stones"
            )


def _validate_pebble(store: Store, values: Record) -> None:
    sheet = store.get("ice_sheets", int(values["sheet_id"]))
    expected = pebble_water_ml(round(sheet_area_m2(sheet)))
    if int(values["water_ml"]) != expected:
        raise ValidationError(f"water_ml must be the computed {expected} for this sheet")
    if values["purpose"] == "match" and int(values["water_temp_tenths_c"]) < (
        PEBBLE_MIN_WATER_TENTHS_C
    ):
        raise ValidationError("match pebble water must be at least 40.0 C")


def _validate_nipper(store: Store, values: Record) -> None:
    pebble = store.get("curling_pebble_runs", int(values["pebble_run_id"]))
    if int(pebble["sheet_id"]) != int(values["sheet_id"]):
        raise ValidationError("nipper pass and pebble run are on different sheets")
    gap = parse_ts(str(values["nipped_at"])) - parse_ts(str(pebble["pebbled_at"]))
    if gap < timedelta(0) or gap > timedelta(hours=NIPPER_WINDOW_HOURS):
        raise ConflictError(f"nipper pass must follow pebbling within {NIPPER_WINDOW_HOURS} hours")


STONE_SPEC = spec(
    "curling_stones",
    set_code=text(max_length=20),
    stone_number=count(minimum=1, maximum=16),
    handle_colour=text(choices=HANDLE_COLOURS),
    weight_grams=count(minimum=1, maximum=30_000),
    granite=text(choices=("ailsa_craig", "trefor", "other")),
    value_cents=money(default=0),
    status=status("in_use", ("in_use", "repair", "retired")),
    transitions={"in_use": ("repair", "retired"), "repair": ("in_use", "retired")},
    validate=_validate_stone,
)

PEBBLE_SPEC = spec(
    "curling_pebble_runs",
    sheet_id=ref(),
    pebbled_at=stamp(),
    prepared_by=text(),
    purpose=text(choices=("match", "practice", "training")),
    water_ml=count(minimum=1, maximum=1_000_000),
    water_temp_tenths_c=count(minimum=0, maximum=900),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_pebble,
)

NIPPER_SPEC = spec(
    "curling_nipper_passes",
    sheet_id=ref(),
    pebble_run_id=ref(),
    nipped_at=stamp(),
    operator_name=text(),
    duration_seconds=count(minimum=30, maximum=3_600),
    blade_depth_tenths_mm=count(minimum=0, maximum=50),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_nipper,
)

SPECS = {s.table: s for s in (STONE_SPEC, PEBBLE_SPEC, NIPPER_SPEC)}


# -- service layer ---------------------------------------------------
def set_position(store: Store, set_code: str) -> Record:
    """Stone count, spread, and match readiness for one set."""
    stones = [
        row
        for row in store.list("curling_stones", where={"set_code": set_code})
        if row["status"] == "in_use"
    ]
    weights = [int(row["weight_grams"]) for row in stones]
    return {
        "set_code": set_code,
        "stones_in_use": len(stones),
        "red": commands.count_where(stones, "handle_colour", "red"),
        "yellow": commands.count_where(stones, "handle_colour", "yellow"),
        "spread_grams": set_spread_grams(weights) if weights else None,
        "match_ready": match_ready(weights),
        "value_cents": commands.total_cents(stones, "value_cents"),
    }


def prepare_sheet(
    store: Store,
    sheet_id: int,
    pebbled_at: str,
    prepared_by: str,
    purpose: str,
    water_temp_tenths_c: int,
) -> Record:
    """Record a pebble run; water volume computed from sheet area."""
    sheet = store.get("ice_sheets", sheet_id)
    parse_ts(pebbled_at, "pebbled_at")
    area = round(sheet_area_m2(sheet))
    run = store.create(
        "curling_pebble_runs",
        {
            "sheet_id": sheet_id,
            "pebbled_at": pebbled_at,
            "prepared_by": prepared_by,
            "purpose": purpose,
            "water_ml": pebble_water_ml(area),
            "water_temp_tenths_c": water_temp_tenths_c,
        },
    )
    run["sheet_area_m2"] = area
    return run


def curling_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Preparation work over a window (manager)."""
    pebble = store.list_between(
        "curling_pebble_runs",
        "pebbled_at",
        format_ts(start),
        format_ts(end),
        where={"status": "recorded"},
    )
    nips = store.list_between(
        "curling_nipper_passes",
        "nipped_at",
        format_ts(start),
        format_ts(end),
        where={"status": "recorded"},
    )
    return {
        "pebble_runs": len(pebble),
        "match_runs": commands.count_where(pebble, "purpose", "match"),
        "water_ml": commands.total_cents(pebble, "water_ml"),
        "nipper_passes": len(nips),
        "nipper_seconds": commands.total_cents(nips, "duration_seconds"),
        "stones_in_use": store.count("curling_stones", {"status": "in_use"}),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    handle_colours=HANDLE_COLOURS,
    stone_min_grams=STONE_MIN_GRAMS,
    stone_max_grams=STONE_MAX_GRAMS,
    set_stones=SET_STONES,
    set_max_spread_grams=SET_MAX_SPREAD_GRAMS,
    pebble_ml_per_m2=PEBBLE_ML_PER_M2,
    sheet_length_mm=SHEET_LENGTH_MM,
    hack_to_hog_mm=HACK_TO_HOG_MM,
)
list_stones = commands.lister(
    "curling_stones", order="stone_number", filters=("set_code", "handle_colour", "status")
)
add_stone = commands.creator(
    "curling_stones",
    ("set_code", "stone_number", "handle_colour", "weight_grams", "granite", "value_cents"),
)
stone_status = commands.dated_transitioner("curling_stones", "repair")
list_pebble = commands.lister("curling_pebble_runs", order="pebbled_at", filters=("purpose",))
list_nips = commands.lister("curling_nipper_passes", order="nipped_at")


@commands.options("set_code")
def set_show(ctx: commands.Context, args: commands.Args) -> Record:
    """Match readiness of one stone set (manager: valuations)."""
    return set_position(ctx.store, commands.require(args, "set_code"))


@commands.options("sheet_id", "pebbled_at", "prepared_by", "purpose", "water_temp_tenths_c")
def pebble(ctx: commands.Context, args: commands.Args) -> Record:
    """Pebble a sheet; water volume is computed, not typed."""
    return prepare_sheet(
        ctx.store,
        commands.require_int(args, "sheet_id"),
        commands.require(args, "pebbled_at"),
        commands.require(args, "prepared_by"),
        commands.require(args, "purpose"),
        commands.require_int(args, "water_temp_tenths_c"),
    )


@commands.options(
    "sheet_id",
    "pebble_run_id",
    "nipped_at",
    "operator_name",
    "duration_seconds",
    "blade_depth_tenths_mm",
)
def nip(ctx: commands.Context, args: commands.Args) -> Record:
    """Record a nipper pass linked to its pebble run."""
    return ctx.store.create(
        "curling_nipper_passes",
        {
            "sheet_id": commands.require_int(args, "sheet_id"),
            "pebble_run_id": commands.require_int(args, "pebble_run_id"),
            "nipped_at": commands.require(args, "nipped_at"),
            "operator_name": commands.require(args, "operator_name"),
            "duration_seconds": commands.require_int(args, "duration_seconds"),
            "blade_depth_tenths_mm": commands.require_int(args, "blade_depth_tenths_mm"),
        },
    )


@commands.options("area_m2")
def quote(_ctx: commands.Context, args: commands.Args) -> Record:
    area = commands.require_int(args, "area_m2")
    return {"area_m2": area, "pebble_water_ml": pebble_water_ml(area)}


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Curling preparation summary over a window (manager)."""
    start, end = commands.date_window(args)
    return curling_summary(ctx.store, start, end)


COMMANDS = commands.registry(
    "curling",
    ("catalogue", "Stone weights, pebble rate, sheet dimensions.", catalogue),
    ("quote", "Pebble water for a sheet area.", quote),
    ("stones", "Stone register (valuations, manager).", list_stones),
    ("stone-add", "Add a weighed stone to a set (manager).", add_stone),
    ("stone-repair", "Send a stone for repair (manager).", stone_status),
    ("set", "Match readiness of a set (manager).", set_show),
    ("pebble", "Record a pebble run.", pebble),
    ("pebble-runs", "Pebble run register (manager).", list_pebble),
    ("nip", "Record a nipper pass.", nip),
    ("nips", "Nipper pass register (manager).", list_nips),
    ("summary", "Preparation summary over a window (manager).", summary),
)
