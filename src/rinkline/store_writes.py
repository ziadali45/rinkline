"""Write half of the record store: validation inside the transaction.

Split from ``store`` at the read/write seam. Every create, update,
and transition validates (coercion, uniqueness, immutability,
lifecycle legality, and the slice's own hooks) inside the host
store's savepoint transaction, so a refused write leaves no
partial row and a hook never sees unvalidated values. The mixin
relies on the host for ``conn``, ``spec``, ``get``, and
``transaction``; reads live in ``store_reads``.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from contextlib import AbstractContextManager
from typing import TYPE_CHECKING, Any, cast

from rinkline.dates import now_text
from rinkline.db import quote_identifier as _q
from rinkline.errors import ConflictError, TransitionError, ValidationError
from rinkline.store_spec import Record, Spec, _coerce

if TYPE_CHECKING:
    from rinkline.store import Store


class WriteQueries:
    """Validated mutations mixed into :class:`rinkline.store.Store`."""

    conn: sqlite3.Connection

    def spec(self, table: str) -> Spec:  # pragma: no cover - host provides
        raise NotImplementedError

    def get(self, table: str, record_id: int) -> Record:  # pragma: no cover
        raise NotImplementedError

    def find(self, table: str, **where: Any) -> Record | None:  # pragma: no cover
        raise NotImplementedError

    def transaction(self) -> AbstractContextManager[None]:  # pragma: no cover
        raise NotImplementedError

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

    def _integrity_error(
        self, spec: Spec, values: Record, exclude_id: int | None, exc: sqlite3.IntegrityError
    ) -> ConflictError | ValidationError:
        """Map a database integrity failure to a typed, raw-free error.

        The pre-checks above are check-then-act: a concurrent writer
        can land the same unique value (or the referenced row can be
        absent in a slice whose validator never loads it) between
        check and INSERT/UPDATE, and then SQLite is the arbiter.
        Its message names tables and constraint internals, so it is
        classified here and never surfaced: a foreign-key failure is
        the operator's bad reference (validation), a unique failure
        is a clash with current state (conflict, naming the column
        the same way :meth:`_check_unique` does when it can be
        found), and any other constraint is a refused value.
        """
        text = str(exc)
        if "FOREIGN KEY" in text:
            return ValidationError(f"{spec.table}: a referenced record does not exist")
        if "UNIQUE" in text:
            for column in spec.unique:
                if values.get(column) is None:
                    continue
                clash = self.find(spec.table, **{column: values[column]})
                if clash is not None and clash["id"] != exclude_id:
                    return ConflictError(f"{spec.table} {column}={values[column]!r} already exists")
            return ConflictError(f"{spec.table}: a unique value already exists")
        return ValidationError(f"{spec.table}: a value violates a database constraint")

    def create(self, table: str, values: Mapping[str, Any]) -> Record:
        with self.transaction():
            return self._create(table, values)

    def add(self, table: str, **values: Any) -> Record:
        """Create one record from keyword fields.

        Service functions spell every column once as a keyword
        instead of building a dict literal whose braces carried no
        meaning; validation, hooks, and the transaction are exactly
        :meth:`create`'s, so the two spellings cannot drift apart.
        """
        return self.create(table, values)

    def patch(self, table: str, record_id: int, **values: Any) -> Record:
        """Update named fields of one record; see :meth:`add`."""
        return self.update(table, record_id, values)

    def _create(self, table: str, values: Mapping[str, Any]) -> Record:
        spec = self.spec(table)
        prepared = self._prepare(spec, values, partial=False)
        if spec.before_create is not None:
            spec.before_create(cast("Store", self), prepared)
            prepared = self._prepare(spec, prepared, partial=False)
        self._check_unique(spec, prepared, exclude_id=None)
        stamp = now_text()
        columns = [item.name for item in spec.fields]
        placeholders = ", ".join("?" for _ in columns)
        quoted = ", ".join(_q(name) for name in columns)
        try:
            cursor = self.conn.execute(
                f"INSERT INTO {_q(table)} ({quoted}, created_at, updated_at)"
                f" VALUES ({placeholders}, ?, ?)",
                [prepared[name] for name in columns] + [stamp, stamp],
            )
        except sqlite3.IntegrityError as exc:
            raise self._integrity_error(spec, prepared, None, exc) from None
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
            spec.before_update(cast("Store", self), merged)
            merged.pop("id", None)
            merged = self._prepare(spec, merged, partial=False)
        self._check_unique(spec, merged, exclude_id=record_id)
        assignments = ", ".join(f"{_q(name)} = ?" for name in merged)
        try:
            self.conn.execute(
                f"UPDATE {_q(table)} SET {assignments}, updated_at = ? WHERE id = ?",
                [*merged.values(), now_text(), record_id],
            )
        except sqlite3.IntegrityError as exc:
            raise self._integrity_error(spec, merged, record_id, exc) from None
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
            spec.before_transition(cast("Store", self), current, target)
        return self.update(table, record_id, {spec.status_field: target, **(extra or {})})
