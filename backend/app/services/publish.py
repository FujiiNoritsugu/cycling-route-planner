"""Publish flow (W3): issue a public, start-masked copy of a ride report.

Given a completed ride, this:
    1. Loads the private dashboard HTML and the source GPX from GCS.
    2. Builds the start-masked public dashboard (route_masking) and injects OGP
       meta tags.
    3. Generates the OGP card PNG from the masked coordinates (best-effort: a
       Playwright failure only clears the og_generated flag).
    4. Uploads both to GCS (public/ prefix) and flips the ride to public in
       Firestore, allocating a public_id.

Runs synchronously (GCS/Firestore blocking + screenshot bridge); the route
handler invokes it via ``asyncio.to_thread``.
"""

from __future__ import annotations

import logging
import uuid
from typing import TYPE_CHECKING

from ..config import HOME_MASK_RADIUS_M, Settings
from ..schemas import PublishResponse, RideRecord
from . import firestore_store, gcs_store, og_card, route_masking
from .gpx_utils import parse_gpx

if TYPE_CHECKING:
    from ..clients import AppClients

logger = logging.getLogger(__name__)


def _public_urls(base_url: str | None, public_id: str) -> tuple[str, str]:
    """Return (public_dashboard_url, og_image_url) as absolute URLs."""
    base = (base_url or "").rstrip("/")
    return (
        f"{base}/public/ride/{public_id}",
        f"{base}/public/ride/{public_id}/og.png",
    )


def _inject_ogp(html: str, *, title: str, description: str, image_url: str, page_url: str) -> str:
    """Inject OGP / Twitter card meta tags into the dashboard ``<head>``.

    Args:
        html: Masked dashboard HTML.
        title: og:title.
        description: og:description.
        image_url: Absolute og:image URL.
        page_url: Absolute og:url.

    Returns:
        HTML with meta tags inserted right after ``<head>``.
    """
    import html as html_lib

    t = html_lib.escape(title, quote=True)
    d = html_lib.escape(description, quote=True)
    tags = (
        '\n<meta property="og:type" content="article">'
        f'\n<meta property="og:title" content="{t}">'
        f'\n<meta property="og:description" content="{d}">'
        f'\n<meta property="og:image" content="{image_url}">'
        f'\n<meta property="og:url" content="{page_url}">'
        '\n<meta name="twitter:card" content="summary_large_image">'
        f'\n<meta name="twitter:title" content="{t}">'
        f'\n<meta name="twitter:description" content="{d}">'
        f'\n<meta name="twitter:image" content="{image_url}">'
    )
    lower = html.lower()
    idx = lower.find("<head>")
    if idx == -1:
        # No <head>: prepend a minimal one.
        return f"<head>{tags}\n</head>{html}"
    insert_at = idx + len("<head>")
    return html[:insert_at] + tags + html[insert_at:]


def publish_ride(
    clients: AppClients,
    settings: Settings,
    ride: RideRecord,
    secret: str,
) -> PublishResponse:
    """Create and store the public, masked copy of a completed ride.

    Args:
        clients: Shared app clients.
        settings: Resolved settings (home coords, base URL).
        ride: The completed ride record.
        secret: Report-space secret (unused for public URLs; kept for symmetry).

    Returns:
        :class:`PublishResponse` with the public URLs.

    Raises:
        RuntimeError: If prerequisites are missing (bucket, dashboard, home
            coords) or if masking could not be verified (fail-closed).
    """
    db = clients.firestore
    bucket = clients.bucket
    if db is None or bucket is None:
        raise RuntimeError("Firestore/GCS unavailable; cannot publish")
    if not ride.dashboard_gcs_path:
        raise RuntimeError("ride has no dashboard to publish")
    if not settings.has_home_coords:
        raise RuntimeError("HOME_LAT/HOME_LNG not configured; cannot mask start")

    home = (float(settings.home_lat), float(settings.home_lng))  # type: ignore[arg-type]

    # Reuse an existing public_id if already published, else allocate one.
    public_id = ride.public_id or uuid.uuid4().hex
    page_url, image_url = _public_urls(settings.public_base_url, public_id)

    # 1. Load private dashboard + source GPX
    private_html = gcs_store.download_text(bucket, ride.dashboard_gcs_path)
    masked_coords: list[tuple[float, float]] = []
    if ride.source_gcs_path:
        try:
            gpx_bytes = gcs_store.download_bytes(bucket, ride.source_gcs_path)
            track = parse_gpx(gpx_bytes)
            masked_coords = route_masking.mask_coords(track.coords, home, HOME_MASK_RADIUS_M)
        except Exception as e:
            logger.warning("could not load source GPX for OGP: %s", e)

    # Public-facing title: the agent's dashboard title (not the filename-derived
    # course_name). Fall back to a formatted string if it was never captured.
    public_title = ride.display_title or (
        f"{ride.ride_date} のライド ({ride.summary.distance_km:.0f}km)"
    )

    # 2. Mask the dashboard HTML (coords + start markers, then place-name text)
    masked_html = route_masking.mask_dashboard_html(private_html, home, HOME_MASK_RADIUS_M)
    masked_html = route_masking.scrub_place_names(
        masked_html, settings.home_city, settings.home_place_names
    )
    masked_html = _inject_ogp(
        masked_html,
        title=public_title,
        description=(
            f"{ride.summary.distance_km:.1f}km / "
            f"{round(ride.summary.elevation_gain_m)}m / {ride.ride_date}"
        ),
        image_url=image_url,
        page_url=page_url,
    )

    # 3. OGP card (best-effort)
    og_generated = False
    og_path: str | None = None
    if masked_coords:
        try:
            png = og_card.generate_og_png(
                clients, public_title, ride.ride_date, ride.summary, masked_coords
            )
            og_path = gcs_store.public_og_path(public_id)
            gcs_store.upload_bytes(bucket, og_path, png, "image/png")
            og_generated = True
        except Exception as e:
            logger.warning("OGP card generation failed (continuing): %s", e)

    # 4. Upload masked dashboard + flip Firestore state
    pub_dash_path = gcs_store.public_dashboard_path(public_id)
    gcs_store.upload_text(bucket, pub_dash_path, masked_html, "text/html; charset=utf-8")

    fields = {
        "is_public": True,
        "public_id": public_id,
        "public_dashboard_gcs_path": pub_dash_path,
        "public_og_image_gcs_path": og_path,
        "og_generated": og_generated,
    }
    firestore_store.update_ride(db, ride.ride_id, fields)

    return PublishResponse(
        public_id=public_id,
        public_url=page_url,
        og_image_url=image_url,
        og_generated=og_generated,
    )
