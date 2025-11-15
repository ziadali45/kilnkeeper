"""Notification commands: templates, preferences, outbox, transfer.

Nothing here sends mail. Export writes a file for an external
sender; mark-sent/import-results record what that sender reports.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from kilnkeeper.cli.common import HandlerMap, SubParsers, add_actor, add_page_args
from kilnkeeper.errors import ValidationError
from kilnkeeper.money import parse_cents
from kilnkeeper.notifications import (
    CHANNELS,
    KINDS,
    STATUSES,
    get_template,
    list_preferences,
    list_templates,
    reset_template,
    set_preference,
    set_template,
)
from kilnkeeper.notify_generate import GENERATED_KINDS, generate_notifications
from kilnkeeper.notify_outbox import (
    cancel_message,
    deliveries,
    enqueue_message,
    get_message,
    list_messages,
    mark_delivery,
    requeue_message,
)
from kilnkeeper.notify_transfer import export_messages, import_results
from kilnkeeper.store import Store


def register(sub: SubParsers) -> HandlerMap:
    notify = sub.add_parser("notify", help="notification outbox (no network sending)")
    commands = notify.add_subparsers(dest="notify_command", required=True)

    template = commands.add_parser("template", help="message templates")
    template_cmds = template.add_subparsers(dest="notify_template_command", required=True)
    template_cmds.add_parser("list", help="list effective templates")
    show = template_cmds.add_parser("show", help="show one template")
    show.add_argument("kind", choices=KINDS)
    show.add_argument("--channel", choices=CHANNELS, default="email")
    set_parser = template_cmds.add_parser("set", help="override a template")
    set_parser.add_argument("kind", choices=KINDS)
    set_parser.add_argument("--channel", choices=CHANNELS, default="email")
    set_parser.add_argument("--subject", default="")
    set_parser.add_argument("--body", required=True)
    add_actor(set_parser)
    reset = template_cmds.add_parser("reset", help="delete a template override")
    reset.add_argument("kind", choices=KINDS)
    reset.add_argument("--channel", choices=CHANNELS, default="email")
    add_actor(reset)

    prefs = commands.add_parser("prefs", help="member notification preferences")
    prefs_cmds = prefs.add_subparsers(dest="notify_prefs_command", required=True)
    prefs_show = prefs_cmds.add_parser("show", help="show member preferences")
    prefs_show.add_argument("member_id", type=int)
    prefs_set = prefs_cmds.add_parser("set", help="set member preference")
    prefs_set.add_argument("member_id", type=int)
    prefs_set.add_argument("--kind", default="all")
    prefs_set.add_argument("--channel", default="all")
    group = prefs_set.add_mutually_exclusive_group(required=True)
    group.add_argument("--opt-out", action="store_true")
    group.add_argument("--opt-in", action="store_true")
    add_actor(prefs_set)

    generate = commands.add_parser("generate", help="queue due messages (idempotent)")
    generate.add_argument("--kind", choices=GENERATED_KINDS)
    generate.add_argument("--lead-hours", type=int, default=24)
    generate.add_argument("--within-days", type=int, default=14)
    generate.add_argument("--grace-days", type=int, default=14)
    generate.add_argument("--quiet-days", type=int, default=14)
    generate.add_argument("--min-balance", default="0.01")
    generate.add_argument("--dry-run", action="store_true")
    generate.add_argument("--actor")

    enqueue = commands.add_parser("enqueue", help="queue a manual message")
    enqueue.add_argument("member_id", type=int)
    enqueue.add_argument("--kind", choices=KINDS, default="manual")
    enqueue.add_argument("--channel", choices=CHANNELS, default="email")
    enqueue.add_argument("--subject")
    enqueue.add_argument("--body")
    enqueue.add_argument("--request-id", required=True)
    enqueue.add_argument("--override-reason", default="")
    add_actor(enqueue)

    listing = commands.add_parser("list", help="list outbox messages")
    listing.add_argument("--status", choices=STATUSES)
    listing.add_argument("--kind", choices=KINDS)
    listing.add_argument("--member", type=int)
    add_page_args(listing)

    show_message = commands.add_parser("show", help="show one message with deliveries")
    show_message.add_argument("message_id", type=int)

    export = commands.add_parser("export", help="export queued messages to a file")
    export.add_argument("--out", required=True)
    export.add_argument("--format", choices=("csv", "json"))
    export.add_argument("--kind", choices=KINDS)
    export.add_argument("--channel", choices=CHANNELS)
    export.add_argument("--include-exported", action="store_true")
    export.add_argument("--force", action="store_true")
    add_actor(export)

    import_parser = commands.add_parser(
        "import-results", help="import external sender outcomes CSV"
    )
    import_parser.add_argument("path")
    add_actor(import_parser)

    mark_sent = commands.add_parser("mark-sent", help="record a sent outcome")
    mark_sent.add_argument("message_id", type=int)
    mark_sent.add_argument("--provider", default="")
    mark_sent.add_argument("--provider-ref", default="")
    add_actor(mark_sent)

    mark_failed = commands.add_parser("mark-failed", help="record a failed outcome")
    mark_failed.add_argument("message_id", type=int)
    mark_failed.add_argument("--error", required=True)
    mark_failed.add_argument("--provider", default="")
    mark_failed.add_argument("--provider-ref", default="")
    add_actor(mark_failed)

    requeue = commands.add_parser("requeue", help="requeue a failed message")
    requeue.add_argument("message_id", type=int)
    requeue.add_argument("--force", action="store_true")
    add_actor(requeue)

    cancel = commands.add_parser("cancel", help="cancel a queued/exported message")
    cancel.add_argument("message_id", type=int)
    cancel.add_argument("--reason", default="")
    add_actor(cancel)

    return {
        ("notify", "template"): _template,
        ("notify", "prefs"): _prefs,
        ("notify", "generate"): _generate,
        ("notify", "enqueue"): _enqueue,
        ("notify", "list"): _list,
        ("notify", "show"): _show,
        ("notify", "export"): _export,
        ("notify", "import-results"): _import_results,
        ("notify", "mark-sent"): _mark_sent,
        ("notify", "mark-failed"): _mark_failed,
        ("notify", "requeue"): _requeue,
        ("notify", "cancel"): _cancel,
    }


def _template(store: Store, args: argparse.Namespace) -> object:
    command = args.notify_template_command
    if command == "list":
        return [template.to_dict() for template in list_templates(store)]
    if command == "show":
        return get_template(store, args.kind, args.channel).to_dict()
    if command == "set":
        return set_template(
            store,
            args.kind,
            channel=args.channel,
            subject=args.subject,
            body=args.body,
            actor=args.actor,
        ).to_dict()
    return reset_template(store, args.kind, channel=args.channel, actor=args.actor).to_dict()


def _prefs(store: Store, args: argparse.Namespace) -> object:
    if args.notify_prefs_command == "show":
        return list_preferences(store, args.member_id)
    return set_preference(
        store,
        args.member_id,
        kind=args.kind,
        channel=args.channel,
        opted_out=args.opt_out,
        actor=args.actor,
    )


def _generate(store: Store, args: argparse.Namespace) -> object:
    if not args.dry_run and not args.actor:
        raise ValidationError("generate needs --actor (or --dry-run)")
    return generate_notifications(
        store,
        actor=args.actor or "",
        kind=args.kind,
        lead_hours=args.lead_hours,
        within_days=args.within_days,
        grace_days=args.grace_days,
        quiet_days=args.quiet_days,
        min_balance_cents=parse_cents(args.min_balance),
        dry_run=args.dry_run,
    ).to_dict()


def _enqueue(store: Store, args: argparse.Namespace) -> object:
    return enqueue_message(
        store,
        member_id=args.member_id,
        kind=args.kind,
        channel=args.channel,
        dedupe_key=args.request_id,
        actor=args.actor,
        subject=args.subject,
        body=args.body,
        override_reason=args.override_reason,
    ).to_dict()


def _list(store: Store, args: argparse.Namespace) -> object:
    return [
        message.to_dict()
        for message in list_messages(
            store,
            status=args.status,
            kind=args.kind,
            member_id=args.member,
            limit=args.limit,
            offset=args.offset,
        )
    ]


def _show(store: Store, args: argparse.Namespace) -> object:
    payload = get_message(store, args.message_id).to_dict()
    payload["deliveries"] = deliveries(store, args.message_id)
    return payload


def _export(store: Store, args: argparse.Namespace) -> object:
    return export_messages(
        store,
        Path(args.out),
        actor=args.actor,
        file_format=args.format,
        kind=args.kind,
        channel=args.channel,
        include_exported=args.include_exported,
        force=args.force,
    )


def _import_results(store: Store, args: argparse.Namespace) -> object:
    return import_results(store, Path(args.path), actor=args.actor)


def _mark_sent(store: Store, args: argparse.Namespace) -> object:
    return mark_delivery(
        store,
        args.message_id,
        outcome="sent",
        actor=args.actor,
        provider=args.provider,
        provider_ref=args.provider_ref,
    ).to_dict()


def _mark_failed(store: Store, args: argparse.Namespace) -> object:
    return mark_delivery(
        store,
        args.message_id,
        outcome="failed",
        actor=args.actor,
        provider=args.provider,
        provider_ref=args.provider_ref,
        error=args.error,
    ).to_dict()


def _requeue(store: Store, args: argparse.Namespace) -> object:
    return requeue_message(store, args.message_id, actor=args.actor, force=args.force).to_dict()


def _cancel(store: Store, args: argparse.Namespace) -> object:
    return cancel_message(store, args.message_id, actor=args.actor, reason=args.reason).to_dict()
