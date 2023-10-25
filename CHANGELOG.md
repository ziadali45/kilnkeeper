# Changelog

All notable changes to Kilnkeeper are recorded here. Versions follow
semantic versioning; the version in `kilnkeeper.__version__` is the single
source of truth and packaging reads it from there.

## Unreleased

## 0.2.0 — 2026-12-27

- Complete CLI: booking, piece, firing program and kiln load commands join
  member and resource commands, all with `--json` output and the documented
  exit-code contract.
- CLI split into per-area command modules behind a shared registry.
- README documents every top-level command; a test executes the quick-start
  commands against a fresh database so the docs cannot drift.

## 0.1.0 — 2026-12-26

- Foundation: typed errors with stable codes, exact integer-cent money,
  half-open time windows, SQLite store with append-only migrations,
  transactions and an audit trail.
- Domain: members, bookable resources with maintenance windows, bookings
  with buffered capacity and cancellation fees, clay piece lifecycle,
  firing programs and kiln loads with temperature/capacity/outcome rules.
- CLI with `init`, `member` and `resource` commands.
