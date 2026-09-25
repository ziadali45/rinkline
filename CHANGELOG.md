# Changelog

All notable changes to Rinkline are recorded here, newest first.
The format follows Keep a Changelog; versions follow semantic
versioning once 1.0 ships. Schema migrations are append-only, so
an upgrade never needs a downgrade path — but take a database
file copy before upgrading anyway (see `SECURITY.md`).

## Unreleased

### Fixed

- Whole-table Python filtering in creche, access-key, and
  lost-property reports now bounds candidates in SQL; angling due
  reports batch their lookups instead of querying per row.
- The CLI parser honours `--` as end-of-options, with the token
  refusal spanning the whole argv.
- A test now pins every shipped migration's rendered SQL to its
  checksum, and restricted-zone key issue derives its floor from
  the permission map instead of an inline role list.

## 0.6.0 - 2026-09-02

### Added

- Community slices through migration 314 and shared club
  fixture helpers in the store layer.


## 0.5.0 - 2026-04-03

### Added

- Community slices through migration 302 and grouped quantity
  totals in the store aggregates.


## 0.4.0 - 2025-10-15

### Added

- Community slices through migration 289, SQL pushdown for
  payroll and rentals, hardened fail-closed bootstrap, and
  per-slice test files throughout.


## 0.3.0 - 2025-03-26

### Added

- Community slices through migration 273 (clubs, studios and
  workshops sharing the venue), SQL pushdown for air-quality and
  refrigeration readings, and per-slice test files replacing the
  grouped catch-all suites.
- Seven venue slices: broomball (teams, fixtures, loaned kit),
  jumbotron (LED boards, sponsor spots, faults), cloakroom
  (tagged property and unclaimed disposal), apiary (roof hives,
  mite counts, honey), radon (long measurements and
  remediation), vaccination clinic (batches, cold chain, doses),
  and fireworks (displays, fallout lines, misfires), with
  migrations 236-242.

### Changed

- `incidents list --min-severity` now filters in SQL before the
  page limit instead of filtering the returned page in Python,
  which silently under-reported severe incidents.
- Snowpit balances and summaries, incident overdue actions, and
  league roster, reschedule, and withdraw checks aggregate or
  filter in SQL instead of loading whole tables.
- Actor creation and deactivation join the caller's transaction
  under a savepoint, and a command's writes and its ok audit row
  commit together; neither commits on its own any more.
- The largest service modules split their constants, pure rules,
  validators, and specs into `*_domain` siblings; the service
  functions and re-exported names are unchanged.

## 0.2.0 - 2024-09-16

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

## 0.1.0 - 2024-01-31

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
