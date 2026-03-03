"""Actor writes join the caller transaction; shared unit conversions."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from pathlib import Path

import pytest

from rinkline import cli, observability
from rinkline.auth import create_actor, deactivate_actor, list_actors
from rinkline.commands import Context
from rinkline.errors import (
    ConflictError,
    ValidationError,
)
from rinkline.store import Store

Ctx = Callable[[str], Context]


def test_actor_writes_join_caller_transaction(conn: sqlite3.Connection, store: Store) -> None:
    # Created inside a store transaction that rolls back: the actor
    # must not survive on a commit of its own.
    with pytest.raises(ConflictError, match="roll the actor back"), store.transaction():
        create_actor(conn, "temp", "viewer", token="temp-token-123456")
        raise ConflictError("roll the actor back")
    assert list_actors(conn) == []
    actor, _token = create_actor(conn, "ada", "admin", token="ada-token-123456")
    assert actor.name == "ada"
    # Deactivation rolls back with the caller too.
    with pytest.raises(ConflictError, match="keep ada active"), store.transaction():
        deactivate_actor(conn, "ada")
        raise ConflictError("keep ada active")
    assert list_actors(conn)[0]["active"] == 1
    deactivate_actor(conn, "ada")
    assert list_actors(conn)[0]["active"] == 0
    with pytest.raises(ValidationError, match="does not exist"):
        deactivate_actor(conn, "ghost")
    with pytest.raises(ValidationError, match="already exists"):
        create_actor(conn, "ada", "viewer", token="ada-token-123456")


def test_actor_add_and_audit_commit_together(
    db_path: Path, monkeypatch: pytest.MonkeyPatch, conn: sqlite3.Connection
) -> None:
    monkeypatch.setenv("RINKLINE_DB", str(db_path))
    monkeypatch.setenv("RINKLINE_ALLOW_BOOTSTRAP", "1")
    monkeypatch.setenv("RINKLINE_NEW_TOKEN", "ada-token-123456")
    created = cli.run(["actors", "add", "--name", "ada", "--role", "admin"])
    assert created["name"] == "ada"
    rows = observability.audit_rows(conn, limit=500)
    assert [(row["actor"], row["command"], row["outcome"]) for row in rows] == [
        ("bootstrap", "actors add", "ok")
    ]
    assert [row["name"] for row in list_actors(conn)] == ["ada"]


def test_shared_unit_conversions_refuse_fractions() -> None:
    from decimal import Decimal

    from rinkline import units

    assert units.grams_from_kg(Decimal("1.250")) == 1_250
    assert units.ml_from_litres(Decimal("0.450")) == 450
    assert units.watts_from_kw(Decimal("12")) == 12_000
    assert units.tenths_from_celsius(Decimal("-2.5")) == -25
    assert units.bq_from_decimal(Decimal("300")) == 300
    for convert, value in (
        (units.grams_from_kg, Decimal("0.0005")),
        (units.ml_from_litres, Decimal("0.0005")),
        (units.watts_from_kw, Decimal("0.0005")),
        (units.tenths_from_celsius, Decimal("4.55")),
        (units.bq_from_decimal, Decimal("300.5")),
    ):
        with pytest.raises(ValidationError, match="whole"):
            convert(value)
    with pytest.raises(ValidationError, match="must be positive"):
        units.grams_from_kg(Decimal("0"))
    with pytest.raises(ValidationError, match="must be positive"):
        units.ml_from_litres(Decimal("-1"))
