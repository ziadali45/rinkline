# Rinkline

Operations CLI for a single ice rink: ice sheets and resurfacing,
public sessions and admissions, skate rentals, and safety incidents.
Python 3.12, SQLite storage, no server to babysit.

## Quick start

```bash
pip install -e .
export RINKLINE_TOKEN_SECRET="$(openssl rand -hex 24)"   # >= 16 chars, keep secret
export RINKLINE_DB="$PWD/rinkline.db"

# Bootstrap the first actor (empty registry + explicit opt-in only).
RINKLINE_ALLOW_BOOTSTRAP=1 uv run rinkline actors add --name ada --role admin
# -> prints a token once; store it somewhere safe.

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
  credential-looking keys scrubbed, an audit row per command,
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

Layout: `src/rinkline/` holds foundation modules (`errors`, `dates`,
`db`, `store`, `auth`, `observability`, `commands`, `cli`) and one
module per domain slice (`sheets`, `sessions`, `rentals`, `incidents`).
Tests mirror the slices and assert each slice's unique rules exactly,
including the failure cases.
