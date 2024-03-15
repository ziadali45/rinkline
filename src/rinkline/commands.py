"""Command plumbing shared by every CLI noun.

A handler receives a :class:`Context` (store, actor, connection) and the
raw ``--key value`` arguments, and returns JSON-serialisable output.
Argument extraction and the four boring handler shapes (create, list,
show, transition) live here once, as factories, so a domain slice only
writes the rules that are actually its own. Slices with a genuinely
different shape still write a plain function.

Handlers carry their own option names (factories attach them, plain
functions use :func:`options`), and :func:`cmd` builds a registry row
from that metadata, so the documented options cannot drift from the
options a handler actually reads.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, TypeVar

from rinkline.auth import Actor
from rinkline.dates import parse_ts
from rinkline.errors import ConflictError, ValidationError
from rinkline.store import Record, Store

Args = Mapping[str, str]
Handler = Callable[["Context", Args], Any]
Enrich = Callable[["Context", Record], None]


@dataclass(frozen=True)
class Command:
    name: str  # "<noun> <verb>", the key used in the permission map
    summary: str
    handler: Handler
    options: tuple[str, ...] = ()


@dataclass
class Context:
    conn: sqlite3.Connection
    store: Store
    actor: Actor


_F = TypeVar("_F", bound=Handler)


def options(*names: str) -> Callable[[_F], _F]:
    """Declare the ``--options`` a plain handler reads, for the registry."""

    def decorate(handler: _F) -> _F:
        handler.options = names  # type: ignore[attr-defined]
        return handler

    return decorate


def cmd(name: str, summary: str, handler: Handler, opts: tuple[str, ...] | None = None) -> Command:
    """One registry row; options default to the handler's own metadata."""
    declared = getattr(handler, "options", ())
    return Command(name, summary, handler, declared if opts is None else opts)


def guard_status(record: Record, allowed: tuple[str, ...], message: str) -> None:
    """Refuse an action on a record whose status forbids it."""
    if record["status"] not in allowed:
        raise ConflictError(message.format(status=record["status"], id=record["id"]))


def require(args: Args, key: str) -> str:
    value = args.get(key, "").strip()
    if not value:
        raise ValidationError(f"--{key} is required")
    return value


def optional(args: Args, key: str, default: str = "") -> str:
    return args.get(key, default).strip()


def require_int(args: Args, key: str) -> int:
    raw = require(args, key)
    try:
        return int(raw)
    except ValueError:
        raise ValidationError(f"--{key} must be an integer: {raw!r}") from None


def optional_int(args: Args, key: str, default: int) -> int:
    return require_int(args, key) if key in args else default


def require_float(args: Args, key: str) -> float:
    raw = require(args, key)
    try:
        return float(raw)
    except ValueError:
        raise ValidationError(f"--{key} must be a number: {raw!r}") from None


def pick(args: Args, keys: tuple[str, ...]) -> dict[str, str]:
    """Forward only the named options that were actually supplied."""
    return {key: args[key] for key in keys if key in args}


def filters_from(
    args: Args, keys: tuple[str, ...] = (), int_keys: tuple[str, ...] = ()
) -> dict[str, Any]:
    """Build a store ``where`` mapping from supplied filter options."""
    where: dict[str, Any] = {key: args[key] for key in keys if key in args}
    for key in int_keys:
        if key in args:
            where[key] = require_int(args, key)
    return where


def creator(
    table: str, keys: tuple[str, ...], *, stamp_actor: str | None = None
) -> Callable[[Context, Args], Record]:
    """Handler that creates one record from the named options.

    ``stamp_actor`` names a field filled from the authenticated actor,
    never from caller input, so attribution cannot be spoofed.
    """

    def handle(ctx: Context, args: Args) -> Record:
        values: dict[str, Any] = dict(pick(args, keys))
        if stamp_actor is not None:
            values[stamp_actor] = ctx.actor.name
        return ctx.store.create(table, values)

    handle.options = keys  # type: ignore[attr-defined]
    return handle


def lister(
    table: str,
    *,
    order: str = "id",
    filters: tuple[str, ...] = (),
    int_filters: tuple[str, ...] = (),
    enrich: Enrich | None = None,
) -> Callable[[Context, Args], list[Record]]:
    """Handler that lists records, optionally filtered and enriched."""

    def handle(ctx: Context, args: Args) -> list[Record]:
        rows = ctx.store.list(table, where=filters_from(args, filters, int_filters), order=order)
        if enrich is not None:
            for row in rows:
                enrich(ctx, row)
        return rows

    handle.options = filters + int_filters  # type: ignore[attr-defined]
    return handle


def shower(table: str, *, enrich: Enrich | None = None) -> Callable[[Context, Args], Record]:
    """Handler that shows one record by ``--id``, optionally enriched."""

    def handle(ctx: Context, args: Args) -> Record:
        row = ctx.store.get(table, require_int(args, "id"))
        if enrich is not None:
            enrich(ctx, row)
        return row

    handle.options = ("id",)  # type: ignore[attr-defined]
    return handle


def transitioner(
    table: str,
    target: str,
    *,
    extra_keys: tuple[str, ...] = (),
    stamp_actor: str | None = None,
) -> Callable[[Context, Args], Record]:
    """Handler that moves one record to ``target`` status by ``--id``."""

    def handle(ctx: Context, args: Args) -> Record:
        extra: dict[str, Any] = dict(pick(args, extra_keys))
        if stamp_actor is not None:
            extra[stamp_actor] = ctx.actor.name
        return ctx.store.transition(table, require_int(args, "id"), target, extra)

    handle.options = ("id", *extra_keys)  # type: ignore[attr-defined]
    return handle


def require_date(args: Args, key: str) -> datetime:
    """An explicit operator-supplied date; never silently 'now'."""
    return parse_ts(require(args, key), key)


def date_window(args: Args) -> tuple[datetime, datetime]:
    """A validated ``--from``/``--to`` window for report commands."""
    start = require_date(args, "from")
    end = require_date(args, "to")
    if end <= start:
        raise ValidationError("--to must be after --from")
    return start, end


def flag_value(args: Args, key: str, default: bool = False) -> bool:
    """Parse a boolean option strictly; anything unrecognised refuses."""
    raw = args.get(key)
    if raw is None:
        return default
    lowered = raw.strip().lower()
    if lowered in ("true", "yes", "1"):
        return True
    if lowered in ("false", "no", "0"):
        return False
    raise ValidationError(f"--{key} must be true or false: {raw!r}")


def total_cents(rows: list[Record], field: str) -> int:
    """Exact integer-cent sum over record rows; money never floats."""
    return sum(int(row[field]) for row in rows)


def by_status(rows: list[Record]) -> dict[str, int]:
    """Count rows per status value, for occupancy-style reports."""
    counts: dict[str, int] = {}
    for row in rows:
        key = str(row["status"])
        counts[key] = counts.get(key, 0) + 1
    return counts


def get_guarded(
    ctx: Context, table: str, args: Args, allowed: tuple[str, ...], message: str
) -> Record:
    """Fetch by ``--id`` and refuse unless the status allows the action."""
    record = ctx.store.get(table, require_int(args, "id"))
    guard_status(record, allowed, message)
    return record
