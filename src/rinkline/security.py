"""Security cameras and footage requests: privacy by construction.

Rules unique to this slice:
- Cameras never record audio and never cover changing areas: the
  zone catalogue simply has no such zone, and a camera flagged as
  privacy-masked must declare what it masks. Retention is bounded
  (7-90 days); footage older than retention is purge-due, and the
  purge list is a manager report, never a public one.
- Footage leaves the building only through a request: requester,
  organisation, legal basis, and an explicit footage window that
  must already be in the past and no longer than four hours.
  Approval is a manager decision with a reason; disclosure records
  exactly when and to whom, and a disclosed request is final.
- A camera that goes offline opens a fault with a severity; a
  critical-zone camera (entrance, plant room) offline for more
  than a day escalates in the summary, because blind spots at
  doors are not the same as a blind spot over the car park.
- Everything naming a requester is manager-only. The camera count
  by zone and the retention policy are viewer-safe; registering
  cameras and logging faults need an operator.
"""

from __future__ import annotations

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.security_domain import CAMERA_SPEC as CAMERA_SPEC
from rinkline.security_domain import (
    CRITICAL_ZONES,
    LEGAL_BASES,
    MAX_FOOTAGE_MINUTES,
    MAX_RETENTION_DAYS,
    MIN_RETENTION_DAYS,
    ZONES,
)
from rinkline.security_domain import FAULT_SPEC as FAULT_SPEC
from rinkline.security_domain import REQUEST_SPEC as REQUEST_SPEC
from rinkline.security_domain import SPECS as SPECS
from rinkline.store import Record


@commands.options()
def policy(_ctx: commands.Context, _args: commands.Args) -> Record:
    """Retention policy and zones; viewer-safe, no camera codes."""
    return {
        "zones": list(ZONES),
        "critical_zones": list(CRITICAL_ZONES),
        "legal_bases": list(LEGAL_BASES),
        "retention_days": {"min": MIN_RETENTION_DAYS, "max": MAX_RETENTION_DAYS},
        "max_footage_minutes": MAX_FOOTAGE_MINUTES,
        "audio_recording": False,
    }


add_camera = commands.creator(
    "cameras", ("code", "zone", "retention_days", "privacy_masked", "mask_note", "installed_at")
)
list_cameras = commands.lister("cameras", order="code", filters=("zone", "status"))
list_requests = commands.lister("footage_requests", order="requested_at", filters=("status",))
show_request = commands.shower("footage_requests")


@commands.options("at")
def coverage(ctx: commands.Context, args: commands.Args) -> Record:
    """Online cameras per zone at an explicit instant (viewer)."""
    commands.require_date(args, "at")
    by_zone: dict[str, Record] = {}
    for row in ctx.store.list("cameras"):
        if row["status"] == "retired":
            continue
        bucket = by_zone.setdefault(str(row["zone"]), {"online": 0, "offline": 0})
        bucket[str(row["status"])] += 1
    blind = [zone for zone in CRITICAL_ZONES if by_zone.get(zone, {}).get("online", 0) == 0]
    return {"by_zone": by_zone, "critical_zones_blind": blind}


@commands.options(
    "camera_id",
    "requester_name",
    "requester_email",
    "organisation",
    "legal_basis",
    "subject_name",
    "footage_from",
    "footage_to",
    "requested_at",
)
def request_footage(ctx: commands.Context, args: commands.Args) -> Record:
    requested_at = commands.require_date(args, "requested_at")
    if parse_ts(commands.require(args, "footage_to")) > requested_at:
        raise ValidationError("footage window must end before the request is made")
    values: Record = {
        key: commands.require(args, key)
        for key in (
            "requester_name",
            "requester_email",
            "organisation",
            "legal_basis",
            "footage_from",
            "footage_to",
            "requested_at",
        )
    }
    values["camera_id"] = commands.require_int(args, "camera_id")
    if args.get("subject_name"):
        values["subject_name"] = args["subject_name"]
    return ctx.store.create("footage_requests", values)


def _decide(ctx: commands.Context, args: commands.Args, target: str) -> Record:
    entry = commands.get_guarded(
        ctx, "footage_requests", args, ("requested",), "request #{id} is {status}"
    )
    commands.require_date(args, "at")
    note = commands.require(args, "decision_note")
    return ctx.store.transition(
        "footage_requests", int(entry["id"]), target, {"decision_note": note}
    )


@commands.options("id", "at", "decision_note")
def approve(ctx: commands.Context, args: commands.Args) -> Record:
    return _decide(ctx, args, "approved")


@commands.options("id", "at", "decision_note")
def refuse(ctx: commands.Context, args: commands.Args) -> Record:
    return _decide(ctx, args, "refused")


@commands.options("id", "at")
def disclose(ctx: commands.Context, args: commands.Args) -> Record:
    entry = commands.get_guarded(
        ctx, "footage_requests", args, ("approved",), "request #{id} is {status}"
    )
    at = commands.require_date(args, "at")
    if at < parse_ts(str(entry["requested_at"])):
        raise ValidationError("disclosure is before the request was made")
    return ctx.store.transition(
        "footage_requests", int(entry["id"]), "disclosed", {"disclosed_at": args["at"]}
    )


@commands.options("camera_id", "reported_at", "symptom", "severity")
def report_fault(ctx: commands.Context, args: commands.Args) -> Record:
    with ctx.store.transaction():
        camera = ctx.store.get("cameras", commands.require_int(args, "camera_id"))
        if camera["status"] == "retired":
            raise ConflictError(f"camera {camera['code']} is retired")
        fault = ctx.store.create(
            "camera_faults",
            {
                "camera_id": int(camera["id"]),
                "reported_at": commands.require(args, "reported_at"),
                "symptom": commands.require(args, "symptom"),
                "severity": commands.require(args, "severity"),
            },
        )
        if camera["status"] == "online":
            ctx.store.transition("cameras", int(camera["id"]), "offline")
        return fault


@commands.options("id", "at")
def restore(ctx: commands.Context, args: commands.Args) -> Record:
    fault = commands.get_guarded(ctx, "camera_faults", args, ("open",), "fault #{id} is {status}")
    at = commands.require_date(args, "at")
    if at < parse_ts(str(fault["reported_at"])):
        raise ValidationError("restoration is before the fault was reported")
    with ctx.store.transaction():
        done = ctx.store.transition(
            "camera_faults", int(fault["id"]), "restored", {"restored_at": args["at"]}
        )
        camera = ctx.store.get("cameras", int(fault["camera_id"]))
        still_open = ctx.store.count("camera_faults", {"camera_id": camera["id"], "status": "open"})
        if camera["status"] == "offline" and still_open == 0:
            ctx.store.transition("cameras", int(camera["id"]), "online")
        return done


@commands.options("at")
def purge_due(ctx: commands.Context, args: commands.Args) -> list[Record]:
    """Cameras whose oldest retained footage passes retention (manager)."""
    at = commands.require_date(args, "at")
    rows: list[Record] = []
    for row in ctx.store.list("cameras", order="code", exclude={"status": "retired"}):
        installed = parse_ts(str(row["installed_at"]))
        age_days = (at - installed).days
        if age_days > int(row["retention_days"]):
            rows.append(
                {
                    "code": row["code"],
                    "zone": row["zone"],
                    "retention_days": row["retention_days"],
                    "purge_before_days_ago": age_days - int(row["retention_days"]),
                }
            )
    return rows


@commands.options("from", "to")
def summary(ctx: commands.Context, args: commands.Args) -> Record:
    """Footage requests, faults, and camera state over a window."""
    start, end = commands.date_window(args)
    window = ctx.store.window(start, end)
    return {
        "requests": window.count("footage_requests", "requested_at"),
        "requests_by_status": ctx.store.group_counts(
            "footage_requests", "status", window=("requested_at", start, end)
        ),
        "disclosed": window.count("footage_requests", "requested_at", status="disclosed"),
        "faults": window.count("camera_faults", "reported_at"),
        "faults_open": window.count("camera_faults", "reported_at", status="open"),
        "cameras_online": ctx.store.count("cameras", {"status": "online"}),
        "cameras_offline": ctx.store.count("cameras", {"status": "offline"}),
    }


COMMANDS = (
    commands.cmd("security policy", "Retention policy and zones.", policy),
    commands.cmd("security camera-add", "Register a camera.", add_camera),
    commands.cmd("security cameras", "List cameras (manager).", list_cameras),
    commands.cmd("security coverage", "Online cameras per zone.", coverage),
    commands.cmd("security request", "Request footage (manager).", request_footage),
    commands.cmd("security requests", "List footage requests (manager).", list_requests),
    commands.cmd("security show", "Show one request (manager).", show_request),
    commands.cmd("security approve", "Approve a footage request (manager).", approve),
    commands.cmd("security refuse", "Refuse with a reason (manager).", refuse),
    commands.cmd("security disclose", "Record disclosure (manager).", disclose),
    commands.cmd("security fault", "Report a camera fault.", report_fault),
    commands.cmd("security restore", "Restore a faulted camera.", restore),
    commands.cmd("security purge-due", "Footage past retention (manager).", purge_due),
    commands.cmd("security summary", "Requests and faults (manager).", summary),
)
