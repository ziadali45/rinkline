"""Foundation: db perms, migrations, auth fail-closed, permission pin,
health/metrics, Sentry scrubbing, command reference, duplication gate."""

from __future__ import annotations

import os
import sqlite3
import stat
from pathlib import Path

import pytest

from rinkline import observability
from rinkline.auth import (
    PERMISSION_MAP,
    Actor,
    assert_permission_map,
    authenticate,
    create_actor,
    hash_token,
    require_permission,
    verify_token,
)
from rinkline.cli import main, parse_argv, run
from rinkline.cli_registry import COMMANDS
from rinkline.dates import normalise_ts, parse_ts
from rinkline.db import MIGRATIONS, connect, schema_version
from rinkline.errors import (
    AuthError,
    ConfigError,
    MigrationError,
    PermissionDeniedError,
    ValidationError,
)

ROOT = Path(__file__).resolve().parent.parent


def test_database_file_is_owner_only(db_path: Path) -> None:
    connect(db_path).close()
    assert stat.S_IMODE(os.stat(db_path).st_mode) == 0o600


def test_migrations_apply_in_order_and_are_idempotent(conn: sqlite3.Connection) -> None:
    assert [m.version for m in MIGRATIONS] == sorted(m.version for m in MIGRATIONS)
    assert schema_version(conn) == MIGRATIONS[-1].version
    connect(":memory:").close()  # fresh db migrates cleanly too


def test_altered_migration_history_is_refused(db_path: Path) -> None:
    conn = connect(db_path)
    conn.execute("UPDATE schema_migrations SET checksum = 'tampered' WHERE version = 2")
    conn.commit()
    conn.close()
    with pytest.raises(MigrationError, match="altered"):
        connect(db_path)


def test_unknown_future_migration_is_refused(db_path: Path) -> None:
    conn = connect(db_path)
    future = MIGRATIONS[-1].version + 1000
    conn.execute(
        "INSERT INTO schema_migrations VALUES (?, 'from_the_future', 'x', '2026-01-01T00:00:00Z')",
        (future,),
    )
    conn.commit()
    conn.close()
    with pytest.raises(MigrationError, match=f"unknown migration {future}"):
        connect(db_path)


def test_token_hash_is_scrypt_and_verifies() -> None:
    stored = hash_token("correct horse battery")
    assert stored.startswith("scrypt$")
    assert "correct horse" not in stored
    assert verify_token("correct horse battery", stored)
    assert not verify_token("wrong horse battery", stored)


def test_auth_fails_closed_without_secret(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    create_actor(conn, "ada", "admin", token="ada-token-123456")
    monkeypatch.delenv("RINKLINE_TOKEN_SECRET")
    with pytest.raises(ConfigError, match="RINKLINE_TOKEN_SECRET"):
        authenticate(conn, "ada", "ada-token-123456")
    with pytest.raises(ConfigError):
        create_actor(conn, "bob", "viewer", token="bob-token-123456")


def test_auth_rejects_missing_unknown_inactive_and_wrong(conn: sqlite3.Connection) -> None:
    create_actor(conn, "ada", "admin", token="ada-token-123456")
    for name, token in [(None, "x"), ("ada", None), ("ghost", "ada-token-123456")]:
        with pytest.raises(AuthError):
            authenticate(conn, name, token)
    with pytest.raises(AuthError, match="invalid token"):
        authenticate(conn, "ada", "not-the-token-123")
    conn.execute("UPDATE actors SET active = 0 WHERE name = 'ada'")
    conn.commit()
    with pytest.raises(AuthError, match="inactive"):
        authenticate(conn, "ada", "ada-token-123456")


def test_permission_map_pinned_both_directions() -> None:
    assert set(PERMISSION_MAP) == set(COMMANDS)
    assert_permission_map(set(COMMANDS))  # exact match passes
    with pytest.raises(ConfigError, match="drift"):
        assert_permission_map(set(COMMANDS) | {"sheets explode"})
    with pytest.raises(ConfigError, match="drift"):
        assert_permission_map(set(COMMANDS) - {"sheets list"})


def test_role_ranking_and_unknown_command_denied() -> None:
    viewer = Actor(id=1, name="vic", role="viewer")
    assert viewer.can("sheets list")
    assert not viewer.can("sheets add")
    assert not viewer.can("sheets explode")  # unmapped: fail closed
    with pytest.raises(PermissionDeniedError, match="needs manager"):
        require_permission(viewer, "sheets add")
    with pytest.raises(PermissionDeniedError, match="no permission rule"):
        require_permission(viewer, "sheets explode")


def test_cli_bootstrap_then_permission_enforced(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RINKLINE_DB", str(db_path))
    # Bootstrap needs the explicit opt-in as well as an empty registry.
    with pytest.raises(AuthError):
        run(["actors", "add", "--name", "ada", "--role", "admin"])
    monkeypatch.setenv("RINKLINE_ALLOW_BOOTSTRAP", "1")
    monkeypatch.setenv("RINKLINE_NEW_TOKEN", "ada-token-123456")
    created = run(["actors", "add", "--name", "ada", "--role", "admin"])
    monkeypatch.delenv("RINKLINE_NEW_TOKEN")
    assert created["role"] == "admin"
    # Registry no longer empty: unauthenticated add must fail.
    with pytest.raises(AuthError):
        run(["actors", "add", "--name", "eve", "--role", "admin"])
    # Viewer cannot add sheets even with a valid token.
    monkeypatch.setenv("RINKLINE_TOKEN", "ada-token-123456")
    monkeypatch.setenv("RINKLINE_NEW_TOKEN", "vic-token-123456")
    run(["actors", "add", "--name", "vic", "--role", "viewer", "--actor", "ada"])
    monkeypatch.delenv("RINKLINE_NEW_TOKEN")
    monkeypatch.setenv("RINKLINE_TOKEN", "vic-token-123456")
    with pytest.raises(PermissionDeniedError):
        run(
            [
                "sheets",
                "add",
                "--name",
                "X",
                "--length-m",
                "60",
                "--width-m",
                "30",
                "--current-thickness-mm",
                "35",
                "--actor",
                "vic",
            ]
        )


def test_cli_token_on_argv_is_refused() -> None:
    with pytest.raises(ValidationError, match="RINKLINE_TOKEN"):
        parse_argv(["system", "health", "--token", "secret-token-123"])
    with pytest.raises(ValidationError, match="RINKLINE_NEW_TOKEN"):
        parse_argv(["actors", "add", "--name", "ada", "--new-token", "secret-token-123"])


def test_cli_double_dash_ends_option_parsing() -> None:
    assert parse_argv(["--", "system", "health"]) == ("system health", {})
    assert parse_argv(["system", "health", "--"]) == ("system health", {})
    assert parse_argv(["system", "health", "--at", "2027-01-01", "--"]) == (
        "system health",
        {"at": "2027-01-01"},
    )
    # After --, option-looking tokens are positionals, so an extra
    # one is a usage error rather than a silently honoured option.
    with pytest.raises(ValidationError, match="usage"):
        parse_argv(["system", "health", "--", "--at", "2027-01-01"])
    with pytest.raises(ValidationError, match="usage"):
        parse_argv(["--", "system", "health", "--"])
    # The token refusal spans the whole argv: -- cannot smuggle a
    # token option past it, in either spelling or position.
    for argv in (
        ["system", "health", "--", "--token", "secret-token-123"],
        ["--token", "secret-token-123", "--", "system", "health"],
        ["system", "health", "--token=secret-token-123"],
        ["actors", "add", "--", "--new-token=secret-token-123"],
    ):
        with pytest.raises(ValidationError, match="tokens on the command line"):
            parse_argv(argv)


def test_cli_unknown_command_and_bad_usage() -> None:
    with pytest.raises(ValidationError, match="unknown command"):
        run(["sheets", "explode"])
    with pytest.raises(ValidationError, match="usage"):
        parse_argv(["sheets"])


def test_health_and_metrics(conn: sqlite3.Connection) -> None:
    report = observability.health(conn)
    assert report["status"] == "ok"
    assert report["schema_version"] == MIGRATIONS[-1].version
    observability.record_audit(conn, "ada", "sheets list", "ok")
    text = observability.render_metrics(conn)
    assert "# TYPE rinkline_records gauge" in text
    assert 'rinkline_records{table="ice_sheets"} 0' in text
    assert 'rinkline_commands_total{command="sheets list",outcome="ok"} 1' in text
    assert "rinkline_open_incidents 0" in text


def test_sentry_is_env_only_and_scrubs() -> None:
    assert observability.init_sentry() is False  # no DSN in test env
    dirty = {
        "token": "abc",
        "nested": {"Authorization": "Bearer x", "keep": 1},
        "items": [{"password": "p"}],
    }
    assert observability.scrub(dirty) == {
        "token": "[redacted]",
        "nested": {"Authorization": "[redacted]", "keep": 1},
        "items": [{"password": "[redacted]"}],
    }


def test_dates_normalise_offsets_and_reject_naive() -> None:
    assert normalise_ts("2026-12-26T20:00:00+02:00") == "2026-12-26T18:00:00Z"
    assert normalise_ts("2026-12-26") == "2026-12-26T00:00:00Z"
    with pytest.raises(ValidationError, match="timezone"):
        parse_ts("2026-12-26T20:00:00")
    with pytest.raises(ValidationError, match="ISO-8601"):
        parse_ts("next friday-ish")


def test_command_reference_is_pinned() -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "gen_ref", ROOT / "scripts" / "generate_command_reference.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    on_disk = (ROOT / "docs" / "command-reference.md").read_text(encoding="utf-8")
    assert on_disk == module.render()
    for name in COMMANDS:
        assert f"rinkline {name}" in on_disk


def test_duplication_ceilings_are_the_agreed_ones() -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location("dup", ROOT / "scripts" / "duplication.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.CEILING_PERCENT == 12.0
    assert module.CEILING_BLOCK_REPEATS == 5
    percent, repeats, _total = module.measure()
    assert percent <= 14.5
    assert repeats <= 3


def test_main_exit_codes(db_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RINKLINE_DB", str(db_path))
    monkeypatch.setenv("RINKLINE_ALLOW_BOOTSTRAP", "1")
    monkeypatch.setenv("RINKLINE_NEW_TOKEN", "ada-token-123456")
    assert main(["actors", "add", "--name", "ada", "--role", "admin"]) == 0
    monkeypatch.delenv("RINKLINE_NEW_TOKEN")
    monkeypatch.setenv("RINKLINE_TOKEN", "ada-token-123456")
    assert main(["system", "health", "--actor", "ada"]) == 0
    monkeypatch.setenv("RINKLINE_TOKEN", "wrong-token-999")
    assert main(["system", "health", "--actor", "ada"]) == 5
    assert main(["bogus", "command"]) == 2


def test_version_matches_pyproject() -> None:
    import tomllib

    from rinkline import __version__

    with (ROOT / "pyproject.toml").open("rb") as handle:
        declared = tomllib.load(handle)["project"]["version"]
    assert __version__ == declared
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    section = changelog.split(f"## {declared}", 1)[1].split("\n## ", 1)[0]
    assert section.count("### Added") == 1


def test_bootstrap_refuses_without_secret_or_chosen_token(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RINKLINE_DB", str(db_path))
    monkeypatch.setenv("RINKLINE_ALLOW_BOOTSTRAP", "1")
    argv = ["actors", "add", "--name", "ada", "--role", "admin"]
    # No chosen token in the environment: refused, nothing minted.
    monkeypatch.delenv("RINKLINE_NEW_TOKEN", raising=False)
    with pytest.raises(ConfigError, match="RINKLINE_NEW_TOKEN"):
        run(argv)
    monkeypatch.setenv("RINKLINE_NEW_TOKEN", "")
    with pytest.raises(ConfigError, match="RINKLINE_NEW_TOKEN"):
        run(argv)
    # Chosen token present but secret missing or short: refused.
    monkeypatch.setenv("RINKLINE_NEW_TOKEN", "ada-token-123456")
    monkeypatch.delenv("RINKLINE_TOKEN_SECRET")
    with pytest.raises(ConfigError, match="RINKLINE_TOKEN_SECRET"):
        run(argv)
    monkeypatch.setenv("RINKLINE_TOKEN_SECRET", "too-short")
    with pytest.raises(ConfigError, match="RINKLINE_TOKEN_SECRET"):
        run(argv)
    # Happy path: opt-in + secret + chosen token creates the admin,
    # and that exact token then authenticates.
    monkeypatch.setenv("RINKLINE_TOKEN_SECRET", "test-secret-at-least-16-chars")
    created = run(argv)
    assert created["name"] == "ada"
    assert created["role"] == "admin"
    monkeypatch.delenv("RINKLINE_NEW_TOKEN")
    monkeypatch.setenv("RINKLINE_TOKEN", "ada-token-123456")
    assert run(["system", "health", "--actor", "ada"])["status"] == "ok"
    # Registry populated: bootstrap no longer applies even with all
    # three environment conditions still set.
    monkeypatch.setenv("RINKLINE_NEW_TOKEN", "eve-token-123456")
    monkeypatch.delenv("RINKLINE_TOKEN")
    with pytest.raises(AuthError):
        run(["actors", "add", "--name", "eve", "--role", "admin"])


def test_actors_add_token_is_the_single_disclosure(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RINKLINE_DB", str(db_path))
    monkeypatch.setenv("RINKLINE_ALLOW_BOOTSTRAP", "1")
    monkeypatch.setenv("RINKLINE_NEW_TOKEN", "ada-token-123456")
    run(["actors", "add", "--name", "ada", "--role", "admin"])
    monkeypatch.delenv("RINKLINE_NEW_TOKEN")
    monkeypatch.setenv("RINKLINE_TOKEN", "ada-token-123456")
    # No chosen token: one is minted and the command output is its
    # single disclosure, so the operator can hand it over once.
    created = run(["actors", "add", "--name", "vic", "--role", "viewer", "--actor", "ada"])
    token = created["token"]
    assert isinstance(token, str) and len(token) >= 12
    conn = connect(db_path)
    try:
        assert authenticate(conn, "vic", token).role == "viewer"
        stored = conn.execute("SELECT token_hash FROM actors WHERE name = 'vic'").fetchone()[0]
        assert stored != token and token not in stored
        audit_text = " ".join(
            str(value) for row in conn.execute("SELECT * FROM audit_log") for value in tuple(row)
        )
        assert token not in audit_text
    finally:
        conn.close()
    # Nothing later re-discloses it: listing and audit stay clean.
    listed = run(["actors", "list", "--actor", "ada"])
    assert token not in str(listed)
    assert all("token" not in row for row in listed)
    audited = run(["system", "audit", "--actor", "ada"])
    assert token not in str(audited)
