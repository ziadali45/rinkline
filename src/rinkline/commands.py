"""Command plumbing shared by every CLI noun.

A handler receives a :class:`Context` (store, actor, connection) and the
raw ``--key value`` arguments, and returns JSON-serialisable output.
Argument extraction and the four boring handler shapes (create, list,
show, transition) live here once, as factories, so a domain slice only
writes the rules that are actually its own. Slices with a genuinely
different shape still write a plain function.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from rinkline.auth import Actor
from rinkline.errors import ValidationError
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

    return handle


def shower(table: str, *, enrich: Enrich | None = None) -> Callable[[Context, Args], Record]:
    """Handler that shows one record by ``--id``, optionally enriched."""

    def handle(ctx: Context, args: Args) -> Record:
        row = ctx.store.get(table, require_int(args, "id"))
        if enrich is not None:
            enrich(ctx, row)
        return row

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

    return handle
