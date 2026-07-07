"""Handler factories: delegates and the boring command shapes.

Split from ``commands`` so the registry contract reads separately
from the factories that build handlers for it: the delegate spec
grammar (required, typed, optional, window, payment, attribution)
and the create/list/show/transition shapes, each deriving its
documented options from the same declaration that parses argv.
``command_factories`` re-exports every name so ``commands`` keeps
one import surface.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from rinkline.command_args import (
    Args,
    date_window,
    filters_from,
    flag_value,
    optional,
    optional_int,
    pick,
    require,
    require_date,
    require_float,
    require_int,
    require_payment_cents,
)
from rinkline.errors import ValidationError
from rinkline.store import Record

if TYPE_CHECKING:
    from rinkline.commands import Context, Enrich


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


FIXTURE_SPECS = ("home_team_id:int", "away_team_id:int", "starts_at", "member_kind")

Row = tuple[str, str, Callable[..., Any]]


def lifecycle_rows(
    label: str,
    add_summary: str,
    add: Callable[[Context, Args], Any],
    suspend: Callable[[Context, Args], Any],
    reinstate: Callable[[Context, Args], Any],
    retire: Callable[[Context, Args], Any],
) -> tuple[Row, Row, Row, Row]:
    """Registry rows for a team/player lifecycle, stated once."""
    return (
        (f"{label}-add", add_summary, add),
        (f"{label}-suspend", f"Suspend a {label}.", suspend),
        (f"{label}-reinstate", f"Reinstate a suspended {label}.", reinstate),
        (f"{label}-retire", f"Retire a {label} for good.", retire),
    )


def position_delegates(
    match_position: Callable[..., Any],
    team_position: Callable[..., Any],
    player_position: Callable[..., Any],
    league_table: Callable[..., Any],
) -> tuple[
    Callable[[Context, Args], Any],
    Callable[[Context, Args], Any],
    Callable[[Context, Args], Any],
    Callable[[Context, Args], Any],
]:
    """The four position/table delegate handlers club slices share."""
    return (
        delegate(match_position, "id:int"),
        delegate(team_position, "id:int"),
        delegate(player_position, "id:int"),
        delegate(league_table, "limit:int"),
    )


def team_lifecycle_rows(
    add: Callable[[Context, Args], Any],
    suspend: Callable[[Context, Args], Any],
    reinstate: Callable[[Context, Args], Any],
    retire: Callable[[Context, Args], Any],
) -> tuple[Row, Row, Row, Row]:
    """Registry rows for a club team lifecycle."""
    return lifecycle_rows(
        "team", "Register a team under its captain.", add, suspend, reinstate, retire
    )


def player_lifecycle_rows(
    add: Callable[[Context, Args], Any],
    suspend: Callable[[Context, Args], Any],
    reinstate: Callable[[Context, Args], Any],
    retire: Callable[[Context, Args], Any],
) -> tuple[Row, Row, Row, Row]:
    """Registry rows for a club player lifecycle."""
    return lifecycle_rows(
        "player", "Register a player for a team.", add, suspend, reinstate, retire
    )


CLUB_EXPORTS = (
    "COMMANDS",
    "DRAW_POINTS",
    "GOAL_SPEC",
    "MATCH_MINUTES",
    "MATCH_SPEC",
    "MEMBER_KINDS",
    "PLAYER_SPEC",
    "POSITIONS",
    "SPECS",
    "TEAM_SPEC",
    "WIN_POINTS",
    "add_player",
    "add_team",
    "cancel_match",
    "cancellation_refund_cents",
    "finish_match",
    "league_points",
    "league_table",
    "match_fee_cents",
    "match_position",
    "matches_by_surface",
    "player_position",
    "recent_goals",
    "record_goal",
    "schedule_match",
    "start_match",
    "team_position",
    "void_goal",
)


def finish_void_cancel_delegates(
    finish_match: Callable[..., Any],
    void_goal: Callable[..., Any],
    cancel_match: Callable[..., Any],
) -> tuple[
    Callable[[Context, Args], Any],
    Callable[[Context, Args], Any],
    Callable[[Context, Args], Any],
]:
    """Finish, void, and cancel delegate handlers club slices share."""
    return (
        delegate(finish_match, "id:int"),
        delegate(void_goal, "id:int"),
        delegate(cancel_match, "id:int", "cancelled_at"),
    )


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
