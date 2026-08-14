# Security policy and threat model

## Reporting

Report a suspected vulnerability privately to the rink operator who
deploys Rinkline, with the command, role, and version involved.
Do not open a public issue with a working token, a database file,
or personal data from a register. There is no bug bounty; fixes
ship as a new release with the changelog entry naming the class of
the flaw, not an exploit recipe.

## What Rinkline protects

- **Actor tokens.** Tokens exist only in the operator's environment
  (`RINKLINE_TOKEN`) and as scrypt hashes keyed by
  `RINKLINE_TOKEN_SECRET`. A token on the command line is refused,
  because argv leaks into process listings and shell history.
  Without the secret (or with a short one) authentication fails
  closed; there is no fallback hash. Enrolment is the one
  exception: `actors add` prints the new actor's token in its
  output exactly once — that output is the single disclosure, so
  the operator can hand the token to its owner. The token is
  never written to the audit log, the structured logs, or any
  later command output (`actors list` and `system audit` carry
  no token material), and only its hash is stored; treat the
  enrolment output itself as a secret and do not capture it into
  shared logs or tickets.
- **The database file.** One SQLite file, created and re-chmodded
  `0600`. Whoever can read that file can read every register in
  it, including names; file permissions and disk encryption are
  the deployment's responsibility, not the CLI's.
- **Named registers.** Commands that list people, move money out,
  or read the audit log require `manager` or `admin`. The
  command-to-role map is explicit per verb (no wildcards) and is
  pinned against the live registry at import time, so a new
  command cannot ship without a deliberate role decision.
- **The audit log.** Every command outcome is recorded, including
  authentication and permission failures (claimed actor name,
  never the token) and unexpected internal errors. Reading or
  pruning the log is admin-only. Pruning refuses a cutoff younger
  than the 365-day retention floor, so a mistyped date cannot
  erase the recent record.

## Threats in scope

- A signed-in `viewer` or `operator` trying to read a register or
  move money beyond their role: refused by the permission map
  and audited.
- SQL injection through option values: identifiers are
  whitelisted against the declared spec and quoted; values are
  always bound parameters.
- Credential leakage through logs or Sentry: payloads are scrubbed
  of credential-looking keys before they leave the process, and
  Sentry activates only from the environment.
- Tampered migration history: applied migrations are
  checksum-pinned; a database whose history no longer matches the
  shipped migrations refuses to open.

## Threats out of scope

- An attacker with shell access as the deploying user, or read
  access to the database file or the token secret: Rinkline is a
  single-process CLI with no server boundary to defend.
- Denial of service against the local database file, and physical
  access to the rink office machine.
- The first-actor bootstrap: `RINKLINE_ALLOW_BOOTSTRAP=1` grants an
  unauthenticated admin only while the actor registry is empty,
  `RINKLINE_TOKEN_SECRET` is set (>=16 chars), and the chosen
  first token is supplied via `RINKLINE_NEW_TOKEN` in the
  environment (never argv); missing the secret or the chosen
  token refuses the bootstrap with a config error, and no token
  is minted or printed. It is a deployment footgun if left set
  on a fresh database; unset it immediately after creating the
  first actor.

## Supported versions

Only the latest release is supported. Rinkline is pre-1.0; the
schema migrates forward only, so take a file copy of the database
before upgrading and keep it until the new version has run a full
operating day.
