"""OGP card generation (P2b): build a 1200x630 social card for a ride.

The card is a self-contained HTML document (inline CSS, no external assets) so
it renders deterministically and fast. The route mini-map is drawn as an SVG
polyline directly from the (already start-masked) track coordinates — Leaflet +
headless tiles would be heavy and would also require network access.

Rendering to PNG uses the shared Playwright browser via the thread-safe bridge,
so this can be called from the publish worker thread.
"""

from __future__ import annotations

import html as html_lib
from typing import TYPE_CHECKING

from ..schemas import RideSummary

if TYPE_CHECKING:
    from ..clients import AppClients

OG_WIDTH = 1200
OG_HEIGHT = 630

# Mini-map drawing area within the card.
_MAP_W = 460
_MAP_H = 380
_MAP_PAD = 24


def _polyline_points(coords: list[tuple[float, float]]) -> str:
    """Project (lat,lng) coords into an SVG points string fit to the map area.

    Uses an equirectangular projection scaled to preserve aspect ratio within
    the drawing box. Latitude maps to Y (inverted: north is up).

    Args:
        coords: Track coordinates (already start-masked).

    Returns:
        Space-separated "x,y" pairs for an SVG ``points`` attribute.
    """
    if len(coords) < 2:
        return ""
    lats = [c[0] for c in coords]
    lngs = [c[1] for c in coords]
    min_lat, max_lat = min(lats), max(lats)
    min_lng, max_lng = min(lngs), max(lngs)

    import math

    mid_lat = math.radians((min_lat + max_lat) / 2)
    # Correct longitude for latitude so the shape isn't horizontally stretched.
    span_x = max((max_lng - min_lng) * math.cos(mid_lat), 1e-9)
    span_y = max(max_lat - min_lat, 1e-9)
    scale = min((_MAP_W - 2 * _MAP_PAD) / span_x, (_MAP_H - 2 * _MAP_PAD) / span_y)
    draw_w = span_x * scale
    draw_h = span_y * scale
    off_x = (_MAP_W - draw_w) / 2
    off_y = (_MAP_H - draw_h) / 2

    pts: list[str] = []
    for lat, lng in coords:
        x = off_x + (lng - min_lng) * math.cos(mid_lat) * scale
        y = off_y + (max_lat - lat) * scale  # invert Y
        pts.append(f"{x:.1f},{y:.1f}")
    return " ".join(pts)


def build_og_html(
    course_name: str,
    ride_date: str,
    summary: RideSummary,
    masked_coords: list[tuple[float, float]],
) -> str:
    """Build the self-contained OGP card HTML.

    Args:
        course_name: Course name (displayed as the title).
        ride_date: Ride date string.
        summary: Headline metrics (full-track values).
        masked_coords: Start-masked track coordinates for the mini-map.

    Returns:
        A complete HTML document sized for 1200x630 rendering.
    """
    name = html_lib.escape(course_name)
    date = html_lib.escape(ride_date)
    dist = f"{summary.distance_km:.1f}"
    gain = f"{round(summary.elevation_gain_m)}"
    dur = f"{summary.duration_min // 60}:{summary.duration_min % 60:02d}"
    points = _polyline_points(masked_coords)
    start = points.split(" ", 1)[0] if points else ""
    end = points.rsplit(" ", 1)[-1] if points else ""
    sx, sy = (start.split(",") + ["", ""])[:2]
    ex, ey = (end.split(",") + ["", ""])[:2]

    return f"""<!DOCTYPE html>
<html lang="ja"><head><meta charset="utf-8"><style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  html, body {{ width: {OG_WIDTH}px; height: {OG_HEIGHT}px; overflow: hidden; }}
  body {{
    background: #faf8f5;
    font-family: "Noto Sans JP", "Hiragino Sans", system-ui, sans-serif;
    color: #2b241c;
    display: flex;
    padding: 56px 60px;
    gap: 48px;
  }}
  .left {{ flex: 1; display: flex; flex-direction: column; }}
  .tag {{
    display: inline-block; align-self: flex-start;
    background: #f5ecdc; color: #8a6d3b;
    padding: 6px 18px; border-radius: 999px;
    font-size: 24px; font-weight: 700; margin-bottom: 24px;
  }}
  h1 {{ font-size: 58px; font-weight: 700; line-height: 1.2; margin-bottom: 16px; }}
  .date {{ font-size: 28px; color: #6b5d4f; margin-bottom: auto; }}
  .stats {{ display: flex; gap: 40px; margin-top: 32px; }}
  .stat-label {{ font-size: 24px; color: #6b5d4f; margin-bottom: 4px; }}
  .stat-value {{ font-size: 52px; font-weight: 700; line-height: 1; font-variant-numeric: tabular-nums; }}
  .stat-value .u {{ font-size: 26px; color: #6b5d4f; margin-left: 4px; }}
  .accent {{ color: #e8722c; }}
  .right {{
    width: {_MAP_W}px; height: {_MAP_H}px; align-self: center;
    background: #ffffff; border: 1px solid #e6e1d8; border-radius: 16px;
    box-shadow: 0 4px 12px rgba(60,40,20,0.08);
  }}
  .brand {{ position: absolute; bottom: 40px; right: 60px; font-size: 22px; color: #948775; font-weight: 600; }}
</style></head>
<body>
  <div class="left">
    <span class="tag">RIDE REPORT</span>
    <h1>{name}</h1>
    <div class="date">{date}</div>
    <div class="stats">
      <div><div class="stat-label">距離</div><div class="stat-value">{dist}<span class="u">km</span></div></div>
      <div><div class="stat-label">獲得標高</div><div class="stat-value accent">{gain}<span class="u">m</span></div></div>
      <div><div class="stat-label">走行時間</div><div class="stat-value">{dur}<span class="u">h</span></div></div>
    </div>
  </div>
  <div class="right">
    <svg width="{_MAP_W}" height="{_MAP_H}" viewBox="0 0 {_MAP_W} {_MAP_H}">
      <polyline points="{points}" fill="none" stroke="#e8722c" stroke-width="4"
                stroke-linejoin="round" stroke-linecap="round" />
      {f'<circle cx="{sx}" cy="{sy}" r="7" fill="#6f8a3b" stroke="#fff" stroke-width="2" />' if start else ''}
      {f'<circle cx="{ex}" cy="{ey}" r="7" fill="#b34b2a" stroke="#fff" stroke-width="2" />' if end else ''}
    </svg>
  </div>
  <div class="brand">cycling-backend</div>
</body></html>"""


def generate_og_png(
    clients: AppClients,
    course_name: str,
    ride_date: str,
    summary: RideSummary,
    masked_coords: list[tuple[float, float]],
) -> bytes:
    """Render the OGP card to a 1200x630 PNG (blocking, worker-thread safe).

    Args:
        clients: Shared app clients (screenshot bridge).
        course_name: Course name.
        ride_date: Ride date string.
        summary: Headline metrics.
        masked_coords: Start-masked track coordinates.

    Returns:
        PNG bytes of the rendered card.
    """
    doc = build_og_html(course_name, ride_date, summary, masked_coords)
    return clients.screenshot_sync(
        doc, viewport_width=OG_WIDTH, viewport_height=OG_HEIGHT, full_page=False
    )
