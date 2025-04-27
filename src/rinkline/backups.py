"""Database backups: copies, checksums, and restore drills.

Rules unique to this slice:
- A backup row states its exact byte size and SHA-256 checksum
  as 64 lower-case hex characters; anything else is refused at
  the boundary, because a checksum that cannot be compared is
  decoration. The same checksum twice is the same copy keyed
  twice and the unique column refuses it.
- A backup is only trusted once a restore drill has opened it:
  drills state the rows recovered and the minutes taken, and a
  drill recovering zero rows fails the backup in the same
  transaction. Untested backups are named as such in position.
- Retention is explicit: pruning names the backups past a
  stated cutoff, but the newest verified backup is never
  pruned, whatever date is passed — the same floor the audit
  log keeps, for the same mistyped-year reason.
- Backup locations are sensitive: the register is admin-only
  past the catalogue, and no credential is ever a field.
"""

from __future__ import annotations

import re
from datetime import datetime

from rinkline import commands
from rinkline.dates import parse_ts
from rinkline.errors import ValidationError
from rinkline.store import Record, Store, count, ref, spec, stamp, status, text
from rinkline.store_spec import recorded_spec, specs_of

BACKUP_KINDS = ("nightly", "weekly", "pre_upgrade", "manual")
BACKUP_MEDIA = ("nas", "offsite", "cloud", "usb")
_CHECKSUM = re.compile(r"^[0-9a-f]{64}$")
MIN_RETAINED_VERIFIED = 1


def checksum_valid(checksum: str) -> bool:
    """True for exactly 64 lower-case hex characters."""
    return bool(_CHECKSUM.fullmatch(checksum))


def drill_passes(rows_recovered: int, minutes: int) -> bool:
    """A drill passes only recovering rows in stated time."""
    if minutes < 0:
        raise ValidationError("minutes cannot be negative")
    return rows_recovered > 0 and minutes > 0


BACKUP_SPEC = spec(
    "db_backups",
    label=text(max_length=80),
    kind=text(choices=BACKUP_KINDS),
    medium=text(choices=BACKUP_MEDIA),
    taken_at=stamp(),
    size_bytes=count(minimum=1, maximum=10_000_000_000),
    checksum=text(max_length=64),
    status=status("taken", ("taken", "verified", "failed", "pruned")),
    unique=("checksum",),
    transitions={
        "taken": ("verified", "failed", "pruned"),
        "verified": ("failed", "pruned"),
        "failed": ("pruned",),
    },
)

DRILL_SPEC = recorded_spec(
    "backup_restore_drills",
    backup_id=ref(),
    drilled_at=stamp(),
    rows_recovered=count(maximum=100_000_000),
    minutes=count(maximum=10_000),
    passed=count(maximum=1, default=0),
    operator_name=text(max_length=80),
)

PRUNE_SPEC = recorded_spec(
    "backup_prunes",
    pruned_at=stamp(),
    cutoff_at=stamp(),
    backups_pruned=count(maximum=100_000),
    operator_name=text(max_length=80),
)

SPECS = specs_of(BACKUP_SPEC, DRILL_SPEC, PRUNE_SPEC)


# -- service layer ---------------------------------------------------
def record_backup(
    store: Store,
    label: str,
    kind: str,
    medium: str,
    taken_at: str,
    size_bytes: int,
    checksum: str,
) -> Record:
    """Record a backup copy with its exact size and checksum."""
    parse_ts(taken_at, "taken_at")
    if not checksum_valid(checksum):
        raise ValidationError("checksum must be 64 lower-case hex characters (SHA-256)")
    return store.add(
        "db_backups",
        label=label,
        kind=kind,
        medium=medium,
        taken_at=taken_at,
        size_bytes=size_bytes,
        checksum=checksum,
    )


def restore_drill(
    store: Store,
    backup_id: int,
    drilled_at: str,
    rows_recovered: int,
    minutes: int,
    operator_name: str,
) -> Record:
    """Drill a restore; zero rows fails the backup at once."""
    parse_ts(drilled_at, "drilled_at")
    passed = drill_passes(rows_recovered, minutes)
    with store.transaction():
        backup = store.get_in("db_backups", backup_id, ("taken", "verified"), "backup")
        if parse_ts(drilled_at, "drilled_at") < parse_ts(str(backup["taken_at"])):
            raise ValidationError("drilled_at cannot sit before taken_at")
        entry = store.add(
            "backup_restore_drills",
            backup_id=backup_id,
            drilled_at=drilled_at,
            rows_recovered=rows_recovered,
            minutes=minutes,
            passed=1 if passed else 0,
            operator_name=operator_name,
        )
        target = "verified" if passed else "failed"
        if backup["status"] != target:
            store.transition("db_backups", backup_id, target)
    entry["backup_status"] = store.get("db_backups", backup_id)["status"]
    return entry


def prune_backups(store: Store, cutoff_at: str, pruned_at: str, operator_name: str) -> Record:
    """Prune backups taken before the cutoff, keeping the floor.

    The newest verified backup survives any cutoff, so a
    mistyped year cannot delete the last known-good copy.
    """
    cutoff = parse_ts(cutoff_at, "cutoff_at")
    parse_ts(pruned_at, "pruned_at")
    with store.transaction():
        verified = store.list(
            "db_backups", where={"status": "verified"}, order="taken_at", descending=True
        )
        keep = {int(row["id"]) for row in verified[:MIN_RETAINED_VERIFIED]}
        pruned = 0
        for backup in store.list("db_backups", order="taken_at", limit=500):
            if backup["status"] == "pruned" or int(backup["id"]) in keep:
                continue
            if parse_ts(str(backup["taken_at"])) < cutoff:
                store.transition("db_backups", int(backup["id"]), "pruned")
                pruned += 1
        entry = store.add(
            "backup_prunes",
            pruned_at=pruned_at,
            cutoff_at=cutoff_at,
            backups_pruned=pruned,
            operator_name=operator_name,
        )
    entry["kept_verified"] = len(keep)
    return entry


def backup_position(store: Store) -> Record:
    """Verified, untested, and failed counts with total bytes."""
    verified = store.count("db_backups", {"status": "verified"})
    untested = store.count("db_backups", {"status": "taken"})
    failed = store.count("db_backups", {"status": "failed"})
    newest = store.latest("db_backups", where={"status": "verified"}, order="taken_at")
    return {
        "verified": verified,
        "untested": untested,
        "failed": failed,
        "total_bytes": store.sum_field("db_backups", "size_bytes"),
        "newest_verified_at": newest["taken_at"] if newest else None,
        "newest_verified_label": newest["label"] if newest else None,
    }


def backup_summary(store: Store, start: datetime, end: datetime) -> Record:
    """Backups taken, drills passed and failed, prunes run."""
    w = store.window(start, end)
    return {
        "backups_taken": w.count("db_backups", "taken_at"),
        "bytes_taken": w.total("db_backups", "size_bytes", "taken_at"),
        "drills": w.count("backup_restore_drills", "drilled_at"),
        "drills_failed": w.count("backup_restore_drills", "drilled_at", passed=0),
        "rows_recovered": w.total("backup_restore_drills", "rows_recovered", "drilled_at"),
        "prunes": w.count("backup_prunes", "pruned_at"),
        "backups_pruned": w.total("backup_prunes", "backups_pruned", "pruned_at"),
        "by_kind": w.groups("db_backups", "kind", BACKUP_KINDS),
        "by_medium": w.groups("db_backups", "medium", BACKUP_MEDIA),
    }


# -- CLI layer -------------------------------------------------------
catalogue = commands.catalogue_of(
    backup_kinds=BACKUP_KINDS,
    backup_media=BACKUP_MEDIA,
    min_retained_verified=MIN_RETAINED_VERIFIED,
)
list_backups = commands.lister("db_backups", order="taken_at", filters=("kind", "medium", "status"))
record = commands.delegate(
    record_backup, "label", "kind", "medium", "taken_at", "size_bytes:int", "checksum"
)
drill = commands.delegate(
    restore_drill,
    "backup_id:int",
    "drilled_at",
    "rows_recovered:int",
    "minutes:int",
    "operator_name",
)
prune = commands.delegate(prune_backups, "cutoff_at", "pruned_at", "operator_name")
position = commands.delegate(backup_position)
summary = commands.delegate(backup_summary, "window")

COMMANDS = commands.registry(
    "backups",
    ("catalogue", "Backup kinds and media.", catalogue),
    ("register", "Backup register (admin).", list_backups),
    ("record", "Record a backup copy (admin).", record),
    ("drill", "Run a restore drill (admin).", drill),
    ("prune", "Prune old backups (admin).", prune),
    ("position", "Verified and untested backups (admin).", position),
    ("summary", "Backup summary (admin).", summary),
)
