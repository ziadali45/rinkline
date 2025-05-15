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
    counts_by,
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
from rinkline.command_factories import (
    calculator,
    creator,
    dated_transitioner,
    delegate,
    lister,
    page_limit,
    shower,
    stamp_updater,
    transitioner,
)
from rinkline.store import Record, Store

__all__ = [
    "Args",
    "Command",
    "Context",
    "Handler",
    "by_status",
    "calculator",
    "cmd",
    "count_where",
    "counts_by",
    "creator",
    "date_window",
    "dated_transitioner",
    "delegate",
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
    "page_limit",
    "paid_total_cents",
    "pick",
    "registry",
    "require",
    "require_date",
    "require_float",
    "require_int",
    "require_payment_cents",
    "shower",
    "stamp_updater",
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


def registry(noun: str, *rows: tuple[str, str, Handler]) -> tuple[Command, ...]:
    """A slice's command table: verb, summary, and handler per row.

    The noun is written once instead of on every row, which removes
    the copy-paste class where one row kept another slice's noun and
    only failed later as a permission-map drift. Verbs stay explicit
    strings (hyphens included); nothing is derived from function
    names, so renaming a handler never silently renames a command.
    A repeated verb is refused here, at import time.
    """
    verbs = [verb for verb, _summary, _handler in rows]
    if len(verbs) != len(set(verbs)):
        raise ValueError(f"command registry for {noun!r} repeats a verb")
    return tuple(cmd(f"{noun} {verb}", summary, handler) for verb, summary, handler in rows)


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
