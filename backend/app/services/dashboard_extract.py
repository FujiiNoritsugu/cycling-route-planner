"""Extract the agent-displayed title and headline metrics from a dashboard.

The agent-generated dashboard is the single source of truth for what the public
sees. To keep the OGP card / meta tags consistent with the dashboard body (and
to avoid a second, divergent elevation calculation in the backend), we parse the
title and the headline stat tiles straight out of the dashboard HTML.

The dashboard follows the cycling-dashboard-design skill's stable templates
(``<h1>`` for the title, labelled ``stat-label`` / ``stat-value`` tiles), so the
regexes below match that structure. Every field is independent and optional —
callers fall back to backend-computed values for anything that can't be parsed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# <h1> ... </h1> (first occurrence = hero title)
_H1_RE = re.compile(r"<h1[^>]*>(.*?)</h1>", re.DOTALL)
# Inner tags to strip out of an extracted title (defensive).
_TAG_RE = re.compile(r"<[^>]+>")


@dataclass
class DashboardMetrics:
    """Title + headline metrics parsed from the dashboard (any field may be None)."""

    title: str | None = None
    distance_km: float | None = None
    elevation_gain_m: float | None = None
    duration_min: int | None = None


def _stat_value(html: str, labels: tuple[str, ...]) -> str | None:
    """Return the raw stat value string for the first matching label.

    Matches the skill's tile structure::

        <div class="stat-label">獲得標高</div>
        <div class="stat-value ...">835<span class="unit">m</span></div>

    Args:
        html: Dashboard HTML.
        labels: Acceptable label texts (synonyms tried in order).

    Returns:
        The value text (e.g. "835", "82.4", "6:54"), or None if not found.
    """
    for label in labels:
        m = re.search(
            re.escape(label) + r"</div>\s*<div class=\"stat-value[^\"]*\"[^>]*>\s*([0-9.,:]+)",
            html,
        )
        if m:
            return m.group(1)
    return None


def _to_float(raw: str | None) -> float | None:
    """Parse a possibly comma-grouped number to float, or None."""
    if raw is None:
        return None
    try:
        return float(raw.replace(",", ""))
    except ValueError:
        return None


def _hms_to_min(raw: str | None) -> int | None:
    """Parse an ``H:MM`` (or ``HH:MM``) duration to total minutes, or None."""
    if raw is None or ":" not in raw:
        return None
    try:
        h, m = raw.split(":", 1)
        return int(h) * 60 + int(m)
    except ValueError:
        return None


def extract_metrics(html: str) -> DashboardMetrics:
    """Parse the title and headline metrics from dashboard HTML.

    Args:
        html: The agent-generated dashboard HTML.

    Returns:
        A :class:`DashboardMetrics`; fields that cannot be parsed are None.
    """
    title: str | None = None
    m = _H1_RE.search(html)
    if m:
        cleaned = _TAG_RE.sub("", m.group(1)).strip()
        title = cleaned or None

    distance = _to_float(_stat_value(html, ("距離",)))
    elevation = _to_float(_stat_value(html, ("獲得標高",)))
    # The skill template uses 移動時間 or 走行時間 depending on the run.
    duration = _hms_to_min(_stat_value(html, ("移動時間", "走行時間")))

    return DashboardMetrics(
        title=title,
        distance_km=distance,
        elevation_gain_m=elevation,
        duration_min=duration,
    )
