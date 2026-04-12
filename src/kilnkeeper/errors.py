"""Typed errors with stable codes and a documented exit-status contract.

Every failure a user can trigger is a :class:`KilnkeeperError` carrying a
stable machine-readable ``code`` (safe to match in scripts) and the process
exit status the CLI returns for it:

- ``1`` — a negative or partial answer: the request was understood, but the
  domain refused it (conflict, illegal state transition, insufficient stock).
- ``2`` — unusable input or environment: the request itself cannot be
  processed (malformed values, unknown fields, missing database).
"""

from __future__ import annotations


class KilnkeeperError(Exception):
    """Base class for every expected, user-facing failure."""

    code: str = "error"
    exit_status: int = 1

    def __init__(self, message: str, *, details: dict[str, object] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details: dict[str, object] = dict(details) if details else {}

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {"code": self.code, "message": self.message}
        if self.details:
            payload["details"] = self.details
        return payload


class ValidationError(KilnkeeperError):
    """Input that is malformed or violates a field-level rule."""

    code = "validation_error"
    exit_status = 2


class UnknownFieldError(ValidationError):
    code = "unknown_field"


class NotFoundError(KilnkeeperError):
    """A referenced record does not exist."""

    code = "not_found"
    exit_status = 1


class ConflictError(KilnkeeperError):
    """The request collides with existing state (overlap, duplicate, capacity)."""

    code = "conflict"
    exit_status = 1


class StateTransitionError(KilnkeeperError):
    """A lifecycle transition the current state does not allow."""

    code = "invalid_state_transition"
    exit_status = 1


class InsufficientStockError(KilnkeeperError):
    code = "insufficient_stock"
    exit_status = 1


class InsufficientAllowanceError(KilnkeeperError):
    """An explicit demand for membership allowance that is not available.

    Ordinary booking/load pricing never raises this: it covers what the
    allowance can and charges the remainder. It exists for callers that
    explicitly require coverage.
    """

    code = "insufficient_allowance"
    exit_status = 1


class EnvironmentError_(KilnkeeperError):
    """The environment cannot serve the request (missing/unwritable database)."""

    code = "environment_error"
    exit_status = 2


def require_actor(actor: str) -> str:
    """Every mutation is audited, so an actor name is mandatory and non-blank."""
    if not isinstance(actor, str):
        raise ValidationError("an actor name is required for every mutation")
    cleaned = actor.strip()
    if not cleaned:
        raise ValidationError("an actor name is required for every mutation")
    if len(cleaned) > 80:
        raise ValidationError("actor name must be at most 80 characters")
    return cleaned
