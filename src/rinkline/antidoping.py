"""Doping control: chaperones, sample kits, and chain of custody.

Rules unique to this slice:
- The register holds sample codes, never athlete names. A code is
  the number on the sealed kit; who it came from lives with the
  testing authority, not in a rink database a desk operator can
  browse. Every command past the catalogue is manager-only for
  exactly that reason, and the summary reports counts and times,
  never a code beside a name because there is no name to report.
- A chaperone notifies an athlete at a stated time and the sample
  is sealed at a stated time; the gap is computed in exact
  minutes. A gap past sixty minutes is flagged in the record,
  because an unobserved hour is where a sample stops being
  evidence. A sealed time before notification is refused.
- Kits are counted stock with seal numbers: a kit issued to a
  session cannot be issued again, a broken seal voids the kit
  with the reason named, and a sealed sample leaves only with a
  courier, a seal number matching the kit, and a handover time.
  A handover whose seal number differs from the kit's is refused
  inside the transaction, not reconciled later.
- The control station is checked before a session: private room,
  sealed drinks, and forms present. A failed check closes the
  station for sessions that day until a passing check is recorded,
  the same discipline as the physio room.
- Only the catalogue is viewer-safe. Sessions, kits, samples,
  handovers, and the summary need a manager.
"""

from __future__ import annotations

from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, flag, ref, spec, stamp, status, text

SAMPLE_KINDS = ("urine", "blood", "dried_blood_spot")
VOID_REASONS = ("seal_broken", "kit_damaged", "insufficient_volume", "athlete_unavailable")
MAX_OBSERVED_GAP_MINUTES = 60
KIT_CODE_MAX_LENGTH = 30


def observed_gap_minutes(notified_at: str, sealed_at: str) -> int:
    """Exact minutes from notification to sealing, never negative."""
    gap = int(
        (parse_ts(sealed_at, "sealed_at") - parse_ts(notified_at, "notified_at")).total_seconds()
        // 60
    )
    if gap < 0:
        raise ValidationError("sealed_at is before notification")
    return gap


def _validate_sample(_store: Store, values: Record) -> None:
    gap = observed_gap_minutes(str(values["notified_at"]), str(values["sealed_at"]))
    if int(values["gap_minutes"]) != gap:
        raise ValidationError(f"gap_minutes must be the computed {gap}")


SESSION_SPEC = spec(
    "doping_sessions",
    event_label=text(max_length=80),
    authority=text(max_length=80),
    starts_at=stamp(),
    chaperone_name=text(max_length=80),
    status=status("open", ("open", "closed", "cancelled")),
    transitions={"open": ("closed", "cancelled")},
)

KIT_SPEC = spec(
    "sample_kits",
    kit_code=text(max_length=KIT_CODE_MAX_LENGTH),
    seal_number=text(max_length=KIT_CODE_MAX_LENGTH),
    kind=text(choices=SAMPLE_KINDS),
    received_at=stamp(),
    status=status("in_stock", ("in_stock", "issued", "sealed", "void")),
    unique=("kit_code",),
    transitions={"in_stock": ("issued", "void"), "issued": ("sealed", "void")},
)

SAMPLE_SPEC = spec(
    "doping_samples",
    session_id=ref(),
    kit_id=ref(),
    sample_code=text(max_length=KIT_CODE_MAX_LENGTH),
    notified_at=stamp(),
    sealed_at=stamp(),
    gap_minutes=count(maximum=10_000),
    status=status("sealed", ("sealed", "handed_over", "void")),
    unique=("sample_code",),
    transitions={"sealed": ("handed_over", "void")},
    validate=_validate_sample,
)

HANDOVER_SPEC = spec(
    "sample_handovers",
    sample_id=ref(),
    courier_name=text(max_length=80),
    seal_number=text(max_length=KIT_CODE_MAX_LENGTH),
    handed_over_at=stamp(),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

STATION_CHECK_SPEC = spec(
    "doping_station_checks",
    checked_at=stamp(),
    private_room_ok=flag(),
    sealed_drinks_ok=flag(),
    forms_ok=flag(),
    passed=flag(),
    checker_name=text(max_length=80),
    status=status("recorded", ("recorded", "void")),
    transitions={"recorded": ("void",)},
)

SPECS = {
    s.table: s for s in (SESSION_SPEC, KIT_SPEC, SAMPLE_SPEC, HANDOVER_SPEC, STATION_CHECK_SPEC)
}


# -- service layer ---------------------------------------------------
def record_station_check(
    store: Store,
    checked_at: str,
    private_room_ok: bool,
    sealed_drinks_ok: bool,
    forms_ok: bool,
    checker_name: str,
) -> Record:
    """Check the station; the verdict is all three, never two."""
    parse_ts(checked_at, "checked_at")
    passed = private_room_ok and sealed_drinks_ok and forms_ok
    entry = store.create(
        "doping_station_checks",
        {
            "checked_at": checked_at,
            "private_room_ok": 1 if private_room_ok else 0,
            "sealed_drinks_ok": 1 if sealed_drinks_ok else 0,
            "forms_ok": 1 if forms_ok else 0,
            "passed": 1 if passed else 0,
            "checker_name": checker_name,
        },
    )
    entry["station_open"] = passed
    return entry


def open_session(
    store: Store, event_label: str, authority: str, starts_at: str, chaperone_name: str
) -> Record:
    """Open a session only on a day the station passed its check."""
    starts = parse_ts(starts_at, "starts_at")
    checks = [
        row
        for row in store.list(
            "doping_station_checks", where={"status": "recorded"}, order="checked_at"
        )
        if parse_ts(str(row["checked_at"])).date() == starts.date()
        and parse_ts(str(row["checked_at"])) <= starts
    ]
    if not checks:
        raise ConflictError("no station check recorded before this session")
    if not int(checks[-1]["passed"]):
        raise ConflictError("the station failed its check today and is closed")
    return store.create(
        "doping_sessions",
        {
            "event_label": event_label,
            "authority": authority,
            "starts_at": starts_at,
            "chaperone_name": chaperone_name,
        },
    )


def issue_kit(store: Store, kit_id: int, issued_at: str) -> Record:
    """Issue one kit from stock; an issued kit never reissues."""
    parse_ts(issued_at, "issued_at")
    kit = store.get("sample_kits", kit_id)
    if kit["status"] != "in_stock":
        raise ConflictError(f"kit {kit['kit_code']} is {kit['status']}")
    entry = store.transition("sample_kits", kit_id, "issued")
    entry["issued_at"] = issued_at
    return entry


def seal_sample(
    store: Store,
    session_id: int,
    kit_id: int,
    sample_code: str,
    notified_at: str,
    sealed_at: str,
) -> Record:
    """Seal a sample against an issued kit, gap computed exactly."""
    gap = observed_gap_minutes(notified_at, sealed_at)
    with store.transaction():
        session = store.get("doping_sessions", session_id)
        if session["status"] != "open":
            raise ConflictError(f"session #{session_id} is {session['status']}")
        kit = store.get("sample_kits", kit_id)
        if kit["status"] != "issued":
            raise ConflictError(f"kit {kit['kit_code']} is {kit['status']}, not issued")
        entry = store.create(
            "doping_samples",
            {
                "session_id": session_id,
                "kit_id": kit_id,
                "sample_code": sample_code,
                "notified_at": notified_at,
                "sealed_at": sealed_at,
                "gap_minutes": gap,
            },
        )
        store.transition("sample_kits", kit_id, "sealed")
    entry["gap_flagged"] = gap > MAX_OBSERVED_GAP_MINUTES
    entry["seal_number"] = kit["seal_number"]
    return entry


def void_kit(store: Store, kit_id: int, reason: str, voided_at: str) -> Record:
    """Void a kit with the reason named; sealed kits cannot void."""
    if reason not in VOID_REASONS:
        raise ValidationError(f"reason must be one of {VOID_REASONS}: {reason!r}")
    parse_ts(voided_at, "voided_at")
    kit = store.get("sample_kits", kit_id)
    if kit["status"] == "sealed":
        raise ConflictError(f"kit {kit['kit_code']} is sealed; the sample stands")
    entry = store.transition("sample_kits", kit_id, "void")
    entry["void_reason"] = reason
    entry["voided_at"] = voided_at
    return entry


def hand_over(
    store: Store, sample_id: int, courier_name: str, seal_number: str, handed_over_at: str
) -> Record:
    """Hand a sealed sample to a courier, seal number matching."""
    parse_ts(handed_over_at, "handed_over_at")
    with store.transaction():
        sample = store.get("doping_samples", sample_id)
        if sample["status"] != "sealed":
            raise ConflictError(f"sample {sample['sample_code']} is {sample['status']}")
        kit = store.get("sample_kits", int(sample["kit_id"]))
        if seal_number != kit["seal_number"]:
            raise ConflictError(f"seal {seal_number} does not match kit seal {kit['seal_number']}")
        if parse_ts(handed_over_at) < parse_ts(str(sample["sealed_at"])):
            raise ValidationError("handed_over_at is before the sample was sealed")
        entry = store.create(
            "sample_handovers",
            {
                "sample_id": sample_id,
                "courier_name": courier_name,
                "seal_number": seal_number,
                "handed_over_at": handed_over_at,
            },
        )
        store.transition("doping_samples", sample_id, "handed_over")
    entry["sample_code"] = sample["sample_code"]
    return entry


def antidoping_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Sessions, samples, gaps, kits, and handovers, counts only."""
    samples = store.between("doping_samples", "sealed_at", start, end)
    return {
        "sessions": store.count_between("doping_sessions", "starts_at", start, end),
        "samples_sealed": len(samples),
        "gaps_flagged": sum(
            1 for row in samples if int(row["gap_minutes"]) > MAX_OBSERVED_GAP_MINUTES
        ),
        "gap_minutes_total": store.sum_between(
            "doping_samples", "gap_minutes", "sealed_at", start, end
        ),
        "handovers": store.count_between("sample_handovers", "handed_over_at", start, end),
        "kits_by_status": store.group_counts(
            "sample_kits", "status", choices=("in_stock", "issued", "sealed", "void")
        ),
        "station_checks": store.count_between("doping_station_checks", "checked_at", start, end),
        "station_checks_failed": store.count_between(
            "doping_station_checks", "checked_at", start, end, {"passed": 0}
        ),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    sample_kinds=SAMPLE_KINDS,
    void_reasons=VOID_REASONS,
    max_observed_gap_minutes=MAX_OBSERVED_GAP_MINUTES,
    names_stored=False,
)
add_kit = commands.creator("sample_kits", ("kit_code", "seal_number", "kind", "received_at"))
list_kits = commands.lister("sample_kits", order="kit_code", filters=("kind", "status"))
list_samples = commands.lister("doping_samples", order="sealed_at", filters=("status",))
close_session = commands.dated_transitioner("doping_sessions", "closed")
station_check = commands.delegate(
    record_station_check,
    "checked_at",
    "private_room_ok:flag",
    "sealed_drinks_ok:flag",
    "forms_ok:flag",
    "checker_name",
)
session = commands.delegate(open_session, "event_label", "authority", "starts_at", "chaperone_name")
kit_issue = commands.delegate(issue_kit, "id:int", "issued_at")
seal = commands.delegate(
    seal_sample, "session_id:int", "kit_id:int", "sample_code", "notified_at", "sealed_at"
)
kit_void = commands.delegate(void_kit, "id:int", "reason", "voided_at")
handover = commands.delegate(
    hand_over, "sample_id:int", "courier_name", "seal_number", "handed_over_at"
)
summary = commands.delegate(antidoping_summary, "window")

COMMANDS = commands.registry(
    "antidoping",
    ("catalogue", "Sample kinds and void reasons.", catalogue),
    ("station-check", "Check the control station (manager).", station_check),
    ("session-open", "Open a testing session (manager).", session),
    ("session-close", "Close a testing session (manager).", close_session),
    ("kit-add", "Add a sample kit (manager).", add_kit),
    ("kits", "Sample kit register (manager).", list_kits),
    ("kit-issue", "Issue a kit (manager).", kit_issue),
    ("kit-void", "Void a kit (manager).", kit_void),
    ("seal", "Seal a sample (manager).", seal),
    ("samples", "Sample register (manager).", list_samples),
    ("handover", "Hand a sample to a courier (manager).", handover),
    ("summary", "Doping control summary (manager).", summary),
)
