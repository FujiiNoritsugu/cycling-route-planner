"""Lightweight GPX parsing and ride-summary computation.

Uses only the standard library (``xml.etree``) to avoid an extra dependency.
Handles namespaced GPX (Strava exports use the default GPX 1.1 namespace) by
matching on the local tag name, which sidesteps the classic "tag-only findall
returns 0 trkpts" trap noted in the dashboard skill.
"""

from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime

# Total elevation gain = sum of positive consecutive deltas. A threshold of 0
# (raw sum) was calibrated against the reference ride (69.7km / 1,695m) and
# reproduces its reported total exactly; a non-zero threshold under-counts the
# steady moderate climbs typical of dense trackpoints (~18m apart).
_ELEV_NOISE_THRESHOLD_M = 0.0


def _local(tag: str) -> str:
    """Return the local part of a possibly namespaced XML tag."""
    return tag.rsplit("}", 1)[-1]


@dataclass
class GpxTrack:
    """Parsed GPX track and derived summary metrics."""

    coords: list[tuple[float, float]] = field(default_factory=list)  # (lat, lng)
    elevations: list[float | None] = field(default_factory=list)
    times: list[datetime | None] = field(default_factory=list)

    @property
    def point_count(self) -> int:
        """Number of trackpoints parsed."""
        return len(self.coords)

    def distance_km(self) -> float:
        """Total track distance in kilometers (haversine over consecutive points)."""
        total = 0.0
        for a, b in zip(self.coords, self.coords[1:], strict=False):
            total += _haversine_m(a, b)
        return total / 1000.0

    def elevation_gain_m(self) -> float:
        """Total positive elevation gain in meters (noise-filtered)."""
        gain = 0.0
        prev: float | None = None
        for ele in self.elevations:
            if ele is None:
                continue
            if prev is not None:
                delta = ele - prev
                if delta > _ELEV_NOISE_THRESHOLD_M:
                    gain += delta
            prev = ele
        return gain

    def duration_min(self) -> int:
        """Elapsed duration in minutes from first to last timestamp (0 if absent)."""
        stamps = [t for t in self.times if t is not None]
        if len(stamps) < 2:
            return 0
        delta = stamps[-1] - stamps[0]
        return max(0, int(delta.total_seconds() // 60))


def _haversine_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Great-circle distance between two (lat, lng) points in meters."""
    r = 6371000.0
    lat1, lon1 = math.radians(a[0]), math.radians(a[1])
    lat2, lon2 = math.radians(b[0]), math.radians(b[1])
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def _parse_time(text: str | None) -> datetime | None:
    """Parse an ISO-8601 GPX <time> value, tolerating a trailing Z."""
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    except ValueError:
        return None


def parse_gpx(data: bytes) -> GpxTrack:
    """Parse GPX bytes into a :class:`GpxTrack`.

    Args:
        data: Raw GPX file content.

    Returns:
        Parsed track with coordinates, elevations and timestamps in file order.

    Raises:
        ValueError: If the GPX cannot be parsed or contains no trackpoints.
    """
    try:
        root = ET.fromstring(data)
    except ET.ParseError as e:
        raise ValueError(f"Invalid GPX XML: {e}") from e

    track = GpxTrack()
    for el in root.iter():
        if _local(el.tag) != "trkpt":
            continue
        lat = el.get("lat")
        lon = el.get("lon")
        if lat is None or lon is None:
            continue
        try:
            latf, lonf = float(lat), float(lon)
        except ValueError:
            continue
        ele: float | None = None
        tstamp: datetime | None = None
        for child in el:
            name = _local(child.tag)
            if name == "ele" and child.text:
                try:
                    ele = float(child.text)
                except ValueError:
                    ele = None
            elif name == "time":
                tstamp = _parse_time(child.text)
        track.coords.append((latf, lonf))
        track.elevations.append(ele)
        track.times.append(tstamp)

    if not track.coords:
        raise ValueError("GPX contains no <trkpt> trackpoints")
    return track
