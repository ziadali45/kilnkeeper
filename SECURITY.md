# Security

## Reporting

Report suspected vulnerabilities privately to the maintainer (see the
package metadata in `pyproject.toml`) rather than opening a public issue.
Please include the Kilnkeeper version (`kilnkeeper --version`), the exact
command that triggers the problem, and whether a database file is needed
to reproduce it. Do not attach a real studio database: it contains member
names, emails and balances.

## Threat model

Kilnkeeper is a local, single-operator tool. There is no server, no
account system and no network access; all state lives in one SQLite file
the studio owns. The security boundary is therefore the database file
itself:

- **File permissions are the access control.** The database is created
  with owner-only (`0600`) permissions. Anyone who can read the file can
  read every member record and balance; anyone who can write it can
  change them. Protect the file (and its backups) like a cash book.
- **`--actor` is attribution, not authentication.** Every mutation
  requires a non-blank actor name and records it in the audit log, but
  the name is self-asserted: an operator holding the database can
  attribute a change to any name. The audit trail answers "what was
  recorded as happening", not "who provably did it". Studios that need
  stronger guarantees should run Kilnkeeper under separate OS accounts
  per desk and rely on OS-level file ownership.
- **Input is validated, SQL is parameterised.** Values are always bound
  parameters; identifiers never come from callers. Domain rules reject
  malformed input with typed errors instead of silently correcting it,
  and schema CHECK constraints back the invariants a second time.
- **Money cannot double-charge structurally.** System charges carry a
  unique `(source_type, source_id, kind)` key, so a retried booking,
  cancellation or kiln unload cannot bill a member twice.
- **No secrets are stored.** Kilnkeeper holds no passwords, tokens or
  payment credentials. Member emails and balances are the most sensitive
  data present, which is why the file-permission boundary above matters.
  Logs follow the same rule: structured log events carry ids, codes and
  counts from a fixed allowlist, never emails, names, notes or amounts,
  so a log file is safe to attach to a support request. Backups are
  copies of the database and inherit its sensitivity: keep them at
  `0600`, store them where the database itself would be allowed, and
  treat the audit trail inside them as member data.
- **Dependencies:** the runtime has no third-party dependencies. The dev
  toolchain is pinned in `uv.lock`, installed in CI from the lockfile
  only, audited with `pip-audit`, and kept current by Dependabot.

## Threat sketch

| Surface | Threat | Mitigation |
| --- | --- | --- |
| Database file | Theft or tampering by another local user | `0600` permissions; single-file SQLite; backups `0600` with manifests |
| CLI input | Injection through names, notes, search text | Bound SQL parameters everywhere; column allowlists for search |
| Money paths | Double charge on retry, silent clamping | Sourced-charge idempotency; typed errors, never clamp |
| Exports | PII leak, spreadsheet formula execution | `0600` atomic writes; formula-leader cells escaped |
| Logs | Member PII in log lines | Allowlisted event fields only |
| Actor field | Forged attribution | Documented as attribution, not authentication; OS account is the boundary |
| Dependencies | Compromised dev tooling | Locked `uv.lock`, `pip-audit` in CI, Dependabot, SHA-pinned actions |

## Checklist (claims tied to tests)

Each claim above is pinned by a test that runs in CI; if a claim stops
being true, the suite goes red before the docs can lie:

- Database, backup, manifest and export files are created `0600`
  (`tests/test_store.py`, `tests/test_backup.py`,
  `tests/test_exporting.py`).
- Notification exports carry recipients and bodies by design; they
  are written `0600`, formula-escaped for spreadsheets, and audit
  detail for every notify action carries kind, channel and source
  only — never a recipient or a body
  (`tests/test_notifications.py`, `tests/test_notify_transfer.py`).
  Nothing in the package opens a network connection; sending is the
  studio mail tool's job, outside this threat model.
- Log events carry only allowlisted fields, never member PII
  (`tests/test_observability.py`).
- No secret-shaped strings or internal notes are tracked in the repo
  (`tests/test_hygiene.py`).
- Sourced charges are idempotent, so retries cannot double-charge
  (billing and domain tests per charge kind).
- Coverage is enforced in CI at the measured floor (`fail_under` in
  `pyproject.toml`, run by `.github/workflows/ci.yml`), and
  dependencies are audited with `pip-audit` in the same workflow.

New command areas must extend this list when they add a surface (a new
file output, a new log event, a new charge kind), and the threat model
above is re-read whenever a command starts writing outside the
database file.

## Out of scope

Multi-user concurrent access from several machines, network exposure,
and protection against an attacker who already has write access to the
database file or the workstation running Kilnkeeper.
