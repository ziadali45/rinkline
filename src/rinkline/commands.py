"""Command plumbing shared by every CLI noun.

A handler receives a :class:`Context` (store, actor, connection) and the
raw ``--key value`` arguments, and returns JSON-serialisable output.
Argument extraction helpers live here once so slices never re-parse.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from rinkline.auth import Actor
from rinkline.errors import ValidationError
from rinkline.store import Store

Args = Mapping[str, str]
Handler = Callable[["Context", Args], Any]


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


def pick(args: Args, keys: tuple[str, ...]) -> dict[str, str]:
    """Forward only the named options that were actually supplied."""
    return {key: args[key] for key in keys if key in args}
