"""Table declarations for append-only migrations, rendered exactly.

Every slice table shares the same frame — surrogate ``id`` first,
``created_at``/``updated_at`` last, one lookup index — and spelling
that frame out per table buried the columns that actually differ.
``table`` states the differing columns once, in spec order, and
renders the frame around them; ``migration`` joins tables into the
SQL text a migration row carries.

The rendering is byte-for-byte the hand-written SQL it replaced, so
checksums pinned in ``schema_migrations`` for already-applied
migrations still match and existing databases open unchanged.
``test_shipped_migration_sql_matches_pinned_checksums`` pins that
equivalence for every shipped row: it iterates ``MIGRATIONS``,
recomputes each checksum from the rendered SQL, compares it with
the row ``schema_migrations`` stored, and folds every
version/name/checksum into one pinned digest, so editing any
shipped SQL fails the suite. Identifiers are
checked against the same shape the store demands, so a typo in a
table or index name fails at import instead of at first connect.
"""

from __future__ import annotations

import re

from rinkline.store_fields import IDENTIFIER_RE

# A plain declaration, optionally wrapping a REFERENCES clause onto
# its own indented line exactly as the shipped SQL spelled it.
_COLUMN = re.compile(
    r"^[a-z][a-z0-9_]* (TEXT|INTEGER|REAL)( .+)?"
    r"(\n                REFERENCES [a-z][a-z0-9_]*\(id\))?$"
)


def _check(name: str, what: str) -> str:
    if not IDENTIFIER_RE.fullmatch(name):
        raise ValueError(f"{what} name {name!r} is not a safe SQL identifier")
    return name


def table(
    name: str,
    *columns: str,
    index: tuple[str, str] | None = None,
    extra_indexes: tuple[tuple[str, str], ...] = (),
) -> str:
    """One ``CREATE TABLE`` plus its lookup indexes, frame included.

    ``columns`` are full declarations (``"code TEXT NOT NULL
    UNIQUE"``) in spec order, without ``id`` or the audit stamps —
    those are the frame. ``index`` is ``(index_name, "col, col")``
    for the lookup the slice's services run; omit it only for a
    table always read whole. ``extra_indexes`` carries the rare
    second lookup (a frame-number search beside the status one)
    in the order the shipped SQL declared them.
    """
    _check(name, "table")
    if not columns:
        raise ValueError(f"table {name} declares no columns")
    for column in columns:
        if not _COLUMN.fullmatch(column):
            raise ValueError(f"table {name} column {column!r} is not a plain declaration")
    lines = [f"        CREATE TABLE {name} (", "            id INTEGER PRIMARY KEY,"]
    lines.extend(f"            {column}," for column in columns)
    lines.append("            created_at TEXT NOT NULL, updated_at TEXT NOT NULL")
    lines.append("        );")
    indexes = ([index] if index is not None else []) + list(extra_indexes)
    for index_name, index_columns in indexes:
        _check(index_name, "index")
        for part in index_columns.split(", "):
            _check(part, "index column")
        lines.append(f"        CREATE INDEX {index_name}")
        lines.append(f"            ON {name} ({index_columns});")
    return "\n".join(lines) + "\n"


def migration(*tables: str) -> str:
    """Join table declarations into one migration's SQL text."""
    if not tables:
        raise ValueError("a migration must declare at least one table")
    return "\n" + "".join(tables) + "        "


def team_table(name: str) -> str:
    """A club team register table: code, name, captain, status."""
    columns = [
        "code TEXT NOT NULL UNIQUE",
        "name TEXT NOT NULL",
        "captain_name TEXT NOT NULL",
        f"status TEXT NOT NULL DEFAULT {'active'!r}",
    ]
    return table(name, *columns, index=(f"idx_{name}_status", "status"))


def venue_table(name: str, *extra: str) -> str:
    """A club venue table: code, name, surface, extras, status."""
    return table(
        name,
        "code TEXT NOT NULL UNIQUE",
        "name TEXT NOT NULL",
        "surface TEXT NOT NULL",
        *extra,
        "status TEXT NOT NULL DEFAULT 'in_service'",
        index=(f"idx_{name}_surface", "surface, status"),
    )


def player_table(name: str, team_table_name: str, *counters: str) -> str:
    """A club player register: identity, team, position, counters."""
    return table(
        name,
        "code TEXT NOT NULL UNIQUE",
        "name TEXT NOT NULL",
        "email TEXT NOT NULL UNIQUE",
        f"team_id INTEGER NOT NULL REFERENCES {team_table_name}(id)",
        "position TEXT NOT NULL",
        *(f"{counter} INTEGER NOT NULL DEFAULT 0" for counter in counters),
        "status TEXT NOT NULL DEFAULT 'active'",
        index=(f"idx_{name}_team_id", "team_id, status"),
    )


def match_table(
    name: str,
    venue_key: str,
    venue_table_name: str,
    team_table_name: str,
    score_columns: tuple[str, ...],
    extra_columns: tuple[str, ...] = (),
) -> str:
    """A club fixture table: venue, teams, fee, score, league points."""
    return table(
        name,
        f"{venue_key} INTEGER NOT NULL REFERENCES {venue_table_name}(id)",
        f"home_team_id INTEGER NOT NULL REFERENCES {team_table_name}(id)",
        f"away_team_id INTEGER NOT NULL REFERENCES {team_table_name}(id)",
        *extra_columns,
        "fee_cents INTEGER NOT NULL",
        "refund_cents INTEGER NOT NULL DEFAULT 0",
        "member_kind TEXT NOT NULL",
        "starts_at TEXT NOT NULL",
        *(f"{column} INTEGER NOT NULL DEFAULT 0" for column in score_columns),
        "home_league_points INTEGER NOT NULL DEFAULT 0",
        "away_league_points INTEGER NOT NULL DEFAULT 0",
        "status TEXT NOT NULL DEFAULT 'scheduled'",
        index=(f"idx_{name}_starts_at", "starts_at, status"),
    )
