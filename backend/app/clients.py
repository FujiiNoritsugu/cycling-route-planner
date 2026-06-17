"""Long-lived external clients, initialized once at app startup.

Per the Cloud Run + min-instances=1 design, Firestore, GCS, the Anthropic
client, the Jinja2 environment and a single Playwright Chromium browser are
created once in the FastAPI lifespan and reused across requests. This keeps
latency low and avoids per-request browser launches.

Threading note: the ride pipeline runs in a worker thread (``asyncio.to_thread``)
because it reuses the synchronous Anthropic Managed Agents SDK. Playwright
browser objects are bound to the event loop they were created on, so the worker
thread must NOT drive the browser directly. Instead it schedules screenshot
coroutines back onto the main loop via ``asyncio.run_coroutine_threadsafe``
(see :func:`AppClients.screenshot_sync`). Firestore and GCS clients are plain
blocking clients and are safe to call from the worker thread.
"""

from __future__ import annotations

import asyncio
import logging
from concurrent.futures import Future
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import anthropic
from fastapi import Request
from jinja2 import Environment, FileSystemLoader, select_autoescape

from .config import get_settings

if TYPE_CHECKING:  # avoid hard import cost / optional-dep issues at type-check
    from google.cloud.firestore import Client as FirestoreClient
    from google.cloud.storage import Bucket
    from playwright.async_api import Browser, Playwright

logger = logging.getLogger(__name__)

_TEMPLATES_DIR = Path(__file__).parent / "templates"

# Chromium launch flags suitable for a container (no sandbox, low shared mem).
_CHROMIUM_ARGS = ["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"]


@dataclass
class AppClients:
    """Container for shared, long-lived clients."""

    jinja: Environment
    loop: asyncio.AbstractEventLoop
    anthropic_client: anthropic.Anthropic | None = None
    firestore: FirestoreClient | None = None
    bucket: Bucket | None = None
    playwright: Playwright | None = None
    browser: Browser | None = None

    async def screenshot(
        self,
        html: str,
        *,
        viewport_width: int = 1280,
        viewport_height: int = 800,
        full_page: bool = True,
    ) -> bytes:
        """Render an HTML string to a PNG using the shared browser (async).

        Runs on the event loop the browser was created on.

        Args:
            html: Full HTML document to render.
            viewport_width: Viewport width in pixels.
            viewport_height: Viewport height in pixels.
            full_page: Whether to capture the full scrollable page.

        Returns:
            PNG image bytes.

        Raises:
            RuntimeError: If the browser is not available.
        """
        if self.browser is None:
            raise RuntimeError("Playwright browser is not initialized")
        context = await self.browser.new_context(
            viewport={"width": viewport_width, "height": viewport_height},
            device_scale_factor=1,
        )
        try:
            page = await context.new_page()
            await page.set_content(html, wait_until="networkidle")
            png: bytes = await page.screenshot(full_page=full_page, type="png")
            return png
        finally:
            await context.close()

    def screenshot_sync(
        self,
        html: str,
        *,
        viewport_width: int = 1280,
        viewport_height: int = 800,
        full_page: bool = True,
        timeout_s: float = 60.0,
    ) -> bytes:
        """Render HTML to PNG from a worker thread.

        Schedules :meth:`screenshot` on the main event loop and blocks for the
        result. Safe to call from inside ``asyncio.to_thread``.

        Args:
            html: Full HTML document to render.
            viewport_width: Viewport width in pixels.
            viewport_height: Viewport height in pixels.
            full_page: Whether to capture the full scrollable page.
            timeout_s: Maximum seconds to wait.

        Returns:
            PNG image bytes.
        """
        fut: Future[bytes] = asyncio.run_coroutine_threadsafe(
            self.screenshot(
                html,
                viewport_width=viewport_width,
                viewport_height=viewport_height,
                full_page=full_page,
            ),
            self.loop,
        )
        return fut.result(timeout=timeout_s)


async def startup_clients() -> AppClients:
    """Initialize all shared clients. Never raises for optional backends.

    GCP clients and the browser are initialized best-effort: if credentials or
    the browser binary are unavailable (e.g. local dev without ADC), the
    corresponding field is left ``None`` and a warning is logged so the rest of
    the app (existing /api/* routes) still boots.

    Returns:
        Populated :class:`AppClients`.
    """
    settings = get_settings()
    jinja = Environment(
        loader=FileSystemLoader(str(_TEMPLATES_DIR)),
        autoescape=select_autoescape(["html", "xml"]),
        enable_async=False,
    )
    clients = AppClients(jinja=jinja, loop=asyncio.get_running_loop())

    # Anthropic (synchronous Managed Agents SDK, used inside the worker thread).
    if settings.anthropic_api_key:
        try:
            clients.anthropic_client = anthropic.Anthropic(api_key=settings.anthropic_api_key)
        except Exception as e:  # pragma: no cover - defensive
            logger.warning("Anthropic client init failed: %s", e)
    else:
        logger.warning("ANTHROPIC_API_KEY not set; ride-report generation disabled")

    # Firestore
    try:
        from google.cloud import firestore

        clients.firestore = firestore.Client(project=settings.gcp_project_id)
    except Exception as e:
        logger.warning("Firestore client init failed (ride-report persistence off): %s", e)

    # GCS bucket handle
    try:
        from google.cloud import storage

        storage_client = storage.Client(project=settings.gcp_project_id)
        clients.bucket = storage_client.bucket(settings.gcs_bucket)
    except Exception as e:
        logger.warning("GCS client init failed (artifact storage off): %s", e)

    # Playwright browser (shared, one Chromium instance)
    try:
        from playwright.async_api import async_playwright

        clients.playwright = await async_playwright().start()
        clients.browser = await clients.playwright.chromium.launch(args=_CHROMIUM_ARGS)
        logger.info("Playwright Chromium launched")
    except Exception as e:
        logger.warning("Playwright init failed (screenshots/OGP off): %s", e)

    return clients


async def shutdown_clients(clients: AppClients | None) -> None:
    """Tear down shared clients started by :func:`startup_clients`.

    Args:
        clients: The clients container, or None if startup never ran.
    """
    if clients is None:
        return
    if clients.browser is not None:
        try:
            await clients.browser.close()
        except Exception as e:  # pragma: no cover - defensive
            logger.warning("Browser close failed: %s", e)
    if clients.playwright is not None:
        try:
            await clients.playwright.stop()
        except Exception as e:  # pragma: no cover - defensive
            logger.warning("Playwright stop failed: %s", e)


def get_clients(request: Request) -> AppClients:
    """FastAPI dependency: fetch the shared clients from app state.

    Args:
        request: The incoming request (must be annotated as ``Request`` so
            FastAPI injects it rather than treating it as a query parameter).

    Returns:
        The application's :class:`AppClients`.
    """
    return request.app.state.clients  # type: ignore[no-any-return]
