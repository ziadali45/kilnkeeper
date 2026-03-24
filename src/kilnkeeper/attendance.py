"""Class attendance, roster and included-clay issues.

Attendance marks are recorded once per enrolment per session; a repeat
with the same mark is an idempotent no-op and a different mark is a
conflict. Clay issues draw on the offering's included grams and the
material stock ledger; overage is refused and sold through the shop.
"""

from __future__ import annotations

from datetime import datetime

from kilnkeeper.enrolments import get_enrolment, list_enrolments
from kilnkeeper.errors import ConflictError, ValidationError, require_actor
from kilnkeeper.materials import consume_material
from kilnkeeper.offerings import get_offering, get_session, list_sessions
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc

MARKS = ("present", "late", "absent", "excused")


def record_attendance(
    store: Store,
    *,
    session_id: int,
    enrolment_id: int,
    mark: str,
    actor: str,
    now: datetime | None = None,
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
        if (now or now_utc()) < session.window.start:
            raise ConflictError("attendance cannot be recorded before the session starts")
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
