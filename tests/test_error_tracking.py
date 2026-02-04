from __future__ import annotations

from kilnkeeper.error_tracking import (
    capture_unexpected,
    init_error_tracking,
    scrub_event,
)
from kilnkeeper.errors import ValidationError


def test_offline_by_default() -> None:
    assert init_error_tracking({}) is False
    assert init_error_tracking({"SENTRY_DSN": "  "}) is False
    assert capture_unexpected(RuntimeError("boom"), command="doctor", subcommand="") is False


def test_typed_errors_never_sent() -> None:
    assert capture_unexpected(ValidationError("bad"), command="member", subcommand="add") is False


def test_scrub_event_allowlist() -> None:
    event = {
        "exception": {
            "values": [
                {
                    "type": "RuntimeError",
                    "value": "ada@example.org broke /home/studio/db",
                    "stacktrace": {"frames": [{"vars": {"email": "ada@example.org"}}]},
                }
            ]
        },
        "tags": {"command": "doctor", "subcommand": "", "member": "ada@example.org"},
        "user": {"email": "ada@example.org"},
        "breadcrumbs": [{"message": "ada@example.org"}],
    }
    cleaned = scrub_event(event)
    assert cleaned == {
        "exception": {"values": [{"type": "RuntimeError"}]},
        "tags": {"command": "doctor", "subcommand": ""},
        "level": "error",
    }
