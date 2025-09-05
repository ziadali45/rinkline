"""Service layer for radon: specs, pure rules, domain logic.

Split from ``radon`` so the declarative and transactional
half reads separately from the CLI wiring; ``radon``
re-exports these names for existing callers.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from rinkline.dates import format_ts, parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, flag, money, ref, spec, stamp, status, text
from rinkline.store_spec import SERVICE_TRANSITIONS, creating, recorded_spec, specs_of
from rinkline.units import bq_from_decimal as bq_from_decimal

DETECTOR_KINDS = ("track_etch", "electronic", "charcoal")
REMEDIATION_KINDS = ("sump", "ventilation", "membrane", "sealing", "fan")
ACTION_LEVEL_BQ = 300
TARGET_LEVEL_BQ = 100
MIN_MEASUREMENT_DAYS = 90
DETECTOR_CALIBRATION_DAYS = 365
RETEST_DAYS = 90
ROOM_KINDS = ("office", "changing", "plant", "cafe", "creche", "store")


def band_for(becquerels: int) -> str:
    """Action band for a reading: target, watch, or act."""
    if becquerels < 0:
        raise ValidationError("becquerels must not be negative")
    if becquerels >= ACTION_LEVEL_BQ:
        return "act"
    return "watch" if becquerels >= TARGET_LEVEL_BQ else "target"


def dose_basis_points(becquerels: int, hours_per_week: int) -> int:
    """Exposure share of the action level at stated occupancy.

    A room at the action level occupied forty hours a week is
    the reference dose; the figure scales linearly in exact
    basis points so part-time rooms rank honestly.
    """
    if becquerels < 0:
        raise ValidationError("becquerels must not be negative")
    if not 0 <= hours_per_week <= 168:
        raise ValidationError("hours_per_week must be 0-168")
    return becquerels * hours_per_week * 10_000 // (ACTION_LEVEL_BQ * 40)


def measurement_valid(placed_at: str, collected_at: str) -> bool:
    """A long-term measurement runs at least the stated days."""
    placed = parse_ts(placed_at, "placed_at")
    collected = parse_ts(collected_at, "collected_at")
    return collected - placed >= timedelta(days=MIN_MEASUREMENT_DAYS)


def retest_due_at(remediated_at: str) -> str:
    """Retest date after remediation, exact days after the work."""
    return format_ts(parse_ts(remediated_at, "remediated_at") + timedelta(days=RETEST_DAYS))


def _detector(store: Store, detector_id: int) -> Record:
    return store.get("radon_detectors", detector_id)


def _check_detector(_store: Store, values: Record) -> None:
    parse_ts(str(values["calibrated_at"]), "calibrated_at")


def _check_placement(store: Store, values: Record) -> None:
    detector = _detector(store, int(values["detector_id"]))
    placed = parse_ts(str(values["placed_at"]), "placed_at")
    collected = parse_ts(str(values["collected_at"]), "collected_at")
    require_order(placed, collected, "radon measurement")
    if not measurement_valid(str(values["placed_at"]), str(values["collected_at"])):
        raise ValidationError(
            f"a radon measurement runs at least {MIN_MEASUREMENT_DAYS} days; "
            "a weekend reading is weather, not exposure"
        )
    calibrated = parse_ts(str(detector["calibrated_at"]))
    if placed > calibrated + timedelta(days=DETECTOR_CALIBRATION_DAYS):
        raise ValidationError(f"detector {detector['code']!r} calibration lapsed before placement")
    if creating(values) and detector["status"] != "in_service":
        raise ConflictError(f"detector {detector['code']!r} is {detector['status']}")


def _check_reading(store: Store, values: Record) -> None:
    placement = store.get("radon_placements", int(values["placement_id"]))
    expected_band = band_for(int(values["becquerels"]))
    if values["band"] != expected_band:
        raise ValidationError(f"band must be the computed {expected_band!r}")
    expected_act = 1 if expected_band == "act" else 0
    if int(values["action_required"]) != expected_act:
        raise ValidationError(f"action_required must be the computed {expected_act}")
    if parse_ts(str(values["read_at"])) < parse_ts(str(placement["collected_at"])):
        raise ValidationError("read_at cannot precede collection of the detector")


def _check_remediation(store: Store, values: Record) -> None:
    reading = store.get("radon_readings", int(values["reading_id"]))
    if not creating(values):
        return
    if not int(reading["action_required"]):
        raise ConflictError("remediation follows a reading at the action level")
    if parse_ts(str(values["remediated_at"])) < parse_ts(str(reading["read_at"])):
        raise ValidationError("remediated_at cannot precede the reading it answers")
    live = store.count("radon_remediations", {"reading_id": reading["id"], "status": "recorded"})
    if live:
        raise ConflictError(f"reading #{reading['id']} already has remediation recorded")


DETECTOR_SPEC = spec(
    "radon_detectors",
    code=text(max_length=40),
    kind=text(choices=DETECTOR_KINDS),
    calibrated_at=stamp(),
    status=status("in_service", ("in_service", "out_of_service", "retired")),
    unique=("code",),
    transitions=SERVICE_TRANSITIONS,
    validate=_check_detector,
)

PLACEMENT_SPEC = recorded_spec(
    "radon_placements",
    detector_id=ref(),
    room_label=text(max_length=80),
    room_kind=text(choices=ROOM_KINDS),
    placed_at=stamp(),
    collected_at=stamp(),
    placed_by=text(),
    validate=_check_placement,
)

READING_SPEC = recorded_spec(
    "radon_readings",
    placement_id=ref(),
    read_at=stamp(),
    becquerels=count(maximum=100_000),
    band=text(choices=("target", "watch", "act")),
    action_required=flag(),
    lab_name=text(),
    validate=_check_reading,
)

REMEDIATION_SPEC = recorded_spec(
    "radon_remediations",
    reading_id=ref(),
    kind=text(choices=REMEDIATION_KINDS),
    remediated_at=stamp(),
    contractor_name=text(),
    cost_cents=money(),
    validate=_check_remediation,
)

SPECS = specs_of(DETECTOR_SPEC, PLACEMENT_SPEC, READING_SPEC, REMEDIATION_SPEC)


def record_reading(
    store: Store, placement_id: int, read_at: str, becquerels: int, lab_name: str
) -> Record:
    """Record a lab reading; band and action verdict are computed."""
    band = band_for(becquerels)
    row = store.add(
        "radon_readings",
        placement_id=placement_id,
        read_at=read_at,
        becquerels=becquerels,
        band=band,
        action_required=1 if band == "act" else 0,
        lab_name=lab_name,
    )
    placement = store.get("radon_placements", placement_id)
    row["room_label"] = placement["room_label"]
    return row


def record_remediation(
    store: Store,
    reading_id: int,
    kind: str,
    remediated_at: str,
    contractor_name: str,
    cost_cents: int,
) -> Record:
    """Remediate an action-level room; the retest date is stated."""
    row = store.add(
        "radon_remediations",
        reading_id=reading_id,
        kind=kind,
        remediated_at=remediated_at,
        contractor_name=contractor_name,
        cost_cents=cost_cents,
    )
    row["retest_due_at"] = retest_due_at(remediated_at)
    return row


def action_rooms(store: Store) -> list[Record]:
    """Rooms whose latest reading is at the action level, in SQL.

    The latest reading per placement is picked by a window
    function in the store; only action-band rows are enriched
    with their room here.
    """
    latest = store.latest_by(
        "radon_readings", "placement_id", "read_at", where={"status": "recorded"}
    )
    rows: list[Record] = []
    for placement_id, reading in latest.items():
        if not int(reading["action_required"]):
            continue
        placement = store.get("radon_placements", int(placement_id))
        rows.append(
            {
                "room_label": placement["room_label"],
                "room_kind": placement["room_kind"],
                "becquerels": reading["becquerels"],
                "read_at": reading["read_at"],
                "reading_id": reading["id"],
            }
        )
    return sorted(rows, key=lambda row: -int(row["becquerels"]))


def retest_due_list(store: Store, at: datetime) -> list[Record]:
    """Remediations whose retest date has passed at an explicit date."""
    rows: list[Record] = []
    for work in store.list(
        "radon_remediations", where={"status": "recorded"}, order="remediated_at"
    ):
        due = retest_due_at(str(work["remediated_at"]))
        if parse_ts(due) < at:
            rows.append(
                {
                    "reading_id": work["reading_id"],
                    "kind": work["kind"],
                    "remediated_at": work["remediated_at"],
                    "retest_due_at": due,
                    "days_overdue": (at - parse_ts(due)).days,
                }
            )
    return rows


def room_position(store: Store, room_label: str) -> Record:
    """Placements, readings, and worst band for one named room."""
    placements = store.list_lower("radon_placements", "room_label", room_label, order="placed_at")
    placement_ids = tuple(int(row["id"]) for row in placements)
    readings = (
        store.list(
            "radon_readings",
            where={"placement_id": placement_ids, "status": "recorded"},
            order="read_at",
        )
        if placement_ids
        else []
    )
    worst = max((int(row["becquerels"]) for row in readings), default=0)
    latest = readings[-1] if readings else None
    return {
        "room_label": room_label,
        "placements": len(placements),
        "readings": len(readings),
        "worst_becquerels": worst,
        "worst_band": band_for(worst) if readings else None,
        "latest_becquerels": latest["becquerels"] if latest else None,
        "latest_band": latest["band"] if latest else None,
        "action_required": bool(latest and int(latest["action_required"])),
    }


def radon_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Placements, readings by band, and remediation cost in a window."""
    window = store.window(start, end)
    return {
        "placements": window.count("radon_placements", "placed_at", status="recorded"),
        "readings": window.count("radon_readings", "read_at", status="recorded"),
        "readings_by_band": window.groups(
            "radon_readings", "band", ("target", "watch", "act"), "read_at"
        ),
        "action_required": window.count(
            "radon_readings", "read_at", status="recorded", action_required=1
        ),
        "remediations": window.count("radon_remediations", "remediated_at", status="recorded"),
        "remediation_cents": window.total(
            "radon_remediations", "cost_cents", "remediated_at", status="recorded"
        ),
        "detectors_in_service": store.count("radon_detectors", {"status": "in_service"}),
    }


def quote_exposure(becquerels: int, hours_per_week: int) -> Record:
    """Band and dose share for a reading and occupancy (viewer-safe)."""
    return {
        "becquerels": becquerels,
        "band": band_for(becquerels),
        "dose_basis_points": dose_basis_points(becquerels, hours_per_week),
        "action_level_bq": ACTION_LEVEL_BQ,
    }
