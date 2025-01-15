"""Ice dance: partners, pattern dances, and judged tests.

Rules unique to this slice:
- A pairing is one lead and one follow whose test levels are at
  most one apart; a gold dancer may not be paired with a
  preliminary dancer and call it a test partnership. Height is
  exact centimetres and the pair may differ by at most 30 cm,
  because lifts and holds are choreographed around that gap.
- Pattern dances carry their real tempo in beats per minute and
  the beats in one pattern. The time for a stated number of
  pattern repeats is computed in exact tenths of a second, never
  typed, so a session plan cannot quietly shrink a dance.
- A test is judged in tenths of a mark per judge, sixty tenths
  being a perfect mark. The pass score is basis points of the
  marks available, computed from the totals; 6,000 bps passes.
  A pass at the pair's own level promotes both partners one
  level, capped at gold, in the same transaction as the test.
- Skater names are sensitive: registers, pairings, and positions
  need a manager. The catalogue and duration quote are public.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, ref, spec, stamp, status, text
from rinkline.store_spec import creating

LEVELS = (
    "preliminary",
    "pre_bronze",
    "bronze",
    "pre_silver",
    "silver",
    "pre_gold",
    "gold",
)
ROLES = ("lead", "follow")
MAX_LEVEL_GAP = 1
MAX_HEIGHT_GAP_CM = 30
PERFECT_MARK_TENTHS = 60
PASS_BPS = 6_000

# dance -> (level, tempo beats per minute, beats in one pattern)
DANCES: dict[str, tuple[str, int, int]] = {
    "dutch_waltz": ("preliminary", 138, 48),
    "canasta_tango": ("preliminary", 104, 28),
    "rhythm_blues": ("preliminary", 88, 32),
    "fiesta_tango": ("pre_bronze", 108, 32),
    "cha_cha": ("pre_bronze", 100, 32),
    "willow_waltz": ("bronze", 138, 48),
    "ten_fox": ("bronze", 100, 32),
    "european_waltz": ("pre_silver", 135, 36),
    "fourteenstep": ("pre_silver", 112, 28),
    "american_waltz": ("silver", 99, 36),
    "tango": ("silver", 100, 32),
    "kilian": ("pre_gold", 116, 28),
    "paso_doble": ("pre_gold", 112, 28),
    "viennese_waltz": ("gold", 138, 36),
    "quickstep": ("gold", 112, 32),
    "argentine_tango": ("gold", 96, 32),
}
DANCE_NAMES = tuple(DANCES)


def level_index(level: str) -> int:
    try:
        return LEVELS.index(level)
    except ValueError:
        raise ValidationError(f"unknown dance level {level!r}") from None


def dance_seconds_tenths(dance: str, repeats: int) -> int:
    """Exact tenths of a second for pattern repeats at tempo."""
    try:
        _level, tempo_bpm, pattern_beats = DANCES[dance]
    except KeyError:
        raise ValidationError(f"unknown pattern dance {dance!r}") from None
    if repeats < 1:
        raise ValidationError("repeats must be at least 1")
    return repeats * pattern_beats * 600 // tempo_bpm


def pass_bps(total_marks_tenths: int, judge_count: int) -> int:
    """Score in basis points of the marks the panel could give."""
    if judge_count < 1:
        raise ValidationError("a test needs at least one judge")
    available = judge_count * PERFECT_MARK_TENTHS
    if not 0 <= total_marks_tenths <= available:
        raise ValidationError(f"total_marks_tenths must be 0-{available} for {judge_count} judges")
    return total_marks_tenths * 10_000 // available


def _pairing_facts(store: Store, lead_id: int, follow_id: int) -> tuple[Record, Record]:
    lead = store.get_in("dance_partners", lead_id, ("active",), "lead partner")
    follow = store.get_in("dance_partners", follow_id, ("active",), "follow partner")
    if lead["role"] != "lead":
        raise ConflictError(f"partner #{lead_id} is registered as a {lead['role']}")
    if follow["role"] != "follow":
        raise ConflictError(f"partner #{follow_id} is registered as a {follow['role']}")
    gap = abs(level_index(str(lead["level"])) - level_index(str(follow["level"])))
    if gap > MAX_LEVEL_GAP:
        raise ConflictError(
            f"levels {lead['level']} and {follow['level']} are {gap} apart; "
            f"a test pairing allows {MAX_LEVEL_GAP}"
        )
    height_gap = abs(int(lead["height_cm"]) - int(follow["height_cm"]))
    if height_gap > MAX_HEIGHT_GAP_CM:
        raise ConflictError(
            f"height gap {height_gap} cm passes the {MAX_HEIGHT_GAP_CM} cm pairing limit"
        )
    return lead, follow


def _validate_partner(_store: Store, values: Record) -> None:
    if not str(values["skater_name"]).strip():
        raise ValidationError("skater_name must not be blank")


def _validate_pairing(store: Store, values: Record) -> None:
    if creating(values):
        _pairing_facts(store, int(values["lead_id"]), int(values["follow_id"]))


def _validate_test(store: Store, values: Record) -> None:
    if not creating(values):
        return
    pairing = store.get_in("dance_pairings", int(values["pairing_id"]), ("active",), "pairing")
    if parse_ts(str(values["tested_at"])) < parse_ts(str(pairing["paired_at"])):
        raise ValidationError("tested_at cannot precede paired_at")
    expected = pass_bps(int(values["total_marks_tenths"]), int(values["judge_count"]))
    if int(values["pass_bps"]) != expected:
        raise ValidationError(f"pass_bps must be the computed {expected}")


PARTNER_SPEC = spec(
    "dance_partners",
    skater_name=text(),
    role=text(choices=ROLES),
    level=text(choices=LEVELS),
    height_cm=count(minimum=100, maximum=220),
    status=status("active", ("active", "paused", "retired")),
    transitions={"active": ("paused", "retired"), "paused": ("active", "retired")},
    validate=_validate_partner,
)

PAIRING_SPEC = spec(
    "dance_pairings",
    lead_id=ref(),
    follow_id=ref(),
    dance=text(choices=DANCE_NAMES),
    paired_at=stamp(),
    status=status("active", ("active", "ended")),
    transitions={"active": ("ended",)},
    validate=_validate_pairing,
)

TEST_SPEC = spec(
    "dance_tests",
    pairing_id=ref(),
    dance=text(choices=DANCE_NAMES),
    tested_at=stamp(),
    judge_count=count(minimum=1, maximum=9),
    total_marks_tenths=count(minimum=0, maximum=540),
    pass_bps=count(minimum=0, maximum=10_000, default=0),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
    validate=_validate_test,
)

SPECS = {s.table: s for s in (PARTNER_SPEC, PAIRING_SPEC, TEST_SPEC)}


# -- service layer ---------------------------------------------------
def pair_partners(store: Store, lead_id: int, follow_id: int, dance: str, paired_at: str) -> Record:
    """Pair a lead and follow; level and height gaps are stated."""
    parse_ts(paired_at, "paired_at")
    lead, follow = _pairing_facts(store, lead_id, follow_id)
    row = store.create(
        "dance_pairings",
        {"lead_id": lead_id, "follow_id": follow_id, "dance": dance, "paired_at": paired_at},
    )
    row["level_gap"] = abs(level_index(str(lead["level"])) - level_index(str(follow["level"])))
    row["height_gap_cm"] = abs(int(lead["height_cm"]) - int(follow["height_cm"]))
    row["dance_level"] = DANCES[dance][0]
    return row


def record_test(
    store: Store,
    pairing_id: int,
    dance: str,
    tested_at: str,
    judge_count: int,
    total_marks_tenths: int,
) -> Record:
    """Record a judged test; a pass at level promotes both partners."""
    parse_ts(tested_at, "tested_at")
    score = pass_bps(total_marks_tenths, judge_count)
    dance_level = DANCES[dance][0] if dance in DANCES else ""
    if not dance_level:
        raise ValidationError(f"unknown pattern dance {dance!r}")
    with store.transaction():
        row = store.create(
            "dance_tests",
            {
                "pairing_id": pairing_id,
                "dance": dance,
                "tested_at": tested_at,
                "judge_count": judge_count,
                "total_marks_tenths": total_marks_tenths,
                "pass_bps": score,
            },
        )
        promoted: list[str] = []
        if score >= PASS_BPS:
            pairing = store.get("dance_pairings", pairing_id)
            for partner_id in (int(pairing["lead_id"]), int(pairing["follow_id"])):
                partner = store.get("dance_partners", partner_id)
                index = level_index(str(partner["level"]))
                if str(partner["level"]) == dance_level and index < len(LEVELS) - 1:
                    store.update("dance_partners", partner_id, {"level": LEVELS[index + 1]})
                    promoted.append(str(partner["skater_name"]))
    row["verdict"] = "pass" if score >= PASS_BPS else "retry"
    row["promoted"] = promoted
    return row


def partner_position(store: Store, skater_name: str) -> Record:
    """Pairings and test record for one named skater (manager)."""
    partners = store.list("dance_partners", where={"skater_name": skater_name})
    if not partners:
        raise ConflictError(f"no dance partner named {skater_name!r}")
    partner = partners[0]
    pairings = [
        row
        for row in store.list("dance_pairings")
        if partner["id"] in (row["lead_id"], row["follow_id"])
    ]
    pairing_ids = {int(row["id"]) for row in pairings}
    tests = [
        row
        for row in store.list("dance_tests", where={"status": "recorded"})
        if int(row["pairing_id"]) in pairing_ids
    ]
    return {
        "skater_name": skater_name,
        "role": partner["role"],
        "level": partner["level"],
        "pairings": len(pairings),
        "active_pairings": commands.count_where(pairings, "status", "active"),
        "tests": len(tests),
        "tests_passed": sum(1 for row in tests if int(row["pass_bps"]) >= PASS_BPS),
        "best_pass_bps": max((int(row["pass_bps"]) for row in tests), default=0),
    }


def unpaired_partners(store: Store, role: str) -> list[Record]:
    """Active partners of one role with no active pairing."""
    if role not in ROLES:
        raise ValidationError(f"role must be one of {ROLES}: {role!r}")
    busy: set[int] = set()
    for pairing in store.list("dance_pairings", where={"status": "active"}):
        busy.add(int(pairing["lead_id"]))
        busy.add(int(pairing["follow_id"]))
    return [
        row
        for row in store.list(
            "dance_partners", where={"role": role, "status": "active"}, order="skater_name"
        )
        if int(row["id"]) not in busy
    ]


def dance_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Pairings, tests, and pass rate over a window (manager)."""
    pairings = store.between("dance_pairings", "paired_at", start, end)
    tests = store.between("dance_tests", "tested_at", start, end, where={"status": "recorded"})
    passed = sum(1 for row in tests if int(row["pass_bps"]) >= PASS_BPS)
    return {
        "pairings": len(pairings),
        "tests": len(tests),
        "tests_passed": passed,
        "pass_rate_bps": passed * 10_000 // len(tests) if tests else 0,
        "by_dance": commands.counts_by(tests, "dance", DANCE_NAMES),
        "partners_active": store.count("dance_partners", {"status": "active"}),
    }


def quote_duration(dance: str, repeats: int) -> Record:
    """Pattern duration and tempo for a dance (viewer)."""
    seconds_tenths = dance_seconds_tenths(dance, repeats)
    level, tempo_bpm, pattern_beats = DANCES[dance]
    return {
        "dance": dance,
        "level": level,
        "tempo_bpm": tempo_bpm,
        "pattern_beats": pattern_beats,
        "repeats": repeats,
        "seconds_tenths": seconds_tenths,
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    levels=LEVELS,
    roles=ROLES,
    dances={name: facts[0] for name, facts in DANCES.items()},
    pass_bps=PASS_BPS,
    max_level_gap=MAX_LEVEL_GAP,
    max_height_gap_cm=MAX_HEIGHT_GAP_CM,
)
quote = commands.calculator(quote_duration, "dance", "repeats:int")
list_partners = commands.lister(
    "dance_partners", order="skater_name", filters=("role", "level", "status")
)
add_partner = commands.creator("dance_partners", ("skater_name", "role", "level", "height_cm"))
pair = commands.delegate(
    pair_partners, "lead_id:int", "follow_id:int", "dance", "paired_at:datestr"
)
list_pairings = commands.lister("dance_pairings", order="paired_at", filters=("dance", "status"))
end_pairing = commands.transitioner("dance_pairings", "ended")
test = commands.delegate(
    record_test,
    "pairing_id:int",
    "dance",
    "tested_at:datestr",
    "judge_count:int",
    "total_marks_tenths:int",
)
list_tests = commands.lister(
    "dance_tests", order="tested_at", filters=("dance", "status"), int_filters=("pairing_id",)
)
position = commands.delegate(partner_position, "skater_name")
unpaired = commands.delegate(unpaired_partners, "role")
summary = commands.delegate(dance_summary, "window")

COMMANDS = commands.registry(
    "icedance",
    ("catalogue", "Levels, dances, and pass mark.", catalogue),
    ("quote", "Pattern duration at tempo.", quote),
    ("partners", "Partner register (manager).", list_partners),
    ("partner-add", "Register a partner (manager).", add_partner),
    ("pair", "Pair a lead and follow (operator).", pair),
    ("pairings", "Pairing register (manager).", list_pairings),
    ("end", "End a pairing (manager).", end_pairing),
    ("test", "Record a judged test (operator).", test),
    ("tests", "Test register (manager).", list_tests),
    ("position", "Skater dance position (manager).", position),
    ("unpaired", "Partners awaiting a pairing (manager).", unpaired),
    ("summary", "Ice dance summary over a window (manager).", summary),
)
