"""Shared fixtures: a real on-disk database, actors per role, a sheet."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from rinkline.auth import Actor, create_actor
from rinkline.cli import SPECS
from rinkline.commands import Context
from rinkline.db import connect
from rinkline.store import Record, Store

SECRET = "test-secret-that-is-long-enough"


@pytest.fixture(autouse=True)
def token_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RINKLINE_TOKEN_SECRET", SECRET)
    monkeypatch.delenv("SENTRY_DSN", raising=False)


@pytest.fixture()
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "rinkline.db"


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
    made: dict[str, Actor] = {}
    for role in ("viewer", "operator", "manager", "admin"):
        actor, _token = create_actor(conn, f"{role}-one", role, token=f"{role}-token-12345")
        made[role] = actor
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
