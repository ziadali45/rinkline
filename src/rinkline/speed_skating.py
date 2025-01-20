"""Long-track speed skating: transponders, races, and lap splits.

Rules unique to this slice:
- The oval is 400 m. Race distances are the standard long-track
  set, and a race's lap count is derived from its distance, never
  typed: 500 m is two timed laps (the opening partial lap plus one
  full lap), 1000 m three, and so on up to 10000 m at twenty-five.
- A lap split is exact milliseconds. A full lap under 20,000 ms
  (72 km/h sustained) or over 90,000 ms is a timing error, not a
  skate, and is refused at recording time.
- A result exists only when every lap is recorded exactly once;
  the total is the sum of splits, and average speed is reported
  in tenths of a kilometre per hour, computed not typed.
- Pair seeding pairs the fastest personal best with the second
  fastest, and so on; an odd field leaves the slowest skater to
  skate alone rather than inventing a partner.
- Athlete names are sensitive: registers and results need a
  manager, the catalogue and speed quote are viewer-safe.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, ref, spec, stamp, status, text
from rinkline.store_spec import creating

DISTANCES_M = (500, 1_000, 1_500, 3_000, 5_000, 10_000)
OVAL_M = 400
MIN_LAP_MS = 20_000
MAX_LAP_MS = 90_000
TRANSPONDER_KINDS = ("ankle", "helmet")


def laps_for(distance_m: int) -> int:
    """Timed laps for a standard distance on the 400 m oval."""
    if distance_m not in DISTANCES_M:
        raise ValidationError(f"distance_m must be one of {DISTANCES_M}: {distance_m}")
    # The start is offset so the first timed lap is partial; every
    # standard distance therefore takes distance/400 rounded up.
    return -(-distance_m // OVAL_M)


def speed_tenths_kmh(distance_m: int, total_ms: int) -> int:
    """Average speed in tenths of km/h, exact integer arithmetic."""
    if total_ms < 1:
        raise ValidationError("total_ms must be positive to compute speed")
    return distance_m * 36_000 // total_ms


def _validate_transponder(_store: Store, values: Record) -> None:
    if not str(values["athlete_name"]).strip():
        raise ValidationError("athlete_name must not be blank")


def _validate_race(store: Store, values: Record) -> None:
    laps_for(int(values["distance_m"]))
    if creating(values):
        # The 400 m oval is the venue's lap, not the sheet's length:
        # a race needs an open sheet, and lap arithmetic uses OVAL_M.
        store.get_in("ice_sheets", int(values["sheet_id"]), ("active",), "sheet")


def _validate_lap(store: Store, values: Record) -> None:
    if not creating(values):
        return
    race = store.get_in("speed_races", int(values["race_id"]), ("scheduled", "running"), "race")
    store.get_in("transponders", int(values["transponder_id"]), ("active",), "transponder")
    laps = laps_for(int(race["distance_m"]))
    if not 1 <= int(values["lap_number"]) <= laps:
        raise ValidationError(f"lap_number must be 1-{laps} for this race")
    if not MIN_LAP_MS <= int(values["split_ms"]) <= MAX_LAP_MS:
        raise ValidationError(f"split_ms must be {MIN_LAP_MS}-{MAX_LAP_MS} for a {OVAL_M} m lap")
    clash = store.find(
        "lap_times",
        race_id=values["race_id"],
        transponder_id=values["transponder_id"],
        lap_number=values["lap_number"],
        status="recorded",
    )
    if clash is not None:
        raise ConflictError(f"lap {values['lap_number']} is already recorded for this skater")


TRANSPONDER_SPEC = spec(
    "transponders",
    code=text(max_length=20),
    kind=text(choices=TRANSPONDER_KINDS),
    athlete_name=text(),
    battery_pct=count(minimum=0, maximum=100, default=100),
    status=status("active", ("active", "lost", "retired")),
    transitions={"active": ("lost", "retired"), "lost": ("active", "retired")},
    unique=("code",),
    validate=_validate_transponder,
)

RACE_SPEC = spec(
    "speed_races",
    sheet_id=ref(),
    distance_m=count(minimum=500, maximum=10_000),
    starts_at=stamp(),
    status=status("scheduled", ("scheduled", "running", "completed", "cancelled")),
    transitions={
        "scheduled": ("running", "cancelled"),
        "running": ("completed", "cancelled"),
    },
    validate=_validate_race,
)

LAP_SPEC = spec(
    "lap_times",
    race_id=ref(),
    transponder_id=ref(),
    lap_number=count(minimum=1, maximum=25),
    split_ms=count(minimum=1, maximum=600_000),
    recorded_at=stamp(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_lap,
)

SPECS = {s.table: s for s in (TRANSPONDER_SPEC, RACE_SPEC, LAP_SPEC)}


# -- service layer ---------------------------------------------------
def record_lap(
    store: Store,
    race_id: int,
    transponder_id: int,
    lap_number: int,
    split_ms: int,
    recorded_at: str,
) -> Record:
    """Record one split; the first lap moves the race to running."""
    with store.transaction():
        row = store.create(
            "lap_times",
            {
                "race_id": race_id,
                "transponder_id": transponder_id,
                "lap_number": lap_number,
                "split_ms": split_ms,
                "recorded_at": recorded_at,
            },
        )
        race = store.get("speed_races", race_id)
        if race["status"] == "scheduled":
            store.transition("speed_races", race_id, "running")
    return row


def race_result(store: Store, race_id: int, transponder_id: int) -> Record:
    """Total and average speed, only once every lap is present."""
    race = store.get("speed_races", race_id)
    skater = store.get("transponders", transponder_id)
    laps = store.list(
        "lap_times",
        where={"race_id": race_id, "transponder_id": transponder_id, "status": "recorded"},
        order="lap_number",
    )
    expected = laps_for(int(race["distance_m"]))
    if len(laps) != expected:
        raise ConflictError(
            f"result needs {expected} laps, {len(laps)} recorded for {skater['athlete_name']}"
        )
    total_ms = commands.total_cents(laps, "split_ms")
    return {
        "race_id": race_id,
        "athlete_name": skater["athlete_name"],
        "distance_m": race["distance_m"],
        "laps": expected,
        "total_ms": total_ms,
        "fastest_lap_ms": min(int(row["split_ms"]) for row in laps),
        "speed_tenths_kmh": speed_tenths_kmh(int(race["distance_m"]), total_ms),
    }


def personal_best(store: Store, transponder_id: int, distance_m: int) -> Record:
    """Fastest complete result at one distance for one skater."""
    laps_for(distance_m)
    skater = store.get("transponders", transponder_id)
    best: Record | None = None
    for race in store.list("speed_races", where={"distance_m": distance_m}):
        try:
            result = race_result(store, int(race["id"]), transponder_id)
        except ConflictError:
            continue  # incomplete races are not personal bests
        if best is None or int(result["total_ms"]) < int(best["total_ms"]):
            best = result
    if best is None:
        raise ConflictError(f"no complete {distance_m} m result for {skater['athlete_name']}")
    return best


def seed_pairs(store: Store, distance_m: int) -> Record:
    """Pair fastest with second-fastest by personal best at distance."""
    seeded: list[tuple[int, str]] = []
    for skater in store.list("transponders", where={"status": "active"}):
        try:
            best = personal_best(store, int(skater["id"]), distance_m)
        except ConflictError:
            continue
        seeded.append((int(best["total_ms"]), str(skater["athlete_name"])))
    seeded.sort()
    pairs = [
        {"pair": index // 2 + 1, "inner": seeded[index][1], "outer": seeded[index + 1][1]}
        for index in range(0, len(seeded) - 1, 2)
    ]
    alone = seeded[-1][1] if len(seeded) % 2 else None
    return {"distance_m": distance_m, "pairs": pairs, "skating_alone": alone}


def low_battery(store: Store, floor_pct: int) -> list[Record]:
    """Active transponders at or under an explicit battery floor."""
    if not 0 <= floor_pct <= 100:
        raise ValidationError(f"floor_pct must be 0-100: {floor_pct}")
    return [
        row
        for row in store.list("transponders", where={"status": "active"}, order="code")
        if int(row["battery_pct"]) <= floor_pct
    ]


def speed_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Races and laps over a window (manager)."""
    races = store.between("speed_races", "starts_at", start, end)
    laps = store.between("lap_times", "recorded_at", start, end, where={"status": "recorded"})
    return {
        "races": len(races),
        "completed": commands.count_where(races, "status", "completed"),
        "laps_recorded": len(laps),
        "transponders_active": store.count("transponders", {"status": "active"}),
        "transponders_lost": store.count("transponders", {"status": "lost"}),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    distances_m=list(DISTANCES_M),
    oval_m=OVAL_M,
    lap_ms=[MIN_LAP_MS, MAX_LAP_MS],
    transponder_kinds=TRANSPONDER_KINDS,
)
list_transponders = commands.lister("transponders", order="code", filters=("kind", "status"))
add_transponder = commands.creator("transponders", ("code", "kind", "athlete_name", "battery_pct"))
list_races = commands.lister("speed_races", order="starts_at", filters=("status",))
add_race = commands.creator("speed_races", ("sheet_id", "distance_m", "starts_at"))
list_laps = commands.lister(
    "lap_times", order="lap_number", filters=("status",), int_filters=("race_id", "transponder_id")
)
lap = commands.delegate(
    record_lap,
    "race_id:int",
    "transponder_id:int",
    "lap_number:int",
    "split_ms:int",
    "recorded_at:datestr",
)
result = commands.delegate(race_result, "race_id:int", "transponder_id:int")
best = commands.delegate(personal_best, "transponder_id:int", "distance_m:int")
pairs = commands.delegate(seed_pairs, "distance_m:int")
battery = commands.delegate(low_battery, "floor_pct:int")
summary = commands.delegate(speed_summary, "window")


def quote_result(distance_m: int, total_ms: int) -> Record:
    """Laps and average speed for a hypothetical total (viewer)."""
    return {
        "distance_m": distance_m,
        "laps": laps_for(distance_m),
        "total_ms": total_ms,
        "speed_tenths_kmh": speed_tenths_kmh(distance_m, total_ms),
    }


quote = commands.calculator(quote_result, "distance_m:int", "total_ms:int")


COMMANDS = commands.registry(
    "speedskating",
    ("catalogue", "Distances, oval, and lap bands.", catalogue),
    ("quote", "Laps and average speed for a total.", quote),
    ("transponders", "Transponder register (manager).", list_transponders),
    ("transponder-add", "Register a transponder (manager).", add_transponder),
    ("races", "Race register (manager).", list_races),
    ("race-add", "Schedule a race (operator).", add_race),
    ("lap", "Record a lap split (operator).", lap),
    ("laps", "Lap register (manager).", list_laps),
    ("result", "Complete race result (manager).", result),
    ("best", "Personal best at a distance (manager).", best),
    ("pairs", "Seeded pairs by personal best (manager).", pairs),
    ("battery", "Low-battery transponders (operator).", battery),
    ("summary", "Speed skating summary over a window (manager).", summary),
)
