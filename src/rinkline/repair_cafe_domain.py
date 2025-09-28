"""Domain layer for the repair cafe: benches, carbon, validators, specs.

Split from ``repair_cafe_services`` so the declarative half (what
the tables are and which writes refuse) reads separately from the
transactional service functions; the services module re-exports
these names for existing callers, and ``repair_cafe`` wires the CLI.
"""

from __future__ import annotations

from rinkline.dates import parse_ts, require_order
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store, count, email, money, ref, spec, stamp, status, text
from rinkline.store_spec import creating, recorded_spec, specs_of
from rinkline.units import basis_points as basis_points
from rinkline.units import grams_from_kg as grams_from_kg

SKILLS = ("electrical", "textiles", "bikes", "wood", "toys", "computers")
SESSION_STATUSES = ("scheduled", "open", "closed", "cancelled")
REPAIRER_STATUSES = ("active", "suspended", "retired")
ITEM_STATUSES = ("queued", "in_repair", "fixed", "unfixable", "collected", "cancelled")
JOB_STATUSES = ("in_progress", "finished")
JOB_OUTCOMES = ("fixed", "partial", "unfixable")
PART_STATUSES = ("available", "depleted", "retired")
SLOT_MINUTES = 45
MAX_SESSION_MINUTES = 480
# Carbon saved by repairing instead of replacing, as basis points
# of the item's weight: electronics save most, toys least.
CARBON_SAVED_BASIS_POINTS = {
    "electrical": 8_000,
    "computers": 9_000,
    "bikes": 6_000,
    "wood": 5_000,
    "textiles": 4_000,
    "toys": 3_000,
}


def session_slots(starts_at: str, ends_at: str, benches: int) -> int:
    """Repair slots a session holds: bench turns of 45 minutes."""
    starts = parse_ts(starts_at, "starts_at")
    ends = parse_ts(ends_at, "ends_at")
    require_order(starts, ends, "repair session")
    minutes = int((ends - starts).total_seconds()) // 60
    if minutes > MAX_SESSION_MINUTES:
        raise ValidationError(f"a session runs at most {MAX_SESSION_MINUTES} minutes")
    if benches < 1:
        raise ValidationError("benches must be positive")
    return minutes // SLOT_MINUTES * benches


def suggested_donation_cents(parts_cents: int, labour_minutes: int) -> int:
    """Suggested donation: a tenth of parts plus labour by the minute."""
    if parts_cents < 0 or labour_minutes < 0:
        raise ValidationError("donation inputs must not be negative")
    return parts_cents // 10 + labour_minutes * 25


def carbon_saved_grams(category: str, weight_grams: int) -> int:
    """Carbon saved by one repair, exact grams from the category rate."""
    if category not in CARBON_SAVED_BASIS_POINTS:
        raise ValidationError(f"category must be one of {', '.join(SKILLS)}: {category!r}")
    if weight_grams < 1:
        raise ValidationError("weight_grams must be positive")
    return weight_grams * CARBON_SAVED_BASIS_POINTS[category] // 10_000


def success_basis_points(fixed: int, finished: int) -> int:
    """Fixed share of finished jobs, exact basis points."""
    return basis_points(fixed, finished, "finished jobs")


def queue_wait_minutes(queued: int, benches: int) -> int:
    """Estimated wait for the next item from the queue ahead of it."""
    if queued < 0 or benches < 1:
        raise ValidationError("queued must not be negative and benches positive")
    return (queued + benches - 1) // benches * SLOT_MINUTES if queued else 0


def _session(store: Store, session_id: int) -> Record:
    return store.get("cafe_sessions", session_id)


def _check_session(_store: Store, values: Record) -> None:
    session_slots(str(values["starts_at"]), str(values["ends_at"]), int(values["benches"]))


def _check_item(store: Store, values: Record) -> None:
    session = _session(store, int(values["session_id"]))
    if values["category"] not in SKILLS:
        raise ValidationError(f"category must be one of {', '.join(SKILLS)}")
    if not creating(values):
        return
    if session["status"] not in ("scheduled", "open"):
        raise ConflictError(f"repair session is {session['status']}")
    active = store.count(
        "cafe_items",
        {
            "session_id": session["id"],
            "status": ("queued", "in_repair", "fixed", "unfixable"),
        },
    )
    slots = session_slots(
        str(session["starts_at"]), str(session["ends_at"]), int(session["benches"])
    )
    if active >= slots:
        raise ConflictError(f"session queue is full at {slots} items")
    twins = store.list_lower(
        "cafe_items",
        "owner_email",
        str(values["owner_email"]),
        where={"session_id": session["id"], "status": ("queued", "in_repair")},
    )
    if len(twins) >= 2:
        raise ConflictError("one owner queues at most two items per session")


def _check_job(store: Store, values: Record) -> None:
    item = store.get("cafe_items", int(values["item_id"]))
    repairer = store.get("cafe_repairers", int(values["repairer_id"]))
    session = _session(store, int(item["session_id"]))
    if not 1 <= int(values["bench"]) <= int(session["benches"]):
        raise ValidationError(f"bench must sit 1-{session['benches']}")
    if values.get("finished_at") and parse_ts(str(values["finished_at"])) < parse_ts(
        str(values["started_at"])
    ):
        raise ValidationError("a job finishes after it starts, not before")
    if values["status"] == "finished" and not values.get("outcome"):
        raise ValidationError("a finished job states its outcome")
    if not creating(values):
        return
    if item["status"] != "queued":
        raise ConflictError(f"item is {item['status']}")
    if repairer["status"] != "active":
        raise ConflictError(f"repairer is {repairer['status']}")
    if repairer["skill"] != item["category"]:
        raise ConflictError(
            f"repairer skill {repairer['skill']!r} does not cover {item['category']!r}"
        )
    if parse_ts(str(repairer["insured_until"])) < parse_ts(str(session["ends_at"])):
        raise ConflictError("repairer insurance lapses before the session ends")
    live = store.list("cafe_jobs", where={"status": "in_progress"})
    for job in live:
        other_item = store.get("cafe_items", int(job["item_id"]))
        if int(other_item["session_id"]) != int(session["id"]):
            continue
        if int(job["bench"]) == int(values["bench"]):
            raise ConflictError(f"bench {values['bench']} is already working")
        if int(job["repairer_id"]) == int(repairer["id"]):
            raise ConflictError("repairer already has a job in progress")


def _check_part_use(store: Store, values: Record) -> None:
    job = store.get("cafe_jobs", int(values["job_id"]))
    part = store.get("cafe_parts", int(values["part_id"]))
    total = int(values["quantity"]) * int(part["unit_cost_cents"])
    if int(values["total_cents"]) != total:
        raise ValidationError(f"total_cents must be the computed {total}")
    if not creating(values):
        return
    if job["status"] != "in_progress":
        raise ConflictError(f"job is {job['status']}; parts fit during the repair")
    used = store.sum_field(
        "cafe_part_uses", "quantity", {"part_id": part["id"], "status": "recorded"}
    )
    if used + int(values["quantity"]) > int(part["stock"]):
        raise ConflictError(
            f"part {part['code']!r} holds {part['stock']}; {used} are already fitted"
        )


SESSION_SPEC = spec(
    "cafe_sessions",
    title=text(max_length=60),
    site_label=text(max_length=60),
    starts_at=stamp(),
    ends_at=stamp(),
    benches=count(minimum=1, maximum=20),
    status=status("scheduled", SESSION_STATUSES),
    transitions={"scheduled": ("open", "cancelled"), "open": ("closed", "cancelled")},
    validate=_check_session,
)

REPAIRER_SPEC = spec(
    "cafe_repairers",
    name=text(),
    email=email("email"),
    skill=text(choices=SKILLS),
    insured_until=stamp(),
    status=status("active", REPAIRER_STATUSES),
    unique=("email",),
    transitions={"active": ("suspended", "retired"), "suspended": ("active", "retired")},
)

ITEM_SPEC = spec(
    "cafe_items",
    session_id=ref(),
    owner_name=text(),
    owner_email=email("owner_email"),
    category=text(choices=SKILLS),
    description=text(max_length=200),
    weight_grams=count(minimum=10, maximum=50_000),
    status=status("queued", ITEM_STATUSES),
    transitions={
        "queued": ("in_repair", "cancelled"),
        "in_repair": ("fixed", "unfixable"),
        "fixed": ("collected",),
        "unfixable": ("collected",),
    },
    validate=_check_item,
)

JOB_SPEC = spec(
    "cafe_jobs",
    item_id=ref(),
    repairer_id=ref(),
    bench=count(minimum=1, maximum=20),
    started_at=stamp(),
    finished_at=stamp(required=False),
    outcome=text(choices=JOB_OUTCOMES, required=False, default=None),
    labour_minutes=count(minimum=0, maximum=600, default=0),
    parts_cents=money(default=0),
    donation_cents=money(default=0),
    status=status("in_progress", JOB_STATUSES),
    transitions={"in_progress": ("finished",)},
    validate=_check_job,
)

PART_SPEC = spec(
    "cafe_parts",
    code=text(max_length=20),
    name=text(max_length=60),
    stock=count(minimum=0, maximum=10_000),
    unit_cost_cents=money(),
    weight_grams=count(minimum=1, maximum=10_000),
    status=status("available", PART_STATUSES),
    unique=("code",),
    transitions={
        "available": ("depleted", "retired"),
        "depleted": ("available", "retired"),
    },
)

PART_USE_SPEC = recorded_spec(
    "cafe_part_uses",
    job_id=ref(),
    part_id=ref(),
    quantity=count(minimum=1, maximum=100),
    total_cents=money(),
    validate=_check_part_use,
)

SPECS = specs_of(SESSION_SPEC, REPAIRER_SPEC, ITEM_SPEC, JOB_SPEC, PART_SPEC, PART_USE_SPEC)

__all__ = (
    "CARBON_SAVED_BASIS_POINTS",
    "ITEM_SPEC",
    "ITEM_STATUSES",
    "JOB_OUTCOMES",
    "JOB_SPEC",
    "JOB_STATUSES",
    "MAX_SESSION_MINUTES",
    "PART_SPEC",
    "PART_STATUSES",
    "PART_USE_SPEC",
    "REPAIRER_SPEC",
    "REPAIRER_STATUSES",
    "SESSION_SPEC",
    "SESSION_STATUSES",
    "SKILLS",
    "SLOT_MINUTES",
    "SPECS",
    "basis_points",
    "carbon_saved_grams",
    "grams_from_kg",
    "queue_wait_minutes",
    "session_slots",
    "success_basis_points",
    "suggested_donation_cents",
)
