# Kilnkeeper

Kilnkeeper is a command-line operations system for a community ceramics
studio. It tracks members and memberships, bookable studio resources
(pottery wheels, kilns, shelf space), bookings with conflict detection,
the lifecycle of every clay piece from throwing to pickup, kiln loads and
firing programs, glaze recipes and material inventory, firing fees and
member balances, and an audit trail for every mutation.

It is a single-file-database tool: all state lives in one SQLite file the
studio owns, created with owner-only permissions. There is no server, no
account system, and no network access. Every command can emit JSON for
scripting, and exit codes follow a strict contract:

- `0` — the command answered successfully.
- `1` — a negative or partial answer (for example, a booking conflict).
- `2` — unusable input or environment (bad arguments, missing database).

## Quick start

```bash
pip install .
kilnkeeper --db studio.db init
kilnkeeper --db studio.db member add --name "Ada Lovelace" --email ada@example.org --actor front-desk
kilnkeeper --db studio.db resource add --kind wheel --name "Wheel 1" --actor front-desk
kilnkeeper --db studio.db member list
```

Money is always handled as integer USD cents internally; amounts on the
command line are decimal strings such as `12.50`, and fractional cents are
refused rather than rounded.

## Development

```bash
pip install -e ".[dev]"
pytest
ruff check .
ruff format --check .
mypy
```

## Licence

MIT. See [LICENSE](LICENSE).
