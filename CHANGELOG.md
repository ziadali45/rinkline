# Changelog

All notable changes to Rinkline are recorded here, newest first.
The format follows Keep a Changelog; versions follow semantic
versioning once 1.0 ships. Schema migrations are append-only, so
an upgrade never needs a downgrade path — but take a database
file copy before upgrading anyway (see `SECURITY.md`).

## Unreleased

## 0.2.0 - 2026-12-26

### Added

- `system audit` (admin): read the audit log, newest first, with
  outcome/actor/command filters and a bounded page size.
- `system audit-prune` (admin): delete audit rows older than an
  explicit cutoff, refused when the cutoff is younger than the
  365-day retention floor.
- `SECURITY.md` with the threat model and `CONTRIBUTING.md` with
  the slice contract, split out of the README.

### Changed

- Authentication and permission failures are now audited with the
  claimed actor name; previously only failures inside a command
  handler reached the log.
- Unexpected exceptions inside a command are audited and rendered
  as a typed `internal` error instead of escaping as a bare
  traceback with no audit row.
- Report paths that loaded whole tables to filter or sum in
  Python (concession sales, incident summary, progression
  progress, session summary) now aggregate in SQL with bound
  parameters; outputs are unchanged.
- Store transaction nesting depth is per execution context
  (ContextVar) instead of shared instance state.

## 0.1.0

### Added

- Operations CLI for a single ice rink: ice sheets, sessions,
  rentals, safety, plant, programme, retail, and people slices,
  each declaring a spec, service functions, and CLI commands
  against one shared store.
- Actor registry with scrypt-hashed tokens, fail-closed
  authentication, and a permission map pinned against the command
  registry in both directions.
- Append-only, checksum-pinned migrations; database file mode
  `0600`; structured logging with credential scrubbing, optional
  Sentry, `system health`, and Prometheus `system metrics`.
- Generated command reference pinned to the live registry by a
  test, plus CI running lint, format, strict mypy, the
  duplication gate, tests, and a dependency audit.
