"""Start-point masking (M1) for public sharing.

Two layers:

* :func:`mask_coords` — geometry-only masking of a coordinate list: drop points
  within ``radius_m`` of home, keeping the remaining contiguous track. Used for
  the OGP card mini-map and (once confirmed) the public dashboard. This is
  decision-independent and implemented now.

* :func:`mask_dashboard_html` — rewrite the agent-generated dashboard so the
  public copy does not reveal home. The exact rewrite strategy depends on a
  product decision (how aggressively to scrub hard-coded start/finish markers
  and city/ward *text*), so its body is gated until that is confirmed. See the
  function docstring.

Per the M1 spec, masking affects DRAWING only — distance/elevation summaries are
always taken from the full track.
"""

from __future__ import annotations

import json
import re

# Re-use the haversine from gpx_utils to keep one definition.
from .gpx_utils import _haversine_m

# Matches the single-line ``const trackLatLng = [[lat, lng], ...];`` the
# dashboard skill emits. The array is valid JSON, so we capture and re-emit it.
_TRACK_RE = re.compile(r"(const\s+trackLatLng\s*=\s*)(\[\[.*?\]\])(\s*;)", re.DOTALL)


# A bare [lat, lng] coordinate literal (JP bounds: 2-digit lat, 3-digit lng).
# Used by the fail-closed safety scan to find any coordinate still near home.
_COORD_LITERAL_RE = re.compile(r"\[\s*(\d{1,3}\.\d+)\s*,\s*(\d{1,3}\.\d+)\s*\]")


def _var_re(name: str) -> re.Pattern[str]:
    """Regex capturing the coords of a ``<name> = [lat, lng]`` JS assignment.

    Matches e.g. ``startLatLng = [34.567, 135.456]`` (with optional spaces
    around ``=``) so the coordinates can be rewritten. Groups: (prefix, suffix).
    """
    return re.compile(r"(" + name + r"\s*=\s*\[)[-0-9.,\s]+?(\])")


def _marker_re(kind: str) -> re.Pattern[str]:
    """Regex capturing the coordinate array of a hard-coded ``pin(kind)`` marker.

    Matches e.g. ``L.marker([34.567, 135.456], { icon: pin('start') })``
    with groups (prefix, coords, suffix) so the coords can be rewritten.
    """
    return re.compile(
        r"(L\.marker\(\s*\[)[-0-9.,\s]+?(\]\s*,\s*\{\s*icon:\s*pin\('" + kind + r"'\))"
    )


def mask_coords(
    coords: list[tuple[float, float]],
    home: tuple[float, float],
    radius_m: float,
) -> list[tuple[float, float]]:
    """Drop trackpoints within ``radius_m`` of home, keeping the rest in order.

    The first and last surviving points become the new start/finish. The result
    is the contiguous remainder of the track; consecutive survivors are simply
    joined (the M1 spec accepts the small visual gap from removing the home
    neighborhood, since the summary metrics come from the full track).

    Args:
        coords: Full track coordinates (lat, lng) in order.
        home: Home coordinate (lat, lng).
        radius_m: Masking radius in meters.

    Returns:
        Masked coordinate list. If masking would remove (almost) everything,
        returns the original coords unchanged (fail-safe: never publish an empty
        map; caller may decide whether that is acceptable).
    """
    if not coords:
        return []
    kept = [c for c in coords if _haversine_m(c, home) > radius_m]
    # Fail-safe: if home is not actually on this track (nothing within radius),
    # kept == coords. If almost everything was removed, fall back to original.
    if len(kept) < max(2, int(len(coords) * 0.05)):
        return coords
    return kept


def is_near_home(point: tuple[float, float], home: tuple[float, float], radius_m: float) -> bool:
    """Whether ``point`` lies within ``radius_m`` of home."""
    return _haversine_m(point, home) <= radius_m


def scrub_place_names(html: str, city: str | None, names: tuple[str, ...]) -> str:
    """Collapse home neighborhood names to the city level in public HTML.

    The agent-written prose (hero lede, ride review) may name the start/finish at
    neighborhood granularity (e.g. "YourCity・yourtown"), which coordinate masking
    does not touch. This rounds those references up to the city ("YourCity"), regardless of how
    the neighborhood was introduced (reverse-geocoding, memory, etc.).

    Args:
        html: The (already coordinate-masked) public HTML.
        city: Home city name to round up to (e.g. "YourCity"). No-op if falsy.
        names: Home neighborhood names to collapse (e.g. ("yourtown",)).

    Returns:
        HTML with home neighborhood names replaced by the city name.
    """
    if not city or not names:
        return html
    out = html
    for name in names:
        if not name:
            continue
        # "YourCity・yourtown" / "YourCityyourtown" / "YourCity yourtown" -> "YourCity"
        out = re.sub(rf"{re.escape(city)}[・\s]*{re.escape(name)}(?:町|地区)?", city, out)
        # Standalone "yourtown" / "yourtown町" -> city
        out = re.sub(rf"{re.escape(name)}(?:町|地区)", city, out)
        out = re.sub(rf"(?<![一-龠]){re.escape(name)}(?![一-龠])", city, out)
    # Collapse any accidental doubling ("YourCityYourCity" / "YourCity・YourCity").
    out = re.sub(rf"{re.escape(city)}[・\s]*{re.escape(city)}", city, out)
    return out


def extract_track(html: str) -> list[tuple[float, float]] | None:
    """Extract the ``trackLatLng`` coordinate array from dashboard HTML.

    Args:
        html: The agent-generated dashboard HTML.

    Returns:
        List of (lat, lng) pairs, or None if the array is not found/parseable.
    """
    m = _TRACK_RE.search(html)
    if not m:
        return None
    try:
        arr = json.loads(m.group(2))
    except json.JSONDecodeError:
        return None
    coords: list[tuple[float, float]] = []
    for pair in arr:
        if isinstance(pair, list) and len(pair) >= 2:
            coords.append((float(pair[0]), float(pair[1])))
    return coords or None


def _fmt_coords(coords: list[tuple[float, float]]) -> str:
    """Serialize coords to a compact JS/JSON array string (5-decimal precision)."""
    return "[" + ",".join(f"[{lat:.5f},{lng:.5f}]" for lat, lng in coords) + "]"


def mask_dashboard_html(
    html: str,
    home: tuple[float, float],
    radius_m: float,
) -> str:
    """Produce a start-masked public copy of the agent's dashboard HTML.

    Strategy (confirmed, stage-2): geometry + marker coordinates only.

    1. Extract ``trackLatLng`` from the HTML, drop points within ``radius_m`` of
       home (:func:`mask_coords`), and rewrite the array. ``map.fitBounds`` then
       re-frames the map automatically to the masked track.
    2. Rewrite the start/finish marker coordinates to the masked first/last
       points so they no longer sit at home. The agent emits these in either
       form, both of which are handled:
         * variable assignment: ``startLatLng = [lat, lng]`` / ``finishLatLng = [...]``
         * inline: ``L.marker([lat, lng], { icon: pin('start') })``
    3. Fail-closed safety scan: after rewriting, verify NO ``[lat, lng]`` literal
       within ``radius_m`` of home remains anywhere in the HTML. If one does
       (an unanticipated emission format), raise rather than publish a leak.

    Per the confirmed decision, coarse city/ward TEXT (e.g. "YourCity西区") is left
    intact — M1 masks DRAWING only, and that text is city/ward-level.

    Args:
        html: The agent-generated dashboard HTML.
        home: Home coordinate (lat, lng).
        radius_m: Masking radius in meters.

    Returns:
        The masked dashboard HTML.

    Raises:
        RuntimeError: If ``trackLatLng`` cannot be located/parsed, or if any
            coordinate within ``radius_m`` of home survives masking (fail
            closed: never ship a dashboard we could not verify as masked).
    """
    coords = extract_track(html)
    if not coords:
        raise RuntimeError(
            "could not locate trackLatLng in dashboard; refusing to publish unmasked"
        )

    masked = mask_coords(coords, home, radius_m)
    out = _TRACK_RE.sub(lambda m: m.group(1) + _fmt_coords(masked) + m.group(3), html, count=1)

    new_start = masked[0]
    new_finish = masked[-1]

    def _sub_start(m: re.Match[str]) -> str:
        return f"{m.group(1)}{new_start[0]:.6f}, {new_start[1]:.6f}{m.group(2)}"

    def _sub_finish(m: re.Match[str]) -> str:
        return f"{m.group(1)}{new_finish[0]:.6f}, {new_finish[1]:.6f}{m.group(2)}"

    # Variable-assignment form (startLatLng = [...], finishLatLng = [...]).
    out = _var_re("startLatLng").sub(_sub_start, out, count=1)
    out = _var_re("finishLatLng").sub(_sub_finish, out, count=1)
    # Inline marker form (L.marker([...], { icon: pin('start') })).
    out = _marker_re("start").sub(_sub_start, out, count=1)
    out = _marker_re("finish").sub(_sub_finish, out, count=1)

    # Fail-closed safety net: no coordinate literal may remain within radius.
    leaks = 0
    for cm in _COORD_LITERAL_RE.finditer(out):
        try:
            pt = (float(cm.group(1)), float(cm.group(2)))
        except ValueError:
            continue
        if _haversine_m(pt, home) <= radius_m:
            leaks += 1
    if leaks:
        raise RuntimeError(
            f"masking incomplete: {leaks} coordinate(s) within {radius_m:.0f}m of "
            "home remain; refusing to publish (unhandled emission format)"
        )

    return out
