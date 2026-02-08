"""Opt-in error tracking via Sentry, off unless a DSN is configured.

Default is offline: with no ``SENTRY_DSN`` in the environment nothing
is initialised and nothing leaves the machine. When a DSN is set,
only unexpected exceptions are reported — typed domain errors
(conflicts, validation) are answers, not bugs, and are never sent.
Events are scrubbed to the same allowlist as structured logging:
command, subcommand and error type only, never member data, SQL or
file paths from local variables.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

from kilnkeeper.errors import KilnkeeperError

try:  # optional extra: pip install .[sentry]
    import sentry_sdk  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - depends on install extras
    sentry_sdk = None

DSN_ENV = "SENTRY_DSN"
_initialized = False


def scrub_event(event: dict[str, object], hint: object = None) -> dict[str, object] | None:
    """Drop everything except exception type and safe tags."""
    exception = event.get("exception")
    values = exception.get("values") if isinstance(exception, dict) else None
    cleaned: list[dict[str, object]] = []
    if isinstance(values, list):
        for value in values:
            if isinstance(value, dict):
                cleaned.append({"type": str(value.get("type", "Error"))})
    tags = event.get("tags")
    safe_tags = (
        {key: tags[key] for key in ("command", "subcommand") if key in tags}
        if isinstance(tags, dict)
        else {}
    )
    return {"exception": {"values": cleaned}, "tags": safe_tags, "level": "error"}


def init_error_tracking(environ: Mapping[str, str] | None = None) -> bool:
    """Initialise Sentry when SENTRY_DSN is set; returns whether active."""
    global _initialized
    env = os.environ if environ is None else environ
    dsn = env.get(DSN_ENV, "").strip()
    if not dsn:
        return False
    if sentry_sdk is None:
        return False
    sentry_sdk.init(
        dsn=dsn,
        send_default_pii=False,
        before_send=scrub_event,
        traces_sample_rate=0.0,
    )
    _initialized = True
    return True


def capture_unexpected(error: BaseException, *, command: str, subcommand: str) -> bool:
    """Report an unexpected exception; typed errors are never sent."""
    if isinstance(error, KilnkeeperError) or not _initialized:
        return False
    if sentry_sdk is None:
        return False
    with sentry_sdk.push_scope() as scope:
        scope.set_tag("command", command)
        scope.set_tag("subcommand", subcommand)
        sentry_sdk.capture_exception(error)
    return True
