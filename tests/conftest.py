"""Shared fixtures: a real on-disk database, actors per role, a sheet."""

from __future__ import annotations

import shutil
import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from rinkline.auth import Actor, hash_token
from rinkline.cli_registry import SPECS
from rinkline.commands import Context
from rinkline.dates import now_text
from rinkline.db import connect
from rinkline.store import Record, Store

SECRET = "test-secret-that-is-long-enough"
_HASH_CACHE: dict[str, str] = {}


@pytest.fixture(autouse=True)
def token_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RINKLINE_TOKEN_SECRET", SECRET)
    monkeypatch.delenv("SENTRY_DSN", raising=False)


@pytest.fixture(scope="session")
def template_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """One fully migrated database, copied per test.

    Applying 314 migrations per test dominated suite time; the
    copy is a real on-disk database with the identical schema,
    and ``connect`` still verifies every checksum on open.
    """
    path = tmp_path_factory.mktemp("template") / "rinkline.db"
    connect(path).close()
    return path


@pytest.fixture()
def db_path(tmp_path: Path, template_db: Path) -> Path:
    path = tmp_path / "rinkline.db"
    shutil.copyfile(template_db, path)
    path.chmod(0o600)
    return path


@pytest.fixture()
def conn(db_path: Path) -> Iterator[sqlite3.Connection]:
    connection = connect(db_path)
    yield connection
    connection.close()


@pytest.fixture()
def store(conn: sqlite3.Connection) -> Store:
    return Store(conn, SPECS)


@pytest.fixture()
def actors(conn: sqlite3.Connection) -> dict[str, Actor]:
    """One actor per role, named ``<role>-one``.

    Token hashes are cached across tests (scrypt is deliberately
    slow); the rows themselves are real rows in the test database,
    and create_actor itself is covered by the foundation tests.
    """
    made: dict[str, Actor] = {}
    stamp = now_text()
    for role in ("viewer", "operator", "manager", "admin"):
        token = f"{role}-token-12345"
        if token not in _HASH_CACHE:
            _HASH_CACHE[token] = hash_token(token, salt=b"rinkline-test-16")
        cursor = conn.execute(
            "INSERT INTO actors (name, role, token_hash, active, created_at, updated_at)"
            " VALUES (?, ?, ?, 1, ?, ?)",
            (f"{role}-one", role, _HASH_CACHE[token], stamp, stamp),
        )
        made[role] = Actor(id=int(cursor.lastrowid or 0), name=f"{role}-one", role=role)
    conn.commit()
    return made


@pytest.fixture()
def ctx_factory(
    conn: sqlite3.Connection, store: Store, actors: dict[str, Actor]
) -> Callable[[str], Context]:
    def make(role: str) -> Context:
        return Context(conn=conn, store=store, actor=actors[role])

    return make


@pytest.fixture()
def sheet(store: Store) -> Record:
    """60x30 m sheet (1800 m², safe capacity 225) at a healthy 35 mm."""
    return store.create(
        "ice_sheets",
        {"name": "Main rink", "length_m": 60, "width_m": 30, "current_thickness_mm": 35},
    )
