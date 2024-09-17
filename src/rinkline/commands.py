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
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, TypeVar

from rinkline.auth import Actor
from rinkline.command_args import (
    Args,
    by_status,
    count_where,
    date_window,
    filters_from,
    flag_value,
    get_guarded,
    group_totals,
    guard_status,
    horizon,
    optional,
    optional_int,
    paid_total_cents,
    pick,
    require,
    require_date,
    require_float,
    require_int,
    require_payment_cents,
    sum_where,
    total_cents,
    window_rows,
)
from rinkline.store import Record, Store

__all__ = [
    "Args",
    "Command",
    "Context",
    "Handler",
    "by_status",
    "cmd",
    "count_where",
    "creator",
    "date_window",
    "filters_from",
    "flag_value",
    "get_guarded",
    "group_totals",
    "guard_status",
    "horizon",
    "lister",
    "optional",
    "optional_int",
    "options",
    "paid_total_cents",
    "pick",
    "require",
    "require_date",
    "require_float",
    "require_int",
    "require_payment_cents",
    "shower",
    "sum_where",
    "total_cents",
    "transitioner",
    "window_rows",
]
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


def catalogue_of(**groups: object) -> Callable[[Context, Args], Record]:
    """Viewer-safe catalogue handler from named constant groups.

    Tuples become lists for JSON; scalars pass through unchanged.
    The slice still names every group explicitly at the call site,
    so what is public stays a deliberate, reviewable choice.
    """

    def handle(_ctx: Context, _args: Args) -> Record:
        return {
            name: list(value) if isinstance(value, tuple) else value
            for name, value in groups.items()
        }

    handle.options = ()  # type: ignore[attr-defined]
    return handle
