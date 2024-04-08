"""Structured logging: an allowlist shadow of what the CLI did.

Stdout is the product; logs go to stderr or a file. Events carry only
enumerated fields (actor, action, entity, ids, command, exit status,
duration) — never names, emails, titles, notes, reasons, amounts, SQL,
or audit ``detail``. Mutation events are queued by the store and
flushed only after the outermost transaction commits, so a rolled-back
mutation is never announced.
"""

from __future__ import annotations

import json
import logging
import secrets
import sys
from datetime import datetime, timezone

from kilnkeeper.config import Config
from kilnkeeper.errors import EnvironmentError_

logger = logging.getLogger("kilnkeeper")
logger.addHandler(logging.NullHandler())
logger.propagate = False

# Fixed field order so grep/awk habits work in both formats.
_FIELD_ORDER = (
    "command",
    "subcommand",
    "actor",
    "action",
    "entity",
    "entity_id",
    "error_code",
    "exit_status",
    "duration_ms",
    "schema_version",
    "created",
    "from_version",
    "to_version",
    "status",
    "checks_failed",
    "checks_warned",
    "window_days",
)


def _timestamp(record: logging.LogRecord) -> str:
    moment = datetime.fromtimestamp(record.created, tz=timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _fields(record: logging.LogRecord) -> dict[str, object]:
    raw = getattr(record, "event_fields", {})
    fields = raw if isinstance(raw, dict) else {}
    return {name: fields[name] for name in _FIELD_ORDER if name in fields}


class JsonFormatter(logging.Formatter):
    """One JSON object per line, allowlisted fields only."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "ts": _timestamp(record),
            "level": record.levelname,
            "event": record.getMessage(),
            "run_id": getattr(record, "run_id", ""),
        }
        payload.update(_fields(record))
        return json.dumps(payload, separators=(",", ":"), sort_keys=False)


class TextFormatter(logging.Formatter):
    """``ts LEVEL event key=value ...`` with the same fields as JSON."""

    def format(self, record: logging.LogRecord) -> str:
        parts = [
            _timestamp(record),
            record.levelname,
            record.getMessage(),
            f"run_id={getattr(record, 'run_id', '')}",
        ]
        parts.extend(f"{name}={value}" for name, value in _fields(record).items())
        return " ".join(parts)


class _RunIdFilter(logging.Filter):
    def __init__(self, run_id: str) -> None:
        super().__init__()
        self._run_id = run_id

    def filter(self, record: logging.LogRecord) -> bool:
        record.run_id = self._run_id
        return True


def configure_logging(config: Config) -> str:
    """Install one handler on the kilnkeeper logger; returns the run id.

    Idempotent: repeated calls replace the handler instead of stacking.
    An unwritable log file fails here, before the database is opened.
    """
    run_id = secrets.token_hex(3)
    handler: logging.Handler
    if config.log_file is not None:
        try:
            handler = logging.FileHandler(config.log_file, encoding="utf-8")
        except OSError as exc:
            raise EnvironmentError_(f"cannot open log file {config.log_file}: {exc}") from exc
    else:
        handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(JsonFormatter() if config.log_format == "json" else TextFormatter())
    handler.addFilter(_RunIdFilter(run_id))
    for old in list(logger.handlers):
        logger.removeHandler(old)
        old.close()
    logger.addHandler(handler)
    logger.setLevel(config.log_level)
    logger.propagate = False
    return run_id


def log_event(level: int, event: str, **fields: object) -> None:
    """Emit one allowlisted event; unknown fields are dropped."""
    allowed = {name: value for name, value in fields.items() if name in _FIELD_ORDER}
    logger.log(level, event, extra={"event_fields": allowed})
