"""Notifications outbox: templated messages, queued and exported.

Kilnkeeper sends nothing. Messages are rendered from templates,
snapshotted into the outbox, exported to a file for whatever
external sender the studio uses, and delivery outcomes are recorded
back by the operator. Export is not sending, and a ``sent`` status
records the operator's assertion, never a network result.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

from kilnkeeper.errors import ValidationError, require_actor
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc

KINDS = (
    "booking_reminder",
    "piece_ready",
    "waitlist_offer",
    "membership_expiring",
    "overdue_balance",
    "manual",
)
CHANNELS = ("email", "sms")
STATUSES = ("queued", "exported", "sent", "failed", "cancelled")

VARIABLES: dict[str, tuple[str, ...]] = {
    "booking_reminder": (
        "member_name",
        "resource_name",
        "starts_at",
        "ends_at",
        "booking_id",
    ),
    "piece_ready": ("member_name", "piece_title", "piece_id", "ready_since"),
    "waitlist_offer": (
        "member_name",
        "resource_name",
        "starts_at",
        "ends_at",
        "offer_expires_at",
        "waitlist_entry_id",
    ),
    "membership_expiring": (
        "member_name",
        "plan_name",
        "ends_at",
        "grace_days",
        "membership_period_id",
    ),
    "overdue_balance": ("member_name", "balance", "balance_cents", "oldest_charge_at"),
    "manual": ("member_name",),
}

DEFAULT_TEMPLATES: dict[str, tuple[str, str]] = {
    "booking_reminder": (
        "Your studio booking starts soon",
        "Hi {member_name}, your booking for {resource_name} runs"
        " {starts_at} to {ends_at}. See you at the studio.",
    ),
    "piece_ready": (
        "Your piece is ready to collect",
        "Hi {member_name}, '{piece_title}' is ready to collect (ready since {ready_since}).",
    ),
    "waitlist_offer": (
        "A studio slot opened up",
        "Hi {member_name}, {resource_name} is available {starts_at} to"
        " {ends_at}. Claim it before {offer_expires_at} or it passes on.",
    ),
    "membership_expiring": (
        "Your membership is ending soon",
        "Hi {member_name}, your {plan_name} membership ends {ends_at}"
        " (grace {grace_days} days). Renew at the desk to keep firing.",
    ),
    "overdue_balance": (
        "Studio balance outstanding",
        "Hi {member_name}, your studio balance outstanding is {balance}."
        " Please settle at the desk or reply to arrange payment.",
    ),
    "manual": ("A note from the studio", "Hi {member_name},"),
}

_PLACEHOLDER = re.compile(r"\{([a-z][a-z0-9_]*)\}")


@dataclass(frozen=True)
class Template:
    kind: str
    channel: str
    subject: str
    body: str
    is_default: bool

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def validate_template_text(kind: str, subject: str, body: str) -> None:
    """Placeholders must be allowlisted plain names: no attribute
    access, no format specs, nothing ``str.format`` could abuse."""
    if kind not in KINDS:
        raise ValidationError(f"kind must be one of {KINDS}, got {kind!r}")
    if not body.strip():
        raise ValidationError("template body must not be blank")
    for text in (subject, body):
        stripped = _PLACEHOLDER.sub("", text)
        if "{" in stripped or "}" in stripped:
            raise ValidationError(
                "template placeholders must be plain {name} with no"
                " attribute access or format specs"
            )
        unknown = sorted(set(_PLACEHOLDER.findall(text)) - set(VARIABLES[kind]))
        if unknown:
            raise ValidationError(
                f"unknown template variables for {kind}: {unknown};"
                f" allowed: {list(VARIABLES[kind])}"
            )


def render_template(
    kind: str, subject: str, body: str, variables: dict[str, object]
) -> tuple[str, str]:
    validate_template_text(kind, subject, body)
    needed = set(_PLACEHOLDER.findall(subject)) | set(_PLACEHOLDER.findall(body))
    missing = sorted(name for name in needed if name not in variables)
    if missing:
        raise ValidationError(f"missing template variables: {missing}")

    def substitute(text: str) -> str:
        return _PLACEHOLDER.sub(lambda match: str(variables[match.group(1)]), text)

    return substitute(subject), substitute(body)


def get_template(store: Store, kind: str, channel: str = "email") -> Template:
    if kind not in KINDS:
        raise ValidationError(f"kind must be one of {KINDS}, got {kind!r}")
    if channel not in CHANNELS:
        raise ValidationError(f"channel must be one of {CHANNELS}, got {channel!r}")
    row = store.one(
        "SELECT subject, body FROM notification_templates WHERE kind = ? AND channel = ?",
        (kind, channel),
    )
    if row is not None:
        return Template(kind, channel, str(row["subject"]), str(row["body"]), False)
    if channel == "sms":
        raise ValidationError(f"no sms template for {kind}; set one before queueing sms")
    subject, body = DEFAULT_TEMPLATES[kind]
    return Template(kind, channel, subject, body, True)


def list_templates(store: Store) -> list[Template]:
    templates = []
    for kind in KINDS:
        templates.append(get_template(store, kind, "email"))
        row = store.one(
            "SELECT subject, body FROM notification_templates WHERE kind = ? AND channel = 'sms'",
            (kind,),
        )
        if row is not None:
            templates.append(Template(kind, "sms", str(row["subject"]), str(row["body"]), False))
    return templates


def set_template(
    store: Store, kind: str, *, channel: str, subject: str, body: str, actor: str
) -> Template:
    actor = require_actor(actor)
    if channel not in CHANNELS:
        raise ValidationError(f"channel must be one of {CHANNELS}, got {channel!r}")
    validate_template_text(kind, subject, body)
    stamp = format_instant(now_utc())
    with store.transaction():
        store.execute(
            "INSERT INTO notification_templates (kind, channel, subject, body,"
            " updated_by, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT (kind, channel) DO UPDATE SET subject = excluded.subject,"
            " body = excluded.body, updated_by = excluded.updated_by,"
            " updated_at = excluded.updated_at",
            (kind, channel, subject, body, actor, stamp, stamp),
        )
        store.audit(
            actor=actor,
            action="notify.template_set",
            entity="notification_template",
            entity_id=0,
            detail={"kind": kind, "channel": channel},
        )
    return get_template(store, kind, channel)


def reset_template(store: Store, kind: str, *, channel: str = "email", actor: str) -> Template:
    actor = require_actor(actor)
    if kind not in KINDS:
        raise ValidationError(f"kind must be one of {KINDS}, got {kind!r}")
    with store.transaction():
        store.execute(
            "DELETE FROM notification_templates WHERE kind = ? AND channel = ?",
            (kind, channel),
        )
        store.audit(
            actor=actor,
            action="notify.template_reset",
            entity="notification_template",
            entity_id=0,
            detail={"kind": kind, "channel": channel},
        )
    return get_template(store, kind, channel)


from kilnkeeper.notify_prefs import is_opted_out as is_opted_out  # noqa: E402
from kilnkeeper.notify_prefs import list_preferences as list_preferences  # noqa: E402
from kilnkeeper.notify_prefs import set_preference as set_preference  # noqa: E402
