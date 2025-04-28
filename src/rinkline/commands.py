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
from rinkline.errors import ValidationError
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


LIST_PAGE_MAX = 500
LIST_PAGE_DEFAULT = 500


def page_limit(args: Args) -> int:
    """Bounded ``--limit`` for list commands: 1..500, default 500.

    A list command must never grow without bound as a register
    fills: the cap is enforced here once, the value reaches SQL as
    a bound ``LIMIT ?``, and asking past the cap is a typed
    validation error rather than a silent clamp, so an operator
    who wanted everything learns the page size honestly.
    """
    limit = optional_int(args, "limit", LIST_PAGE_DEFAULT)
    if not 1 <= limit <= LIST_PAGE_MAX:
        raise ValidationError(f"--limit must be 1-{LIST_PAGE_MAX}: {limit}")
    return limit


def lister(
    table: str,
    *,
    order: str = "id",
    filters: tuple[str, ...] = (),
    int_filters: tuple[str, ...] = (),
    enrich: Enrich | None = None,
) -> Callable[[Context, Args], list[Record]]:
    """Handler that lists one bounded page, filtered and enriched."""

    def handle(ctx: Context, args: Args) -> list[Record]:
        rows = ctx.store.list(
            table,
            where=filters_from(args, filters, int_filters),
            order=order,
            limit=page_limit(args),
        )
        if enrich is not None:
            for row in rows:
                enrich(ctx, row)
        return rows

    handle.options = (*filters, *int_filters, "limit")  # type: ignore[attr-defined]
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


def dated_transitioner(
    table: str,
    target: str,
    *,
    date_key: str = "at",
    extra_keys: tuple[str, ...] = (),
    stamp_actor: str | None = None,
    stamp_field: str | None = None,
) -> Callable[[Context, Args], Record]:
    """Transition handler that first demands an explicit operator date.

    Most lifecycle moves in this codebase were hand-written copies of
    "validate ``--at``, then transition"; the date is never defaulted
    to now, because a back-dated safety action must say so honestly.
    ``stamp_field`` additionally writes that same explicit date into a
    timestamp column (``closed_at`` and friends) inside the same
    store transaction as the status change, so the two cannot split.
    """

    def handle(ctx: Context, args: Args) -> Record:
        require_date(args, date_key)
        extra: dict[str, Any] = dict(pick(args, extra_keys))
        if stamp_actor is not None:
            extra[stamp_actor] = ctx.actor.name
        if stamp_field is not None:
            extra[stamp_field] = args[date_key]
        return ctx.store.transition(table, require_int(args, "id"), target, extra)

    handle.options = ("id", date_key, *extra_keys)  # type: ignore[attr-defined]
    return handle


def stamp_updater(table: str, field: str) -> Callable[[Context, Args], Record]:
    """Handler that rewrites one timestamp field by ``--id``.

    Calibration and inspection dates follow this shape in slice after
    slice. The new value is parsed as an explicit timestamp before
    the store sees it, and the store re-validates inside its
    transaction, so a malformed date changes nothing.
    """

    def handle(ctx: Context, args: Args) -> Record:
        require_date(args, field)
        return ctx.store.update(table, require_int(args, "id"), {field: args[field]})

    handle.options = ("id", field)  # type: ignore[attr-defined]
    return handle


def _delegate_options(specs: tuple[str, ...]) -> tuple[str, ...]:
    """Option names a delegate spec list reads, in spec order."""
    names: list[str] = []
    for spec in specs:
        if spec in ("@actor", "@role"):
            continue  # attribution comes from authentication, not argv
        if spec == "window":
            names.extend(("from", "to"))
        elif spec == "payment":
            names.extend(("amount_cents", "at"))
        else:
            names.append(spec.split(":")[0].split("?")[0].split("=")[0])
    if len(names) != len(set(names)):
        raise ValueError(f"delegate specs repeat an option: {specs!r}")
    return tuple(names)


def _delegate_values(ctx: Context, args: Args, specs: tuple[str, ...]) -> list[Any]:
    """Convert argv to service arguments, one explicit spec at a time.

    Spec grammar, deliberately small and fail-closed: ``name`` is a
    required string, ``name:int`` / ``name:float`` / ``name:date`` /
    ``name:flag`` convert strictly, ``name?default`` is an optional
    string, ``name:int?`` an optional integer or ``None``,
    ``name:datestr`` a validated date passed as its raw text (for
    services that store the operator spelling), ``name:int=0`` an optional integer with its default
    written out, ``@actor`` / ``@role`` come from the authenticated
    actor (never argv, so attribution cannot be spoofed), ``window``
    expands to the validated ``--from``/``--to`` datetimes, and
    ``payment`` is a positive ``--amount-cents`` with its explicit
    ``--at`` date, ``name:csv`` an optional comma list of names and
    ``name:ints`` an optional comma list of integers (both empty
    when absent; the service refuses an empty list where one is
    required). Anything else is a config error at import time
    via :func:`delegate`, not a silent pass-through at runtime.
    """
    values: list[Any] = []
    for spec in specs:
        if spec == "@actor":
            values.append(ctx.actor.name)
        elif spec == "@role":
            values.append(ctx.actor.role)
        elif spec == "window":
            values.extend(date_window(args))
        elif spec == "payment":
            values.append(require_payment_cents(args))
        elif spec.endswith(":int?"):
            name = spec[: -len(":int?")]
            values.append(require_int(args, name) if name in args else None)
        elif spec.endswith(":datestr?"):
            name = spec[: -len(":datestr?")]
            if args.get(name):
                require_date(args, name)
                values.append(args[name])
            else:
                values.append(None)
        elif spec.endswith(":flag=true"):
            values.append(flag_value(args, spec[: -len(":flag=true")], default=True))
        elif "?" in spec:
            name, default = spec.split("?", 1)
            values.append(optional(args, name, default))
        elif "=" in spec:
            name_kind, default = spec.split("=", 1)
            name, _, kind = name_kind.partition(":")
            if kind == "int":
                values.append(optional_int(args, name, int(default)))
            elif kind == "float":
                values.append(require_float(args, name) if name in args else float(default))
            else:
                raise ValueError(f"delegate spec {spec!r} has no optional kind")
        else:
            name, _, kind = spec.partition(":")
            if kind == "":
                values.append(require(args, name))
            elif kind == "int":
                values.append(require_int(args, name))
            elif kind == "float":
                values.append(require_float(args, name))
            elif kind == "date":
                values.append(require_date(args, name))
            elif kind == "datestr":
                require_date(args, name)
                values.append(args[name])
            elif kind == "flag":
                values.append(flag_value(args, name))
            elif kind == "csv":
                values.append(
                    tuple(part.strip() for part in optional(args, name).split(",") if part.strip())
                )
            elif kind == "ints":
                raw = optional(args, name)
                try:
                    values.append(tuple(int(part) for part in raw.split(",") if part.strip()))
                except ValueError:
                    raise ValidationError(
                        f"--{name} must be comma-separated integers: {raw!r}"
                    ) from None
            else:
                raise ValueError(f"unknown delegate spec {spec!r}")
    return values


def delegate(service: Callable[..., Any], *specs: str) -> Callable[[Context, Args], Any]:
    """Handler that only converts argv and calls ``service(store, ...)``.

    Most slice handlers were the same nine lines: pull each option
    through ``require``/``require_int``/``require_date``, pass the
    actor name, return the service result. That conversion now
    lives here once; the slice still names the service and every
    argument spec explicitly at the call site, in service order,
    so what a command reads stays reviewable and the documented
    options are derived from the same specs that parse them.
    Handlers with a real branch keep writing a plain function.
    """
    options = _checked_options(specs)

    def handle(ctx: Context, args: Args) -> Any:
        return service(ctx.store, *_delegate_values(ctx, args, specs))

    handle.options = options  # type: ignore[attr-defined]
    return handle


def _checked_options(specs: tuple[str, ...]) -> tuple[str, ...]:
    """Option names for specs, grammar validated at import time.

    A malformed spec is a config error in the slice, and the CLI
    must refuse to start rather than fail one command later.
    """
    for spec in specs:
        if spec in ("@actor", "@role", "window", "payment"):
            continue
        name = spec.split(":")[0].split("?")[0].split("=")[0]
        kind = spec.partition(":")[2].split("=")[0]
        if not name or kind not in (
            "",
            "int",
            "int?",
            "float",
            "date",
            "datestr",
            "datestr?",
            "flag",
            "flag=true",
            "csv",
            "ints",
        ):
            raise ValueError(f"unknown delegate spec {spec!r}")
    return _delegate_options(specs)


def calculator(fn: Callable[..., Any], *specs: str) -> Callable[[Context, Args], Any]:
    """Handler for a pure quote: convert argv, call ``fn`` (no store).

    Quote commands kept hand-writing the same extraction around a
    pure pricing or sizing function. The slice still names the
    function and every argument spec explicitly, and the documented
    options derive from those specs exactly as with ``delegate``.
    """
    options = _checked_options(specs)

    def handle(ctx: Context, args: Args) -> Any:
        return fn(*_delegate_values(ctx, args, specs))

    handle.options = options  # type: ignore[attr-defined]
    return handle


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
