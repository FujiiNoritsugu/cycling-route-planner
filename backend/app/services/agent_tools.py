"""Custom tool handlers for the Managed Agents ride-report session.

Ported from ``ride_report.py``. Two tools the agent (v19) calls:

* ``get_pass_coords`` — look up coordinates for a Japanese pass/peak. The
  original hit the deployed backend's ``/api/geocode`` over HTTP; since we now
  run *inside* that backend we call the in-process async ``Geocoder`` directly
  (reusing the configured ORS key) via the main event loop.
* ``render_screenshot`` — fetch an HTML file the agent wrote to the session,
  screenshot it with the shared Playwright browser, and return an image block.

All handlers run inside the pipeline's worker thread and therefore use the
synchronous Anthropic client plus the thread-safe screenshot bridge on
:class:`app.clients.AppClients`.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from typing import TYPE_CHECKING, Any

import anthropic

from . import anthropic_files

if TYPE_CHECKING:
    from ..clients import AppClients

logger = logging.getLogger(__name__)


def get_pass_coords(clients: AppClients, name: str) -> dict[str, Any]:
    """Look up coordinates for a named pass/peak using the in-process geocoder.

    Args:
        clients: Shared app clients (provides the main event loop).
        name: Place name to geocode.

    Returns:
        Dict with lat/lng/name, or a note explaining a miss/error.
    """
    try:
        from planner.geocode import Geocoder

        async def _lookup() -> list[Any]:
            geocoder = Geocoder()
            return list(await geocoder.geocode(name, "JP"))

        fut = asyncio.run_coroutine_threadsafe(_lookup(), clients.loop)
        results = fut.result(timeout=15)
        if not results:
            return {"lat": None, "lng": None, "name": None, "note": "no result"}
        top = results[0]
        return {"lat": top.lat, "lng": top.lng, "name": top.name}
    except Exception as e:  # geocoder/network/timeout
        logger.warning("get_pass_coords(%s) failed: %s", name, e)
        return {"lat": None, "lng": None, "name": None, "note": f"error: {e}"}


def render_screenshot(
    clients: AppClients,
    client: anthropic.Anthropic,
    session_id: str,
    inp: dict[str, Any],
) -> tuple[dict[str, Any], bool]:
    """Screenshot an HTML file the agent wrote to the session output.

    Args:
        clients: Shared app clients (provides the screenshot bridge).
        client: Synchronous Anthropic client (for Files API).
        session_id: Active session id.
        inp: Tool input: ``filename`` plus optional viewport_width/height/full_page.

    Returns:
        Tuple ``(block, is_error)`` where ``block`` is either an image content
        block (on success) or an ``{"error": ...}`` payload (on failure).
    """
    filename = inp["filename"]
    vw = int(inp.get("viewport_width") or 1280)
    vh = int(inp.get("viewport_height") or 800)
    full_page = bool(inp.get("full_page", True))

    match = anthropic_files.find_session_file(client, session_id, filename)
    if not match:
        return ({"error": f"{filename} not indexed by Files API"}, True)

    try:
        html = anthropic_files.download_bytes(client, match.id).decode("utf-8")
        png = clients.screenshot_sync(
            html, viewport_width=vw, viewport_height=vh, full_page=full_page
        )
        data = base64.standard_b64encode(png).decode()
        block = {
            "type": "image",
            "source": {"type": "base64", "media_type": "image/png", "data": data},
        }
        return (block, False)
    except Exception as e:
        logger.warning("render_screenshot(%s) failed: %s", filename, e)
        return ({"error": f"render_screenshot failed: {e}"}, True)


def handle_tool_call(
    clients: AppClients,
    client: anthropic.Anthropic,
    session_id: str,
    name: str,
    tool_input: dict[str, Any],
) -> tuple[dict[str, Any], bool]:
    """Dispatch a custom tool call to its handler.

    Args:
        clients: Shared app clients.
        client: Synchronous Anthropic client.
        session_id: Active session id.
        name: Tool name.
        tool_input: Tool input payload.

    Returns:
        Tuple ``(content_block, is_error)`` ready to send as a custom_tool_result.
    """
    if name == "get_pass_coords":
        try:
            result = get_pass_coords(clients, tool_input["name"])
            return ({"type": "text", "text": json.dumps(result, ensure_ascii=False)}, False)
        except Exception as e:
            return ({"type": "text", "text": f"Tool execution failed: {e}"}, True)

    if name == "render_screenshot":
        try:
            block, is_error = render_screenshot(clients, client, session_id, tool_input)
            if block.get("type") == "image":
                return (block, is_error)
            return ({"type": "text", "text": json.dumps(block, ensure_ascii=False)}, is_error)
        except Exception as e:
            return ({"type": "text", "text": f"render_screenshot failed: {e}"}, True)

    return ({"type": "text", "text": f"Unknown tool: {name}"}, True)
