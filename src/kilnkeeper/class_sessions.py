"""Class session lifecycle, attendance, clay issues and roster.

Cancelling a session releases its resource allocations automatically —
only ``scheduled`` sessions are capacity commitments — and the operator
chooses a makeup session or a per-student refund of that session's
share. Completing the last session completes the offering and its
enrolments. Clay issues draw on the offering's included grams and the
material stock ledger; overage is refused and sold through the shop.
"""

from __future__ import annotations

from datetime import datetime

from kilnkeeper.allocation import check_allocation, check_instructor_free
from kilnkeeper.billing import find_source_charge, void_charge
from kilnkeeper.enrolments import get_enrolment, list_enrolments, record_refund
from kilnkeeper.errors import (
    ConflictError,
    StateTransitionError,
    ValidationError,
    require_actor,
)
from kilnkeeper.materials import consume_material
from kilnkeeper.money import split_cents
from kilnkeeper.offerings import (
    ClassSession,
    Offering,
    get_offering,
    get_session,
    list_sessions,
)
from kilnkeeper.resources import get_resource
from kilnkeeper.store import Store
from kilnkeeper.timewin import Window, format_instant, now_utc

MARKS = ("present", "late", "absent", "excused")


def _set_session_status(
    store: Store, session: ClassSession, status: str, *, actor: str, reason: str = ""
) -> ClassSession:
    if session.status != "scheduled":
        raise StateTransitionError(
            f"a {session.status} session cannot become {status}",
            details={"session_id": session.id, "from": session.status, "to": status},
        )
    store.execute(
        "UPDATE class_sessions SET status = ?, cancel_reason = ?, updated_at = ? WHERE id = ?",
        (status, reason, format_instant(now_utc()), session.id),
    )
    store.audit(
        actor=actor,
        action=f"class.session_{status}",
        entity="class_session",
        entity_id=session.id,
        detail={"offering_id": session.offering_id, "reason": reason},
    )
    return get_session(store, session.id)


def _maybe_complete_offering(store: Store, offering_id: int, *, actor: str) -> None:
    sessions = list_sessions(store, offering_id)
    if not sessions or any(session.status == "scheduled" for session in sessions):
        return
    offering = get_offering(store, offering_id)
    if offering.status == "completed":
        return
    stamp = format_instant(now_utc())
    store.execute(
        "UPDATE class_offerings SET status = 'completed', updated_at = ? WHERE id = ?",
        (stamp, offering_id),
    )
    store.execute(
        "UPDATE enrolments SET status = 'completed', updated_at = ?"
        " WHERE offering_id = ? AND status = 'enrolled'",
        (stamp, offering_id),
    )
    store.audit(
        actor=actor,
        action="class.offering_completed",
        entity="class_offering",
        entity_id=offering_id,
        detail={},
    )


def complete_session(store: Store, session_id: int, *, actor: str) -> ClassSession:
    actor = require_actor(actor)
    with store.transaction():
        session = get_session(store, session_id)
        updated = _set_session_status(store, session, "completed", actor=actor)
        offering = get_offering(store, session.offering_id)
        if offering.status == "scheduled":
            store.execute(
                "UPDATE class_offerings SET status = 'running', updated_at = ? WHERE id = ?",
                (format_instant(now_utc()), offering.id),
            )
        _maybe_complete_offering(store, session.offering_id, actor=actor)
        return updated


def cancel_session(
    store: Store,
    session_id: int,
    *,
    actor: str,
    reason: str,
    refund: bool = False,
) -> ClassSession:
    """Cancel a session; optionally refund its share to enrolled students."""
    actor = require_actor(actor)
    if not reason.strip():
        raise ValidationError("cancelling a session needs a reason")
    with store.transaction():
        session = get_session(store, session_id)
        updated = _set_session_status(
            store, session, "cancelled", actor=actor, reason=reason.strip()
        )
        if refund and not session.is_makeup:
            regular = [
                item for item in list_sessions(store, session.offering_id) if not item.is_makeup
            ]
            index = [item.id for item in regular].index(session_id)
            for enrolment in list_enrolments(
                store, offering_id=session.offering_id, status="enrolled", limit=1000
            ):
                if enrolment.fee_charged_cents == 0:
                    continue
                share = split_cents(enrolment.fee_charged_cents, [1] * len(regular))[index]
                already = enrolment.refund_cents
                amount = min(share, enrolment.fee_charged_cents - already)
                if amount > 0:
                    record_refund(
                        store,
                        enrolment.id,
                        amount_cents=amount,
                        reason=f"session cancelled: {reason.strip()}",
                        actor=actor,
                        session_id=session_id,
                    )
        _maybe_complete_offering(store, session.offering_id, actor=actor)
        return updated


def _allocate_like(store: Store, source: ClassSession, session_id: int) -> None:
    for resource_id in source.resource_ids:
        store.execute(
            "INSERT INTO class_session_resources (session_id, resource_id, quantity)"
            " VALUES (?, ?, 1)",
            (session_id, resource_id),
        )


def add_makeup_session(
    store: Store, offering_id: int, window: Window, *, actor: str, now: datetime | None = None
) -> ClassSession:
    actor = require_actor(actor)
    moment = now or now_utc()
    with store.transaction():
        offering = get_offering(store, offering_id)
        if offering.status in ("completed", "cancelled"):
            raise ConflictError(f"offering {offering_id} is {offering.status}")
        if window.start < moment:
            raise ValidationError("a makeup session cannot start in the past")
        if window.minutes != offering.session_minutes:
            raise ValidationError(f"makeup windows must last {offering.session_minutes} minutes")
        sessions = list_sessions(store, offering_id)
        if not sessions:
            raise ConflictError("offering has no sessions to copy allocations from")
        check_instructor_free(store, offering.instructor_id, [window])
        template = sessions[0]
        for resource_id in template.resource_ids:
            check_allocation(store, get_resource(store, resource_id), window)
        stamp = format_instant(moment)
        cursor = store.execute(
            "INSERT INTO class_sessions (offering_id, sequence, starts_at, ends_at,"
            " status, is_makeup, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, 'scheduled', 1, ?, ?)",
            (
                offering_id,
                max(session.sequence for session in sessions) + 1,
                format_instant(window.start),
                format_instant(window.end),
                stamp,
                stamp,
            ),
        )
        session_id = int(cursor.lastrowid or 0)
        _allocate_like(store, template, session_id)
        store.audit(
            actor=actor,
            action="class.makeup_scheduled",
            entity="class_session",
            entity_id=session_id,
            detail={"offering_id": offering_id},
        )
        return get_session(store, session_id)


def move_session(
    store: Store, session_id: int, window: Window, *, actor: str, now: datetime | None = None
) -> ClassSession:
    actor = require_actor(actor)
    moment = now or now_utc()
    with store.transaction():
        session = get_session(store, session_id)
        if session.status != "scheduled":
            raise StateTransitionError(
                f"a {session.status} session cannot move",
                details={"session_id": session_id, "from": session.status},
            )
        if session.window.start <= moment:
            raise ConflictError("a session that has started cannot move")
        if window.start < moment:
            raise ValidationError("a session cannot move into the past")
        if window.minutes != session.window.minutes:
            raise ValidationError("moving a session keeps its duration")
        offering = get_offering(store, session.offering_id)
        check_instructor_free(
            store, offering.instructor_id, [window], exclude_offering_id=offering.id
        )
        # The offering's own other sessions still block the instructor.
        for other in list_sessions(store, offering.id):
            if (
                other.id != session_id
                and other.status == "scheduled"
                and other.window.overlaps(window)
            ):
                raise ConflictError(
                    "instructor already teaches a session in that window",
                    details={"session_id": other.id},
                )
        for resource_id in session.resource_ids:
            check_allocation(
                store,
                get_resource(store, resource_id),
                window,
                exclude_session_id=session_id,
            )
        store.execute(
            "UPDATE class_sessions SET starts_at = ?, ends_at = ?, updated_at = ? WHERE id = ?",
            (
                format_instant(window.start),
                format_instant(window.end),
                format_instant(moment),
                session_id,
            ),
        )
        store.audit(
            actor=actor,
            action="class.session_moved",
            entity="class_session",
            entity_id=session_id,
            detail={"offering_id": offering.id},
        )
        return get_session(store, session_id)


def cancel_offering(store: Store, offering_id: int, *, actor: str, reason: str) -> Offering:
    """Cancel a whole cohort: sessions cancelled, students refunded.

    Enrolled students get back everything not already refunded (voiding
    the fee charge when nothing was consumed yet, refund rows for the
    remainder otherwise); the waitlist is cleared to withdrawn.
    Instructor pay for sessions already taught stands.
    """
    actor = require_actor(actor)
    if not reason.strip():
        raise ValidationError("cancelling an offering needs a reason")
    with store.transaction():
        offering = get_offering(store, offering_id)
        if offering.status in ("completed", "cancelled"):
            raise ConflictError(f"offering {offering_id} is {offering.status}")
        stamp = format_instant(now_utc())
        for session in list_sessions(store, offering_id):
            if session.status == "scheduled":
                _set_session_status(store, session, "cancelled", actor=actor, reason=reason.strip())
        for enrolment in list_enrolments(store, offering_id=offering_id, limit=1000):
            if enrolment.status == "waitlisted":
                store.execute(
                    "UPDATE enrolments SET status = 'withdrawn', withdrawn_at = ?,"
                    " updated_at = ? WHERE id = ?",
                    (stamp, stamp, enrolment.id),
                )
            elif enrolment.status == "enrolled":
                remaining = enrolment.fee_charged_cents - enrolment.refund_cents
                if remaining > 0 and enrolment.refund_cents == 0:
                    charge = find_source_charge(
                        store, source_type="enrolment", source_id=enrolment.id, kind="class"
                    )
                    if charge is not None and not charge.is_voided:
                        void_charge(store, charge.id, actor=actor, reason="offering cancelled")
                    else:
                        record_refund(
                            store,
                            enrolment.id,
                            amount_cents=remaining,
                            reason="offering cancelled",
                            actor=actor,
                        )
                elif remaining > 0:
                    record_refund(
                        store,
                        enrolment.id,
                        amount_cents=remaining,
                        reason="offering cancelled",
                        actor=actor,
                    )
                store.execute(
                    "UPDATE enrolments SET status = 'withdrawn', withdrawn_at = ?,"
                    " updated_at = ? WHERE id = ?",
                    (stamp, stamp, enrolment.id),
                )
        store.execute(
            "UPDATE class_offerings SET status = 'cancelled', updated_at = ? WHERE id = ?",
            (stamp, offering_id),
        )
        store.audit(
            actor=actor,
            action="class.offering_cancelled",
            entity="class_offering",
            entity_id=offering_id,
            detail={"reason": reason.strip()},
        )
        return get_offering(store, offering_id)


def record_attendance(
    store: Store, *, session_id: int, enrolment_id: int, mark: str, actor: str
) -> dict[str, object]:
    actor = require_actor(actor)
    if mark not in MARKS:
        raise ValidationError(f"mark must be one of {MARKS}, got {mark!r}")
    with store.transaction():
        session = get_session(store, session_id)
        enrolment = get_enrolment(store, enrolment_id)
        if enrolment.offering_id != session.offering_id:
            raise ValidationError("enrolment does not belong to this session's offering")
        if enrolment.status not in ("enrolled", "completed"):
            raise ConflictError(f"enrolment {enrolment_id} is {enrolment.status}")
        if session.status == "cancelled":
            raise ConflictError("cannot record attendance for a cancelled session")
        existing = store.one(
            "SELECT id, mark FROM attendance WHERE session_id = ? AND enrolment_id = ?",
            (session_id, enrolment_id),
        )
        if existing is not None:
            if str(existing["mark"]) == mark:
                return {
                    "session_id": session_id,
                    "enrolment_id": enrolment_id,
                    "mark": mark,
                }
            raise ConflictError(
                "attendance already recorded with a different mark",
                details={"session_id": session_id, "enrolment_id": enrolment_id},
            )
        store.execute(
            "INSERT INTO attendance (session_id, enrolment_id, mark, recorded_by, recorded_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (session_id, enrolment_id, mark, actor, format_instant(now_utc())),
        )
        store.audit(
            actor=actor,
            action="class.attendance_recorded",
            entity="class_session",
            entity_id=session_id,
            detail={"enrolment_id": enrolment_id, "mark": mark},
        )
        return {"session_id": session_id, "enrolment_id": enrolment_id, "mark": mark}


def roster(store: Store, offering_id: int) -> dict[str, object]:
    """Enrolled/waitlisted students with attendance counts, one query each."""
    offering = get_offering(store, offering_id)
    enrolments = list_enrolments(store, offering_id=offering_id, limit=1000)
    counts = store.all(
        "SELECT a.enrolment_id AS enrolment_id, a.mark AS mark, COUNT(*) AS n"
        " FROM attendance a JOIN class_sessions s ON s.id = a.session_id"
        " WHERE s.offering_id = ? GROUP BY a.enrolment_id, a.mark",
        (offering_id,),
    )
    by_enrolment: dict[int, dict[str, int]] = {}
    for row in counts:
        by_enrolment.setdefault(int(row["enrolment_id"]), {})[str(row["mark"])] = int(row["n"])
    students = []
    for enrolment in enrolments:
        entry = enrolment.to_dict()
        entry["attendance"] = {
            mark: by_enrolment.get(enrolment.id, {}).get(mark, 0) for mark in MARKS
        }
        students.append(entry)
    return {
        "offering": offering.to_dict(),
        "capacity": offering.capacity,
        "enrolled": sum(1 for item in enrolments if item.status == "enrolled"),
        "waitlisted": sum(1 for item in enrolments if item.status == "waitlisted"),
        "students": students,
        "sessions": [session.to_dict() for session in list_sessions(store, offering_id)],
    }


def issue_clay(
    store: Store,
    *,
    enrolment_id: int,
    grams: int,
    actor: str,
    session_id: int | None = None,
) -> dict[str, object]:
    """Issue included clay, consuming material stock; overage refused."""
    actor = require_actor(actor)
    if grams <= 0:
        raise ValidationError("clay grams must be greater than zero")
    with store.transaction():
        enrolment = get_enrolment(store, enrolment_id)
        if enrolment.status != "enrolled":
            raise ConflictError(f"enrolment {enrolment_id} is {enrolment.status}")
        offering = get_offering(store, enrolment.offering_id)
        if offering.clay_material_id is None or offering.clay_grams_included == 0:
            raise ConflictError("this offering includes no clay")
        if session_id is not None:
            session = get_session(store, session_id)
            if session.offering_id != offering.id:
                raise ValidationError("session does not belong to this offering")
        issued = store.scalar(
            "SELECT COALESCE(SUM(grams), 0) FROM class_clay_issues WHERE enrolment_id = ?",
            (enrolment_id,),
        )
        already = issued if isinstance(issued, int) else 0
        if already + grams > offering.clay_grams_included:
            raise ConflictError(
                "clay issue exceeds the included grams; sell the overage through the shop",
                details={
                    "included_grams": offering.clay_grams_included,
                    "issued_grams": already,
                    "requested_grams": grams,
                },
            )
        cursor = store.execute(
            "INSERT INTO class_clay_issues (enrolment_id, session_id, grams, issued_by,"
            " created_at) VALUES (?, ?, ?, ?, ?)",
            (enrolment_id, session_id, grams, actor, format_instant(now_utc())),
        )
        issue_id = int(cursor.lastrowid or 0)
        consume_material(
            store,
            offering.clay_material_id,
            amount_mg=grams * 1000,
            actor=actor,
            source_type="class_clay_issue",
            source_id=issue_id,
            note=f"class clay for enrolment {enrolment_id}",
        )
        store.audit(
            actor=actor,
            action="class.clay_issued",
            entity="enrolment",
            entity_id=enrolment_id,
            detail={"grams": grams, "session_id": session_id},
        )
        return {
            "issue_id": issue_id,
            "enrolment_id": enrolment_id,
            "grams": grams,
            "issued_grams": already + grams,
            "included_grams": offering.clay_grams_included,
        }
