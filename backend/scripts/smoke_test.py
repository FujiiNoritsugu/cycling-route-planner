"""Local smoke test for the ride-report feature (run before deploying).

Exercises the pieces that do NOT require live GCP credentials, plus the FastAPI
wiring via TestClient. If Application Default Credentials are present it also
checks Firestore/GCS connectivity; otherwise those checks are skipped (not
failed) so the test is useful on a laptop without ADC.

Usage:
    cd backend && uv run python scripts/smoke_test.py [path/to/test.gpx]

Exit code 0 = all (non-skipped) checks passed.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

# Configure env BEFORE importing app modules (settings are cached).
os.environ.setdefault("REPORT_URL_SECRET", "smoke-secret-123")
os.environ.setdefault("HOME_LAT", "34.567")
os.environ.setdefault("HOME_LNG", "135.456")

_REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO_ROOT))

DEFAULT_GPX = Path("test_ride/sample.gpx")

_passed = 0
_failed = 0
_skipped = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global _passed, _failed
    mark = "PASS" if cond else "FAIL"
    if cond:
        _passed += 1
    else:
        _failed += 1
    print(f"  [{mark}] {name}{(' — ' + detail) if detail else ''}")


def skip(name: str, why: str) -> None:
    global _skipped
    _skipped += 1
    print(f"  [SKIP] {name} — {why}")


def section(title: str) -> None:
    print(f"\n## {title}")


def test_config_and_security() -> None:
    section("config & security")
    from app.config import get_settings

    s = get_settings()
    check("REPORT_URL_SECRET loaded", s.report_url_secret == "smoke-secret-123")
    check("HOME coords parsed", s.has_home_coords and abs(s.home_lat - 34.567) < 1e-6)

    from fastapi import HTTPException

    from app.security import verify_secret

    async def run() -> None:
        ok = await verify_secret("smoke-secret-123")
        check("verify_secret accepts correct secret", ok == "smoke-secret-123")
        try:
            await verify_secret("wrong")
            check("verify_secret rejects wrong secret", False)
        except HTTPException as e:
            check("verify_secret rejects wrong secret (404)", e.status_code == 404)

    asyncio.run(run())


def test_gpx_and_summary(gpx_path: Path) -> tuple[object, object]:
    section("GPX parsing & summary")
    from app.services.gpx_utils import parse_gpx

    data = gpx_path.read_bytes()
    track = parse_gpx(data)
    dist = round(track.distance_km(), 1)
    gain = round(track.elevation_gain_m())
    check("trackpoints parsed (>1000)", track.point_count > 1000, f"{track.point_count} pts")
    check("distance ~69.7km", abs(dist - 69.7) < 1.0, f"{dist} km")
    check("elevation gain ~1695m", abs(gain - 1695) < 50, f"{gain} m")
    check("duration > 0", track.duration_min() > 0, f"{track.duration_min()} min")
    return track, data


def test_masking(track: object) -> None:
    section("start masking (M1)")
    from app.config import HOME_MASK_RADIUS_M
    from app.services.route_masking import mask_coords

    home = (34.567, 135.456)
    coords = track.coords  # type: ignore[attr-defined]
    masked = mask_coords(coords, home, HOME_MASK_RADIUS_M)
    check("some near-home points dropped", len(masked) < len(coords), f"{len(coords)-len(masked)} dropped")
    check("track not over-truncated", len(masked) > len(coords) * 0.5)

    # Dashboard HTML masking against a real generated dashboard, if available.
    dash = Path("test_ride/sample_dashboard.html")
    if dash.exists():
        import math

        from app.services.route_masking import (
            _COORD_LITERAL_RE,
            extract_track,
            mask_dashboard_html,
        )

        def _hav(a: tuple[float, float], b: tuple[float, float]) -> float:
            r = 6371000.0
            p1, p2 = math.radians(a[0]), math.radians(b[0])
            dlat = math.radians(b[0] - a[0])
            dlng = math.radians(b[1] - a[1])
            h = math.sin(dlat / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlng / 2) ** 2
            return 2 * r * math.asin(math.sqrt(h))

        html = dash.read_text()
        out = mask_dashboard_html(html, home, HOME_MASK_RADIUS_M)
        check("home exact coord removed from masked HTML", "34.567" not in out)
        check("peak coord preserved", "34.33826" in out)
        check("masked track still present", extract_track(out) is not None)
        # Strong invariant: no coordinate literal within the mask radius of home.
        near = sum(
            1
            for m in _COORD_LITERAL_RE.finditer(out)
            if _hav((float(m.group(1)), float(m.group(2))), home) <= HOME_MASK_RADIUS_M
        )
        check("no coord within radius of home (fail-closed invariant)", near == 0, f"{near} found")
    else:
        skip("dashboard HTML masking", "reference dashboard not found")


def test_ogp(track: object) -> None:
    section("OGP card render (Playwright)")
    from app.clients import shutdown_clients, startup_clients
    from app.config import HOME_MASK_RADIUS_M
    from app.schemas import RideSummary
    from app.services.og_card import build_og_html
    from app.services.route_masking import mask_coords

    async def run() -> None:
        clients = await startup_clients()
        try:
            if clients.browser is None:
                skip("OGP render", "Playwright browser unavailable")
                return
            home = (34.567, 135.456)
            masked = mask_coords(track.coords, home, HOME_MASK_RADIUS_M)  # type: ignore[attr-defined]
            summ = RideSummary(
                distance_km=round(track.distance_km(), 1),  # type: ignore[attr-defined]
                elevation_gain_m=round(track.elevation_gain_m(), 1),  # type: ignore[attr-defined]
                duration_min=track.duration_min(),  # type: ignore[attr-defined]
                point_count=track.point_count,  # type: ignore[attr-defined]
            )
            html = build_og_html("スモークテストライド", "2026-05-31", summ, masked)
            png = await clients.screenshot(
                html, viewport_width=1200, viewport_height=630, full_page=False
            )
            is_png = png[:8] == b"\x89PNG\r\n\x1a\n"
            check("OGP PNG generated", is_png and len(png) > 5000, f"{len(png)} bytes")
        finally:
            await shutdown_clients(clients)

    asyncio.run(run())


def test_ogp_meta() -> None:
    section("OGP meta injection")
    from app.services.publish import _inject_ogp

    base = "<html><head><title>x</title></head><body>hi</body></html>"
    out = _inject_ogp(
        base, title="コース", description="69.7km", image_url="https://x/og.png", page_url="https://x/r"
    )
    check("og:image injected", 'property="og:image"' in out and "og.png" in out)
    check("twitter:card injected", 'name="twitter:card"' in out)
    check("body preserved", "hi" in out)


def test_cost_estimate() -> None:
    section("cost estimation")
    from app.config import USD_JPY_RATE, estimate_cost_usd

    # Real measured usage from the 万博 completed session.
    cost = estimate_cost_usd(
        fresh_input_tokens=32,
        cache_read_tokens=1_301_451,
        cache_creation_5m_tokens=72_257,
        cache_creation_1h_tokens=0,
        output_tokens=32_074,
    )
    check("Sonnet cost ≈ $1.14 for 万博 session", abs(cost - 1.14) < 0.05, f"${cost:.3f}")
    check("JPY rate positive", USD_JPY_RATE > 0, f"¥{USD_JPY_RATE}/USD")
    check("zero usage -> $0", estimate_cost_usd(0, 0, 0, 0, 0) == 0.0)


def test_app_and_routes() -> None:
    section("FastAPI app & routes (TestClient, lifespan runs)")
    from fastapi.testclient import TestClient

    from app.main import app

    secret = "smoke-secret-123"
    with TestClient(app) as c:
        r = c.get(f"/r/{secret}/upload")
        check("upload form renders (200)", r.status_code == 200 and "GPX" in r.text)
        r = c.get("/r/wrong-secret/upload")
        check("wrong secret -> 404", r.status_code == 404)
        r = c.get("/static/styles/tokens.css")
        check("static CSS served", r.status_code == 200 and "--accent-primary" in r.text)
        r = c.get("/health")
        check("existing /health still works", r.status_code == 200)
        # Firestore-backed route: 503 without ADC, 200 with.
        r = c.get(f"/r/{secret}/reports")
        if r.status_code == 200:
            check("reports list works (Firestore available)", True)
        else:
            check("reports list returns 503 without Firestore", r.status_code == 503)


def test_gcp_optional() -> None:
    section("GCP connectivity (optional)")
    try:
        from google.auth import default as ga_default

        ga_default()
    except Exception as e:
        skip("Firestore/GCS connectivity", f"no ADC ({type(e).__name__})")
        return
    from google.cloud import firestore, storage

    from app.config import get_settings

    s = get_settings()
    try:
        db = firestore.Client(project=s.gcp_project_id)
        list(db.collection("rides").limit(1).stream())
        check("Firestore reachable", True)
    except Exception as e:
        check("Firestore reachable", False, str(e))
    try:
        bucket = storage.Client(project=s.gcp_project_id).bucket(s.gcs_bucket)
        check("GCS bucket exists", bucket.exists())
    except Exception as e:
        check("GCS bucket exists", False, str(e))


def main() -> int:
    gpx_path = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_GPX
    print(f"Ride-report smoke test (GPX: {gpx_path})")

    test_config_and_security()
    if gpx_path.exists():
        track, _ = test_gpx_and_summary(gpx_path)
        test_masking(track)
        test_ogp(track)
    else:
        skip("GPX/masking/OGP tests", f"GPX not found: {gpx_path}")
    test_ogp_meta()
    test_cost_estimate()
    test_app_and_routes()
    test_gcp_optional()

    print(f"\n=== {_passed} passed, {_failed} failed, {_skipped} skipped ===")
    return 1 if _failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
