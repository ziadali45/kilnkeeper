# Contributing

Kilnkeeper is a Python 3.10+ command-line tool with no runtime
dependencies. The dev toolchain is pinned with uv; CI installs from the
lockfile only, and so should you.

## Setup

```bash
pip install -e .     # creates .venv from uv.lock
uv run kilnkeeper --help
```

`pip install -e .` fails rather than drifting if `pyproject.toml` and
`uv.lock` disagree. When you change dev dependencies, run `uv lock`
and commit the updated lockfile in the same change.

## The gate

Every change must pass all of these before it is committed — the same
commands CI runs:

```bash
ruff format --check .
ruff check .
pytest
mypy          # strict, over src/kilnkeeper
```

Coverage is gated at the measured floor in `pyproject.toml`
(`fail_under`, branch coverage on). Ratchet it up as tests land; never
lower it to make a red build green — a red gate is reported red.

CI additionally runs the test suite on Python 3.10–3.12 across
Ubuntu/macOS/Windows and audits the locked dependencies with
`pip-audit`. Actions are pinned to commit SHAs; Dependabot keeps the
lockfile and actions current.

## How the code is organised

See `docs/architecture.md` for the layering. The short version:

- `src/kilnkeeper/cli/` — thin command modules; parse, call one domain
  function, render, set the exit status. No business rules here.
- Domain modules (`members`, `bookings`, `pieces`, `loads`, `billing`,
  `memberships`, `materials`, `glazes`, `batches`, `glazing`, …) own
  every rule and take the store explicitly. Large domains split at
  real seams — record/read models (`*_model.py`), lifecycle halves,
  money and reporting — with the original module re-exporting the
  public names, so imports stay stable while each file stays small
  enough to review whole.
- `store.py` / `schema.py` — SQLite connection, transactions, audit
  writes, append-only migrations. Never edit a shipped migration; add
  the next one.
- `errors.py`, `money.py`, `timewin.py` — typed errors with stable
  codes, integer-cent money, half-open time windows.

Invariants to preserve: money is integer cents and fractional cents are
refused; stock is integer milligrams and recipe percentages integer
basis points; datetimes are timezone-aware and stored in UTC; windows
are half-open; balances are derived from append-only ledgers, never
stored; every mutation names an `--actor` and writes an audit row in
the same transaction; values are always bound SQL parameters; invalid
input fails loudly with a typed error and the documented exit status
(0 answered, 1 refused, 2 unusable input/environment). Nothing is
deleted — statuses, superseding versions and voided entries carry the
history.

## Tests

- Assert outcomes, not shape: exact cent amounts, error codes, exit
  statuses, state after rollback.
- New domain rules need tests at the domain level and, where a command
  exposes them, through `main()` in text and JSON modes.
- Documented commands must stay true: the README quick start is
  executed by `tests/test_docs_examples.py`, and the command reference
  is checked against the parser's handler registry. If you add a
  command, add it to the README command list and
  `docs/command-reference.md` in the same change.
- Seed test data through domain creators, not raw inserts, wherever
  feasible, so tests exercise the rules they rely on.
- Property tests are seeded and deterministic; keep them that way so
  failures reproduce.

## Commits and releases

- Conventional-commit prefixes (`feat:`, `fix:`, `refactor:`, `test:`,
  `docs:`, `chore:`, `ci:`), one self-contained change per commit, tree
  green at every commit. Decompose at real seams — one rule, command
  or test group at a time where genuinely separable. Empty,
  whitespace-only or typo-only commits are not changes.
- Feature work happens on a branch and merges with `--no-ff`. Deletions
  are first-class: when a refactor replaces code, the old code is
  deleted in the same commit, and dead code is removed rather than
  left for later.
- Versions are semantic; `kilnkeeper.__version__` is the single source
  of truth and packaging reads it from there. Update `CHANGELOG.md`
  (`Unreleased` as you go; cut the version section at release) and tag
  releases `vX.Y.Z`.
- Nothing is published to a package index or registry unless the
  maintainer explicitly decides to; CI proves artifacts build, it does
  not release them.

## Security

Report vulnerabilities privately as described in `SECURITY.md`; do not
attach a real studio database to a report. Remember the model: file
permissions are the access control and `--actor` is attribution, not
authentication — do not add features that pretend otherwise, and do
not add network access or third-party runtime dependencies without a
design discussion first.

Threat-model review checklist for any change that adds a surface:

- New file output: written atomically, owner-only (`0600`), and
  refused if it would overwrite the database itself.
- New log event: allowlisted fields only, no member PII, correlated
  with the audit row of the mutation it describes.
- New charge source: sourced and idempotent, so a retry cannot
  double-charge; refunds mirror the original source.
- New SQL: bound parameters only; identifiers come from the closed
  allowlists in `query.py`, extended deliberately.
- New import/export field: validated strictly on the way in,
  formula-escaped on the way out.
- If any answer changes the model in `SECURITY.md`, update it in the
  same change and tie the claim to a test.
