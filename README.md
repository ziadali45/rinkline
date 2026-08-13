# Rinkline

Operations CLI for a single ice rink: ice sheets and resurfacing,
public sessions and admissions, skate rentals, and safety incidents.
Python 3.12, SQLite storage, no server to babysit.

## Quick start

```bash
pip install -e .
export RINKLINE_TOKEN_SECRET="$(openssl rand -hex 24)"   # >= 16 chars, keep secret
export RINKLINE_DB="$PWD/rinkline.db"

# Bootstrap the first actor: empty registry + explicit opt-in +
# the token secret above + a chosen token in the environment
# (never argv). Missing any one refuses the bootstrap.
RINKLINE_ALLOW_BOOTSTRAP=1 RINKLINE_NEW_TOKEN=<redacted> \
    uv run rinkline actors add --name ada --role admin

export RINKLINE_ACTOR=ada
export RINKLINE_TOKEN=<token from above>

uv run rinkline sheets add --name "Main rink" --length-m 60 --width-m 30 \
    --current-thickness-mm 35
uv run rinkline sessions add --sheet-id 1 --title "Public skate" \
    --starts-at 2026-12-26T18:00:00Z --ends-at 2026-12-26T20:00:00Z \
    --base-price-cents 1200
uv run rinkline sessions admit --session-id 1 --skater-name "Sam" --category child
uv run rinkline system health
```

Output is JSON on stdout (metrics are Prometheus text). Errors go to
stderr as `error: <code>: <message>` with a stable exit code:
validation 2, not-found 3, conflict/transition 4, auth/permission 5,
config/migration 6.

## Concepts

- **Actors and roles.** Every command runs as a named actor with a
  role: `viewer` < `operator` < `manager` < `admin`. Tokens are stored
  only as scrypt hashes keyed by `RINKLINE_TOKEN_SECRET`; without that
  secret the CLI refuses to authenticate at all (fail closed). The
  command-to-role map lives in `rinkline.auth.PERMISSION_MAP` and is
  pinned in both directions against the command registry.
- **One shared store.** Validation, uniqueness, immutability, and
  status transitions are implemented once in `rinkline.store`. Domain
  slices declare a spec and add only their own rules as hooks:
  ice-thickness bands and flood volumes (sheets), area-derived
  capacity and category pricing (sessions), EU half-size sizing and
  late fees (rentals), severity-driven follow-up (incidents).
- **Migrations are append-only.** Each applied migration records a
  checksum; editing shipped migration SQL makes the database refuse
  to open. The database file is created mode `0600`.
- **Timestamps** are stored as UTC ISO-8601 (`...Z`). Input may carry
  an offset; naive datetimes are rejected rather than guessed.
- **Observability.** Structured JSON logs (structlog) to stderr with
  credential-looking keys scrubbed, an audit row per command
  (including authentication and permission failures; read or prune
  it with the admin-only `system audit` / `system audit-prune`),
  `system health`, and Prometheus text from `system metrics`.
  Sentry activates only when `SENTRY_DSN` is set in the environment
  and the optional `sentry` extra is installed; events are scrubbed
  before sending.

## Commands

See [docs/command-reference.md](docs/command-reference.md) — generated
from the live registry and pinned by a test, so it cannot drift.

## Development

```bash
pip install -e .
ruff check src tests scripts
ruff format --check src tests scripts
mypy
uv run python scripts/duplication.py   # ceilings: 16.0% / 5 repeats
pytest
uv run python scripts/generate_command_reference.py  # after command changes
```

Layout: `src/rinkline/` holds the foundation modules (`errors`,
`dates`, `db`, `store` with its `store_reads`, `store_writes`,
`store_aggregates`, and `store_league` companions, `auth`,
`observability`, `commands`, `cli`) and the registry that wires
everything together: `slice_registry` and `slice_registry_plant_clubs`
name every domain slice in order, and `cli_registry` loads them,
refusing a duplicate slice, a table claimed twice, a command
registered twice, or a permission map that drifts from the
registry in either direction. At v0.6.0 that registry holds 278
slices declaring 1,130 tables and 4,127 commands, from the rink
core (`sheets`, `sessions`, `rentals`, `incidents`, `security`)
through plant, programme, retail, and people slices to the club
and community slices; [docs/command-reference.md](docs/command-reference.md)
is the generated catalogue of that whole surface, with each
command's minimum role and options, pinned to the live registry
by a test. Each slice is one registry module declaring `SPECS`
and `COMMANDS`, split at a real seam where it grows: a `_domain`
module for constants, validators, and specs, a `_services`
module for transactional logic over the shared store, and a
`_reports` module for read-only summaries that aggregate in SQL.
Schema history lives in the append-only `migrations*` modules,
applied in version order and checksum-pinned. Tests under
`tests/` mirror the slices and assert each slice's unique rules
exactly, including the failure cases, against a real on-disk
SQLite database.

## Install

Python 3.12 and [uv](https://docs.astral.sh/uv/) are the only
requirements. `pip install -e .` creates the environment from the
committed lockfile; the optional `sentry` extra
(`pip install -e . --extra sentry`) enables error reporting when
`SENTRY_DSN` is set.

## Environment

| Variable | Purpose |
| --- | --- |
| `RINKLINE_DB` | SQLite database path (created mode `0600`) |
| `RINKLINE_ACTOR` | Default actor name for commands |
| `RINKLINE_TOKEN` | The actor's token; never accepted as a flag |
| `RINKLINE_NEW_TOKEN` | Chosen token for `actors add` (required at bootstrap); never a flag |
| `RINKLINE_TOKEN_SECRET` | Keys the stored token hashes; required |
| `RINKLINE_ALLOW_BOOTSTRAP` | `1` only while creating the first actor; also needs the secret and `RINKLINE_NEW_TOKEN` |
| `SENTRY_DSN` | Optional error reporting destination |

See `.env.example` for the same list with placeholders. Real
secrets belong in the environment or a secret manager, never in
the repository.

## Architecture

The CLI dispatches `rinkline <noun> <verb>` through one registry.
Foundation modules own the cross-cutting rules exactly once:
`errors` (typed failures with stable exit codes), `dates` (UTC
timestamps, naive input refused), `db` (connection, append-only
checksum-pinned migrations), `store` (spec-driven validation,
uniqueness, immutability, status transitions, savepoint
transactions), `auth` (scrypt token hashes, fail-closed
authentication, the permission map pinned against the registry in
both directions), `commands` (argument handling and the shared
handler shapes), and `observability` (structured logs, audit rows,
health, Prometheus metrics).

Each domain slice is one module declaring its tables as specs,
its unique rules as validation hooks that run inside the write
transaction, service functions over the store, and CLI handlers
that only parse and delegate. Larger slices split at a real seam
into a companion module (for example `parties` keeps bookings and
guests while `parties_hosts` owns rosters, swaps, feedback, and
follow-up calls). Money is integer cents, measurements carry
their unit in the field name (`_grams`, `_mm`, `_tenths_c`,
`_bps`), and every date a rule depends on is an explicit operator
input rather than the wall clock.

## API

There is no HTTP API; the command registry is the interface.
Every command prints JSON on stdout (metrics are Prometheus
text), errors go to stderr as `error: <code>: <message>`, and
[docs/command-reference.md](docs/command-reference.md) lists each
command with its minimum role and options, generated from the
live registry and pinned by a test.

## Test

```bash
ruff check src tests scripts
ruff format --check src tests scripts
mypy
uv run python scripts/duplication.py
pytest
```

Tests run against a real on-disk SQLite database with one actor
per role, assert exact units and the failure cases, and check
that sensitive commands refuse lower roles.

## Deploy

The rink runs one process against one database file, so
deployment is a wheel plus a volume: CI builds the wheel on tags
and publishes it as a release artifact, and `docker-compose.yml`
runs the same image with the database on a named volume. Back up
the database file; migrations apply themselves on open and refuse
a tampered history.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for the slice contract and
the gates, [SECURITY.md](SECURITY.md) for the threat model, and
[CHANGELOG.md](CHANGELOG.md) for what changed per release. In
short: add a slice as one module plus its migration, permission
groups, tests, and a regenerated command reference; keep files
under 500 lines, factor shared shapes into `commands` instead of
copying them, never raise the duplication ceilings, and never
edit a shipped migration — append the next version.
