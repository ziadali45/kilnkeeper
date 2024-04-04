"""Operator configuration: flags over environment over defaults.

Resolved once in the CLI layer; domain modules never read the
environment. Only the variables named in ``ENV_VARS`` are honoured, and
empty values count as unset. Kilnkeeper does not read ``.env`` files:
``.env.example`` documents variables for shells and containers to set.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from kilnkeeper.errors import ValidationError

ENV_VARS = (
    "KILNKEEPER_DB",
    "KILNKEEPER_LOG_LEVEL",
    "KILNKEEPER_LOG_FORMAT",
    "KILNKEEPER_LOG_FILE",
)
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
LOG_FORMATS = ("text", "json")

DEFAULT_DB = "kilnkeeper.db"
DEFAULT_LOG_LEVEL = "WARNING"
DEFAULT_LOG_FORMAT = "text"


@dataclass(frozen=True)
class Config:
    db_path: str
    log_level: str
    log_format: str
    log_file: str | None


def _pick(flag: str | None, environ: Mapping[str, str], var: str, default: str) -> str:
    if flag is not None:
        return flag
    env_value = environ.get(var, "")
    if env_value.strip():
        return env_value.strip()
    return default


def resolve_config(
    *,
    db: str | None = None,
    log_level: str | None = None,
    log_format: str | None = None,
    log_file: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> Config:
    """Resolve configuration; invalid values are refused, never clamped."""
    env: Mapping[str, str] = {} if environ is None else environ
    level = _pick(log_level, env, "KILNKEEPER_LOG_LEVEL", DEFAULT_LOG_LEVEL).upper()
    if level not in LOG_LEVELS:
        raise ValidationError(f"log level must be one of {LOG_LEVELS}, got {level!r}")
    fmt = _pick(log_format, env, "KILNKEEPER_LOG_FORMAT", DEFAULT_LOG_FORMAT).lower()
    if fmt not in LOG_FORMATS:
        raise ValidationError(f"log format must be one of {LOG_FORMATS}, got {fmt!r}")
    chosen_file = _pick(log_file, env, "KILNKEEPER_LOG_FILE", "")
    return Config(
        db_path=_pick(db, env, "KILNKEEPER_DB", DEFAULT_DB),
        log_level=level,
        log_format=fmt,
        log_file=chosen_file or None,
    )
