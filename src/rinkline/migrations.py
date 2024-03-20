"""Append-only migration history, assembled from two ordered parts.

Foundation migrations (1-15) and operations migrations (16+) live in
their own modules so each file stays reviewable; this module is the
single ordered sequence the database applies. Each entry's SQL is
checksum-pinned in ``schema_migrations`` when applied, so editing a
shipped entry makes existing databases refuse to open.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from rinkline.migrations_foundation import FOUNDATION_ROWS
from rinkline.migrations_operations import OPERATIONS_ROWS


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str

    @property
    def checksum(self) -> str:
        return hashlib.sha256(self.sql.encode("utf-8")).hexdigest()


_ROWS = FOUNDATION_ROWS + OPERATIONS_ROWS

MIGRATIONS: tuple[Migration, ...] = tuple(Migration(*row) for row in _ROWS)
