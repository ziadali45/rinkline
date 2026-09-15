"""CLI dispatch: authenticate, authorise, run, audit — in that order.

Usage: ``rinkline <noun> <verb> [--db PATH] [--actor NAME]
[--option value ...] [--]``. A bare ``--`` ends option parsing:
every token after it is a positional, never an option or an
option value. ``--db``/``--actor`` fall back to
``RINKLINE_DB``/``RINKLINE_ACTOR``. The authentication token comes
only from ``RINKLINE_TOKEN`` and a new actor's chosen token only
from ``RINKLINE_NEW_TOKEN``: a token on the command line is visible
in process listings and shell history, so ``--token`` and
``--new-token`` are refused rather than honoured. The very first actor is bootstrapped with
``rinkline actors add`` on an empty registry, and only while
``RINKLINE_ALLOW_BOOTSTRAP=1`` is set in the environment, the
token secret is set (>=16 chars), and the first actor's chosen
token is supplied via ``RINKLINE_NEW_TOKEN`` (never argv); after
that, admin only. An empty registry alone never grants an
unauthenticated admin, and a bootstrap missing the secret or the
chosen token is refused rather than minting a printed token.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from typing import Any

from rinkline.auth import (
    Actor,
    authenticate,
    require_permission,
)
from rinkline.cli_registry import COMMANDS, SPECS
from rinkline.commands import Context
from rinkline.db import connect
from rinkline.errors import (
    ConfigError,
    InternalError,
    RinklineError,
    StorageError,
    ValidationError,
)
from rinkline.observability import (
    configure_logging,
    init_sentry,
    record_audit,
)
from rinkline.store import Store

_GLOBALS = ("db", "actor")


def parse_argv(argv: list[str]) -> tuple[str, dict[str, str]]:
    """Split argv into ``"<noun> <verb>"`` and an options dict.

    A bare ``--`` ends option parsing: tokens after it are
    positionals even when they look like options, and a second
    ``--`` is a literal positional. The token refusal is checked
    over the whole argv first, so ``--`` can never smuggle a
    ``--token``/``--new-token`` (in either spelling) past it.
    """
    if any(
        token in ("--token", "--new-token") or token.startswith(("--token=", "--new-token="))
        for token in argv
    ):
        raise ValidationError(
            "tokens on the command line are refused: they leak into process "
            "listings and shell history; set RINKLINE_TOKEN (and "
            "RINKLINE_NEW_TOKEN for a chosen new token) in the environment"
        )
    positionals: list[str] = []
    options: dict[str, str] = {}
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--":
            positionals.extend(argv[index + 1 :])
            break
        if token.startswith("--"):
            key = token[2:].replace("-", "_")
            if index + 1 >= len(argv) or argv[index + 1].startswith("--"):
                options[key] = "true"
                index += 1
            else:
                options[key] = argv[index + 1]
                index += 2
        else:
            positionals.append(token)
            index += 1
    if len(positionals) != 2:
        raise ValidationError("usage: rinkline <noun> <verb> [--option value ...] [--]")
    return f"{positionals[0]} {positionals[1]}", options


def _bootstrap_allowed(conn: sqlite3.Connection, command_name: str) -> bool:
    """First-actor bootstrap: opt-in, empty registry, secret, token.

    The unauthenticated admin exists only while every condition
    holds: ``RINKLINE_ALLOW_BOOTSTRAP=1``, an empty actor registry,
    ``RINKLINE_TOKEN_SECRET`` set (>=16 chars, as authentication
    already requires), and the chosen first token supplied via
    ``RINKLINE_NEW_TOKEN`` in the environment, never argv. When
    the opt-in and empty registry hold but the secret or chosen
    token is missing, bootstrap is refused with a typed config
    error instead of falling through or minting a printed token:
    whoever can set the opt-in must also prove they hold the
    deployment secret and choose the credential deliberately.
    """
    if command_name != "actors add":
        return False
    if os.environ.get("RINKLINE_ALLOW_BOOTSTRAP") != "1":
        return False
    count = int(conn.execute("SELECT COUNT(*) FROM actors").fetchone()[0])
    if count != 0:
        return False
    if len(os.environ.get("RINKLINE_TOKEN_SECRET", "")) < 16:
        raise ConfigError(
            "bootstrap refused: RINKLINE_TOKEN_SECRET must be set "
            "(>=16 chars) while creating the first actor"
        )
    if not os.environ.get("RINKLINE_NEW_TOKEN"):
        raise ConfigError(
            "bootstrap refused: set RINKLINE_NEW_TOKEN in the "
            "environment to the chosen first token (never argv)"
        )
    return True


def run(argv: list[str]) -> Any:
    """Execute one command and return its output (raises RinklineError)."""
    command_name, options = parse_argv(argv)
    command = COMMANDS.get(command_name)
    if command is None:
        known = ", ".join(sorted(COMMANDS))
        raise ValidationError(f"unknown command {command_name!r}; known: {known}")
    db_path = options.pop("db", "") or os.environ.get("RINKLINE_DB", "rinkline.db")
    actor_name = options.pop("actor", "") or os.environ.get("RINKLINE_ACTOR")
    token = os.environ.get("RINKLINE_TOKEN")
    conn = connect(db_path)
    try:
        store = Store(conn, SPECS)
        # Authentication and authorisation failures are audited too:
        # a refused token or an under-privileged actor is exactly
        # the event the log exists for. The claimed name is recorded
        # (or "unauthenticated"), never the token.
        claimed = actor_name or "unauthenticated"
        try:
            if _bootstrap_allowed(conn, command_name):
                actor = Actor(id=0, name="bootstrap", role="admin")
            else:
                actor = authenticate(conn, actor_name, token)
                require_permission(actor, command_name)
        except RinklineError as exc:
            record_audit(conn, claimed, command_name, "error", exc.code)
            raise
        ctx = Context(conn=conn, store=store, actor=actor)
        try:
            # The handler's writes and its ok audit row commit in
            # one store transaction: an actor created (or any record
            # written) and the audit row describing it land together
            # or not at all. On failure the transaction has rolled
            # back before the error audit below is recorded, so the
            # failure row persists without the refused writes.
            with store.transaction():
                result = command.handler(ctx, options)
                record_audit(conn, actor.name, command_name, "ok")
        except RinklineError as exc:
            record_audit(conn, actor.name, command_name, "error", exc.code)
            raise
        except sqlite3.Error as exc:
            # A storage failure is still an audited, typed failure:
            # it must not escape as a bare traceback with no audit
            # row, and the raw SQLite text (table and constraint
            # internals) stays in the chained cause for logs, never
            # in the rendered message. Integrity failures on store
            # writes are already mapped to typed errors there; this
            # is the backstop for every other database failure.
            record_audit(conn, actor.name, command_name, "error", "storage")
            raise StorageError(f"database error during {command_name}") from exc
        except Exception as exc:
            # Anything else is a bug, not an operator error: audit
            # it, log the type for Sentry, and render a typed
            # internal error instead of leaking a traceback (whose
            # frames and values do not belong on a terminal).
            record_audit(conn, actor.name, command_name, "error", "internal")
            configure_logging().error(
                "command_internal_error",
                command=command_name,
                actor=actor.name,
                error_type=type(exc).__name__,
            )
            raise InternalError(f"internal error during {command_name}") from exc
        configure_logging().info(
            "command_ok", command=command_name, actor=actor.name, role=actor.role
        )
        return result
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    init_sentry()
    try:
        result = run(list(sys.argv[1:] if argv is None else argv))
    except RinklineError as exc:
        print(exc.render(), file=sys.stderr)
        return exc.exit_code
    if isinstance(result, str):
        sys.stdout.write(result)
    else:
        print(json.dumps(result, indent=2, sort_keys=True, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
