"""Output rendering: JSON for scripts, compact tables for humans."""

from __future__ import annotations

import json
import sys
from typing import TextIO


def emit(payload: object, *, as_json: bool, stream: TextIO | None = None) -> None:
    out = stream or sys.stdout
    if as_json:
        out.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
        return
    if isinstance(payload, list):
        if not payload:
            out.write("(none)\n")
            return
        for row in payload:
            out.write(_line(row) + "\n")
        return
    if isinstance(payload, dict):
        for key, value in payload.items():
            if isinstance(value, list) and value and isinstance(value[0], dict):
                for row in value:
                    out.write(_line(row) + "\n")
            elif isinstance(value, dict):
                out.write(f"{key}: {_line(value)}\n")
            elif value is not None:
                out.write(f"{key}={value}\n")
        return
    out.write(_line(payload) + "\n")


def _line(payload: object) -> str:
    if isinstance(payload, dict):
        parts = []
        for key, value in payload.items():
            if isinstance(value, dict):
                rendered = ",".join(f"{k}={v}" for k, v in value.items())
                parts.append(f"{key}=[{rendered}]")
            elif value is not None:
                parts.append(f"{key}={value}")
        return " ".join(parts)
    return str(payload)


def emit_error(payload: dict[str, object], *, as_json: bool) -> None:
    if as_json:
        sys.stderr.write(json.dumps({"error": payload}, indent=2, sort_keys=True) + "\n")
    else:
        sys.stderr.write(f"error [{payload['code']}]: {payload['message']}\n")
