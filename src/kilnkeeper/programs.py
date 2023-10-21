"""Firing programs: named temperature schedules a kiln can run.

A program is either a bisque firing (first firing, unglazed ware) or a
glaze firing. Its target temperature must be reachable by the kiln it is
loaded into — that cross-check happens when a load is planned, because a
program that is safe in the big kiln may over-fire the small one. Duration
is derived, not stored: ramp from ambient, hold, then controlled cooling.
"""

from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass

from kilnkeeper.errors import ConflictError, NotFoundError, ValidationError, require_actor
from kilnkeeper.store import Store
from kilnkeeper.timewin import format_instant, now_utc

KINDS = ("bisque", "glaze")
AMBIENT_C = 20
# The piece state a program kind accepts, and the state it produces.
INPUT_STATE = {"bisque": "trimmed", "glaze": "glazing"}
QUEUED_STATE = {"bisque": "bisque_queued", "glaze": "glaze_queued"}
OUTPUT_STATE = {"bisque": "bisque_fired", "glaze": "glaze_fired"}


@dataclass(frozen=True)
class FiringProgram:
    id: int
    name: str
    kind: str
    target_temp_c: int
    ramp_c_per_hour: int
    hold_minutes: int
    cool_minutes: int
    fee_per_unit_cents: int

    @property
    def estimated_minutes(self) -> int:
        ramp_minutes = math.ceil((self.target_temp_c - AMBIENT_C) * 60 / self.ramp_c_per_hour)
        return ramp_minutes + self.hold_minutes + self.cool_minutes

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "name": self.name,
            "kind": self.kind,
            "target_temp_c": self.target_temp_c,
            "ramp_c_per_hour": self.ramp_c_per_hour,
            "hold_minutes": self.hold_minutes,
            "cool_minutes": self.cool_minutes,
            "fee_per_unit_cents": self.fee_per_unit_cents,
            "estimated_minutes": self.estimated_minutes,
        }


def _from_row(row: sqlite3.Row) -> FiringProgram:
    return FiringProgram(
        id=int(row["id"]),
        name=str(row["name"]),
        kind=str(row["kind"]),
        target_temp_c=int(row["target_temp_c"]),
        ramp_c_per_hour=int(row["ramp_c_per_hour"]),
        hold_minutes=int(row["hold_minutes"]),
        cool_minutes=int(row["cool_minutes"]),
        fee_per_unit_cents=int(row["fee_per_unit_cents"]),
    )


def get_program(store: Store, program_id: int) -> FiringProgram:
    row = store.one("SELECT * FROM firing_programs WHERE id = ?", (program_id,))
    if row is None:
        raise NotFoundError(
            f"no firing program with id {program_id}", details={"program_id": program_id}
        )
    return _from_row(row)


def create_program(
    store: Store,
    *,
    name: str,
    kind: str,
    target_temp_c: int,
    ramp_c_per_hour: int,
    actor: str,
    hold_minutes: int = 0,
    cool_minutes: int = 0,
    fee_per_unit_cents: int = 0,
) -> FiringProgram:
    actor = require_actor(actor)
    cleaned = " ".join(name.split())
    if not cleaned:
        raise ValidationError("program name must not be blank")
    if kind not in KINDS:
        raise ValidationError(f"kind must be one of {KINDS}, got {kind!r}")
    if not 100 <= target_temp_c <= 1400:
        raise ValidationError("target_temp_c must be between 100 and 1400")
    if ramp_c_per_hour <= 0:
        raise ValidationError("ramp_c_per_hour must be greater than zero")
    if hold_minutes < 0 or cool_minutes < 0 or fee_per_unit_cents < 0:
        raise ValidationError("hold, cool and fee must not be negative")
    stamp = format_instant(now_utc())
    with store.transaction():
        clash = store.one("SELECT id FROM firing_programs WHERE name = ?", (cleaned,))
        if clash is not None:
            raise ConflictError(
                f"a firing program named {cleaned!r} already exists",
                details={"program_id": int(clash["id"])},
            )
        cursor = store.execute(
            "INSERT INTO firing_programs (name, kind, target_temp_c, ramp_c_per_hour,"
            " hold_minutes, cool_minutes, fee_per_unit_cents, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                cleaned,
                kind,
                target_temp_c,
                ramp_c_per_hour,
                hold_minutes,
                cool_minutes,
                fee_per_unit_cents,
                stamp,
                stamp,
            ),
        )
        program_id = int(cursor.lastrowid or 0)
        store.audit(
            actor=actor,
            action="program.created",
            entity="firing_program",
            entity_id=program_id,
            detail={"name": cleaned, "kind": kind, "target_temp_c": target_temp_c},
        )
        return get_program(store, program_id)


def list_programs(store: Store, *, kind: str | None = None) -> list[FiringProgram]:
    if kind is not None and kind not in KINDS:
        raise ValidationError(f"kind must be one of {KINDS}, got {kind!r}")
    if kind is None:
        rows = store.all("SELECT * FROM firing_programs ORDER BY kind, name COLLATE NOCASE, id")
    else:
        rows = store.all(
            "SELECT * FROM firing_programs WHERE kind = ? ORDER BY name COLLATE NOCASE, id",
            (kind,),
        )
    return [_from_row(row) for row in rows]
