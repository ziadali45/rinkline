# Contributing

Rinkline grows one domain slice at a time. A slice is one module
in `src/rinkline/` plus its migration, permission groups, tests,
and a regenerated command reference. This file is the contract a
reviewer checks; the README covers running the thing.

## The slice contract

- **Declare, do not re-implement.** Tables are specs
  (`rinkline.store.spec` with the field factories); validation,
  uniqueness, immutability, and status transitions live once in
  the store. A slice adds only its own rules, as validation hooks
  that run inside the write transaction.
- **Service layer, then CLI.** Service functions take the store
  and typed values. Handlers only parse and delegate — use the
  `commands` factories (`creator`, `lister`, `delegate`,
  `registry`, …) instead of hand-writing argument extraction.
  Handlers with a real branch keep a plain function.
- **Exact units, explicit dates.** Money is integer cents.
  Measurements carry their unit in the field name (`_grams`,
  `_mm`, `_tenths_c`, `_bps`). Every date a rule depends on is an
  explicit operator input; nothing reads the wall clock to decide
  a domain outcome, and naive timestamps are refused.
- **Typed errors.** Failures a caller can act on are
  `RinklineError` subclasses with stable codes. Validation that
  can refuse a write runs inside the same transaction as the
  write, so a refused command changes nothing.
- **Bound SQL.** Identifiers come from the declared spec (or are
  literals in the module) and are quoted; values are always bound
  parameters. Reports aggregate in SQL rather than loading whole
  tables to filter or sum in Python.
- **Permissions are deliberate.** Every verb is named in exactly
  one permission group; there are no wildcards. Anything listing
  people, moving money out, or reading registers is `manager` or
  `admin`. The map is pinned against the registry both ways, so
  a missing entry fails at import, not in production.

## Migrations

Append-only and checksum-pinned. Never edit a shipped migration
entry — a database that applied it will refuse to open. Add the
next version in a new or current migrations module, with column
order matching the slice's spec order exactly, and an index for
each foreign key the slice queries by.

## Tests

Tests mirror the slices against a real on-disk SQLite database,
one actor per role. Assert exact numbers (basis points, cents,
grams, deadlines), the failure cases with `pytest.raises`, and
that sensitive commands refuse lower roles. A new slice without
failure-case tests is not done.

## Gates

All of these must pass before review; CI runs the same list:

```bash
pip install -e .
ruff check src tests scripts
ruff format --check src tests scripts
mypy            # strict
uv run python scripts/duplication.py
pytest
uv run python scripts/generate_command_reference.py  # after command changes
```

Keep files under 500 lines (aim near 300; split at a real seam).
Never raise the duplication ceilings to make the gate pass —
factor the shared shape into `commands` or the store instead.
English only in the repository. Conventional commit subjects
(`feat:`, `fix:`, `refactor:`, `test:`, `docs:`), one slice or
one refactor per commit, and a changelog entry under Unreleased
for anything an operator would notice.
