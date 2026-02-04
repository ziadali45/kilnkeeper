"""Prometheus text exposition of the stats report.

The same numbers ``stats`` reports, flattened to gauges so a studio
that already scrapes Prometheus can graph them. Labels come only
from closed vocabularies (statuses, states, kinds) — never member
data. This renders text; it opens no socket and runs no server.
"""

from __future__ import annotations

import re

from kilnkeeper.stats import run_stats
from kilnkeeper.store import Store

_SAFE = re.compile(r"[^a-zA-Z0-9_]")


def _metric_name(path: tuple[str, ...]) -> str:
    return "kilnkeeper_" + "_".join(_SAFE.sub("_", part) for part in path)


def _flatten(value: object, path: tuple[str, ...], lines: list[str]) -> None:
    if isinstance(value, bool):
        lines.append(f"{_metric_name(path)} {1 if value else 0}")
    elif isinstance(value, (int, float)):
        lines.append(f"{_metric_name(path)} {value}")
    elif isinstance(value, dict):
        for key in sorted(value):
            _flatten(value[key], (*path, str(key)), lines)
    # Strings (window bounds) and null ratios are not gauges.


def prometheus_metrics(store: Store) -> str:
    report = run_stats(store)
    lines = [
        "# HELP kilnkeeper_stats Studio metrics over the default stats window.",
        "# TYPE kilnkeeper_stats gauge",
    ]
    for section in sorted(report):
        if section == "window":
            continue
        _flatten(report[section], (section,), lines)
    return "\n".join(lines) + "\n"
