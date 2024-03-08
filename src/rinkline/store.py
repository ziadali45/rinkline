"""One shared record store: validation, transitions, and CRUD live here.

Domain slices declare a :class:`Spec` (fields, choices, ranges, unique
columns, status lifecycle) plus small hooks for their own rules. No slice
re-implements type coercion, required checks, uniqueness, immutability,
or transition legality — that logic exists exactly once, in this module.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from rinkline.dates import normalise_ts, now_text, overlaps, parse_ts
from rinkline.db import table_columns
from rinkline.errors import ConflictError, NotFoundError, TransitionError, ValidationError

Record = dict[str, Any]
Hook = Callable[["Store", Record], None]
TransitionHook = Callable[["Store", Record, str], None]

_KINDS = ("text", "int", "float", "bool", "ts")


@dataclass(frozen=True)
class Field:
    name: str
    kind: str = "text"
    required: bool = True
    default: Any = None
    choices: tuple[str, ...] = ()
    minimum: float | None = None
    maximum: float | None = None
    max_length: int | None = None
    pattern: str | None = None
    immutable: bool = False

    def __post_init__(self) -> None:
        if self.kind not in _KINDS:
            raise ValueError(f"unknown field kind {self.kind!r}")


@dataclass(frozen=True)
class Spec:
    """Declarative shape of one table plus its lifecycle."""

    table: str
    fields: tuple[Field, ...]
    unique: tuple[str, ...] = ()
    # Inferred when omitted: a field named "status" is the lifecycle
    # field, statuses missing from ``transitions`` are final, and a
    # ``validate`` hook guards both create and update. Slices declare
    # only what differs from those defaults.
    status_field: str | None = None
    transitions: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    validate: Hook | None = None
    before_create: Hook | None = None
    before_update: Hook | None = None
    before_transition: TransitionHook | None = None

    def __post_init__(self) -> None:
        names = [item.name for item in self.fields]
        if self.status_field is None and "status" in names:
            object.__setattr__(self, "status_field", "status")
        if self.status_field is not None:
            choices = self.field_map[self.status_field].choices
            filled = {state: tuple(self.transitions.get(state, ())) for state in choices}
            object.__setattr__(self, "transitions", filled)
        if self.validate is not None:
            if self.before_create is None:
                object.__setattr__(self, "before_create", self.validate)
            if self.before_update is None:
                object.__setattr__(self, "before_update", self.validate)

    @property
    def field_map(self) -> dict[str, Field]:
        return {item.name: item for item in self.fields}

    @property
    def columns(self) -> list[str]:
        return ["id", *[item.name for item in self.fields], "created_at", "updated_at"]


# Field factories: the recurring shapes, declared once. Money is always
# integer cents, references are immutable foreign keys, stamps are UTC.
def text(
    name: str,
    max_length: int = 80,
    *,
    required: bool = True,
    default: Any = None,
    choices: tuple[str, ...] = (),
    pattern: str | None = None,
) -> Field:
    return Field(
        name,
        required=required,
        default=default,
        choices=choices,
        max_length=max_length,
        pattern=pattern,
    )


def ref(name: str, *, required: bool = True) -> Field:
    return Field(name, "int", required=required, immutable=True)


def money(
    name: str,
    *,
    default: int | None = None,
    maximum: int = 10_000_000,
    required: bool | None = None,
) -> Field:
    return Field(
        name,
        "int",
        required=default is None if required is None else required,
        default=default,
        minimum=0,
        maximum=maximum,
    )


def count(
    name: str,
    *,
    minimum: int = 0,
    maximum: int = 100_000,
    default: int | None = None,
    required: bool | None = None,
) -> Field:
    return Field(
        name,
        "int",
        required=default is None if required is None else required,
        default=default,
        minimum=minimum,
        maximum=maximum,
    )


def stamp(name: str, *, required: bool = True) -> Field:
    return Field(name, "ts", required=required)


def status(default: str, choices: tuple[str, ...]) -> Field:
    return Field("status", default=default, choices=choices)


def flag(name: str) -> Field:
    return Field(name, "bool", default=0)


def _coerce(spec_field: Field, value: Any) -> Any:
    name, kind = spec_field.name, spec_field.kind
    if value is None:
        if spec_field.required:
            raise ValidationError(f"{name} is required")
        return None
    try:
        if kind == "int":
            if isinstance(value, bool):
                raise ValueError
            coerced: Any = int(value)
            if isinstance(value, float) and value != coerced:
                raise ValueError
        elif kind == "float":
            if isinstance(value, bool):
                raise ValueError
            coerced = float(value)
        elif kind == "bool":
            if isinstance(value, str):
                lowered = value.strip().lower()
                if lowered in ("true", "yes", "1"):
                    coerced = 1
                elif lowered in ("false", "no", "0"):
                    coerced = 0
                else:
                    raise ValueError
            else:
                coerced = 1 if value else 0
        elif kind == "ts":
            coerced = normalise_ts(str(value), name)
        else:
            coerced = str(value).strip()
            if spec_field.required and not coerced:
                raise ValidationError(f"{name} must not be blank")
    except (TypeError, ValueError):
        raise ValidationError(f"{name} must be a valid {kind}: {value!r}") from None
    if spec_field.choices and coerced not in spec_field.choices:
        allowed = ", ".join(spec_field.choices)
        raise ValidationError(f"{name} must be one of {allowed}: {coerced!r}")
    if isinstance(coerced, (int, float)) and not isinstance(coerced, bool):
        if spec_field.minimum is not None and coerced < spec_field.minimum:
            raise ValidationError(f"{name} must be >= {spec_field.minimum:g}")
        if spec_field.maximum is not None and coerced > spec_field.maximum:
            raise ValidationError(f"{name} must be <= {spec_field.maximum:g}")
    if isinstance(coerced, str):
        if spec_field.max_length is not None and len(coerced) > spec_field.max_length:
            raise ValidationError(f"{name} exceeds {spec_field.max_length} characters")
        if spec_field.pattern and not re.fullmatch(spec_field.pattern, coerced):
            raise ValidationError(f"{name} has an invalid format: {coerced!r}")
    return coerced


class Store:
    """Generic CRUD over spec'd tables on one SQLite connection."""

    def __init__(self, conn: sqlite3.Connection, specs: Mapping[str, Spec]) -> None:
        self.conn = conn
        self.specs = dict(specs)
        self._depth = 0
        for spec in self.specs.values():
            actual = table_columns(conn, spec.table)
            if actual != spec.columns:
                raise ValidationError(
                    f"table {spec.table} columns {actual} do not match spec {spec.columns}"
                )

    def spec(self, table: str) -> Spec:
        try:
            return self.specs[table]
        except KeyError:
            raise ValidationError(f"unknown table {table!r}") from None

    # -- reads ---------------------------------------------------------
    def get(self, table: str, record_id: int) -> Record:
        row = self.conn.execute(f"SELECT * FROM {table} WHERE id = ?", (record_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"{table} #{record_id} does not exist")
        return dict(row)

    def find(self, table: str, **where: Any) -> Record | None:
        rows = self.list(table, where=where, limit=1)
        return rows[0] if rows else None

    def _where(self, table: str, where: Mapping[str, Any] | None) -> tuple[list[str], list[Any]]:
        """Bound-parameter equality clauses; column names are whitelisted."""
        spec = self.spec(table)
        clauses: list[str] = []
        params: list[Any] = []
        for key, value in (where or {}).items():
            if key not in spec.columns:
                raise ValidationError(f"cannot filter {table} by {key!r}")
            clauses.append(f"{key} = ?")
            params.append(value)
        return clauses, params

    def list(
        self,
        table: str,
        where: Mapping[str, Any] | None = None,
        order: str = "id",
        limit: int | None = None,
    ) -> list[Record]:
        spec = self.spec(table)
        clauses, params = self._where(table, where)
        if order not in spec.columns:
            raise ValidationError(f"cannot order {table} by {order!r}")
        sql = f"SELECT * FROM {table}"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += f" ORDER BY {order}"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        return [dict(row) for row in self.conn.execute(sql, params)]

    def count(self, table: str, where: Mapping[str, Any] | None = None) -> int:
        clauses, params = self._where(table, where)
        sql = f"SELECT COUNT(*) FROM {table}"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        return int(self.conn.execute(sql, params).fetchone()[0])

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Savepoint transaction: validation and writes commit together.

        Nested use (a handler wrapping several store writes, each of
        which transacts itself) rolls back to the innermost savepoint
        on failure; only the outermost exit commits.
        """
        self._depth += 1
        name = f"rinkline_sp_{self._depth}"
        self.conn.execute(f"SAVEPOINT {name}")
        try:
            yield
        except BaseException:
            self.conn.execute(f"ROLLBACK TO {name}")
            self.conn.execute(f"RELEASE {name}")
            self._depth -= 1
            raise
        self.conn.execute(f"RELEASE {name}")
        self._depth -= 1
        if self._depth == 0:
            self.conn.commit()

    # -- writes --------------------------------------------------------
    def _prepare(self, spec: Spec, values: Mapping[str, Any], partial: bool) -> Record:
        unknown = set(values) - set(spec.field_map)
        if unknown:
            raise ValidationError(f"{spec.table} has no field(s): {', '.join(sorted(unknown))}")
        prepared: Record = {}
        for spec_field in spec.fields:
            if spec_field.name in values:
                prepared[spec_field.name] = _coerce(spec_field, values[spec_field.name])
            elif not partial:
                if spec_field.default is not None:
                    prepared[spec_field.name] = _coerce(spec_field, spec_field.default)
                elif spec_field.required:
                    raise ValidationError(f"{spec_field.name} is required")
                else:
                    prepared[spec_field.name] = None
        return prepared

    def _check_unique(self, spec: Spec, values: Record, exclude_id: int | None) -> None:
        for column in spec.unique:
            if values.get(column) is None:
                continue
            clash = self.find(spec.table, **{column: values[column]})
            if clash is not None and clash["id"] != exclude_id:
                raise ConflictError(f"{spec.table} {column}={values[column]!r} already exists")

    def create(self, table: str, values: Mapping[str, Any]) -> Record:
        with self.transaction():
            return self._create(table, values)

    def _create(self, table: str, values: Mapping[str, Any]) -> Record:
        spec = self.spec(table)
        prepared = self._prepare(spec, values, partial=False)
        if spec.before_create is not None:
            spec.before_create(self, prepared)
            prepared = self._prepare(spec, prepared, partial=False)
        self._check_unique(spec, prepared, exclude_id=None)
        stamp = now_text()
        columns = [item.name for item in spec.fields]
        placeholders = ", ".join("?" for _ in columns)
        cursor = self.conn.execute(
            f"INSERT INTO {table} ({', '.join(columns)}, created_at, updated_at)"
            f" VALUES ({placeholders}, ?, ?)",
            [prepared[name] for name in columns] + [stamp, stamp],
        )
        return self.get(table, int(cursor.lastrowid or 0))

    def update(self, table: str, record_id: int, values: Mapping[str, Any]) -> Record:
        with self.transaction():
            return self._update(table, record_id, values)

    def _update(self, table: str, record_id: int, values: Mapping[str, Any]) -> Record:
        spec = self.spec(table)
        current = self.get(table, record_id)
        changes = self._prepare(spec, values, partial=True)
        for name, value in changes.items():
            if spec.field_map[name].immutable and value != current[name]:
                raise ValidationError(f"{name} cannot be changed after creation")
            if name == spec.status_field and value != current[name]:
                self._assert_transition(spec, str(current[name]), str(value))
        merged = {**{item.name: current[item.name] for item in spec.fields}, **changes}
        if spec.before_update is not None:
            merged["id"] = record_id  # hooks may need to exclude self
            spec.before_update(self, merged)
            merged.pop("id", None)
            merged = self._prepare(spec, merged, partial=False)
        self._check_unique(spec, merged, exclude_id=record_id)
        assignments = ", ".join(f"{name} = ?" for name in merged)
        self.conn.execute(
            f"UPDATE {table} SET {assignments}, updated_at = ? WHERE id = ?",
            [*merged.values(), now_text(), record_id],
        )
        return self.get(table, record_id)

    def _assert_transition(self, spec: Spec, current: str, target: str) -> None:
        allowed = spec.transitions.get(current, ())
        if target not in allowed:
            raise TransitionError(
                f"{spec.table} cannot move from {current!r} to {target!r}"
                + (f"; allowed: {', '.join(allowed)}" if allowed else "; it is final")
            )

    def transition(
        self, table: str, record_id: int, target: str, extra: Mapping[str, Any] | None = None
    ) -> Record:
        spec = self.spec(table)
        if spec.status_field is None:
            raise ValidationError(f"{table} has no status lifecycle")
        current = self.get(table, record_id)
        self._assert_transition(spec, str(current[spec.status_field]), target)
        if spec.before_transition is not None:
            spec.before_transition(self, current, target)
        return self.update(table, record_id, {spec.status_field: target, **(extra or {})})


def clash_in(
    rows: list[Record],
    starts: Any,
    ends: Any,
    *,
    skip_statuses: tuple[str, ...] = ("cancelled",),
    exclude_id: Any = None,
) -> Record | None:
    """First row whose starts_at/ends_at window clashes with the given one.

    The one home for the sheet/coach/party clash scan: cancelled rows
    never block, back-to-back windows never clash, and a row being
    updated never clashes with itself.
    """
    for row in rows:
        if row.get("status") in skip_statuses or row["id"] == exclude_id:
            continue
        if overlaps(starts, ends, parse_ts(str(row["starts_at"])), parse_ts(str(row["ends_at"]))):
            return row
    return None
