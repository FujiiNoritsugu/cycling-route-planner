"""Discord webhook notifications (synchronous).

Sends a rich embed when a ride report completes or fails. Failures to deliver
are swallowed by the caller's policy (the job is still considered complete);
this module only reports success/failure via the return value and logging.
"""

from __future__ import annotations

import logging

import httpx

from ..schemas import RideRecord

logger = logging.getLogger(__name__)

_COLOR_OK = 0x6F8A3B  # --pos green
_COLOR_FAIL = 0xB34B2A  # --neg red


def _admin_url(base_url: str | None, secret: str, ride_id: str) -> str:
    """Build the private admin report URL for the embed."""
    base = (base_url or "").rstrip("/")
    return f"{base}/r/{secret}/reports/{ride_id}"


def notify_completed(
    webhook_url: str,
    ride: RideRecord,
    *,
    base_url: str | None,
    secret: str,
) -> bool:
    """Send a completion notification embed.

    Args:
        webhook_url: Discord webhook URL.
        ride: The completed ride record.
        base_url: Public base URL for building the admin link.
        secret: Report-space secret for the admin link.

    Returns:
        True if Discord accepted the webhook, False otherwise.
    """
    s = ride.summary
    embed = {
        "title": f"🚴 ライドレポート完成 — {ride.course_name}",
        "color": _COLOR_OK,
        "description": f"[管理ページを開く]({_admin_url(base_url, secret, ride.ride_id)})",
        "fields": [
            {"name": "距離", "value": f"{s.distance_km:.1f} km", "inline": True},
            {"name": "獲得標高", "value": f"{round(s.elevation_gain_m)} m", "inline": True},
            {
                "name": "走行時間",
                "value": f"{s.duration_min // 60}:{s.duration_min % 60:02d}",
                "inline": True,
            },
            {"name": "ライド日", "value": ride.ride_date, "inline": False},
        ],
    }
    return _post(webhook_url, {"embeds": [embed]})


def notify_failed(
    webhook_url: str,
    ride: RideRecord,
    error_summary: str,
    *,
    base_url: str | None,
    secret: str,
) -> bool:
    """Send a failure notification embed.

    Args:
        webhook_url: Discord webhook URL.
        ride: The failed ride record.
        error_summary: Short error description.
        base_url: Public base URL for building the admin link.
        secret: Report-space secret for the admin link.

    Returns:
        True if Discord accepted the webhook, False otherwise.
    """
    embed = {
        "title": f"⚠️ ライドレポート生成失敗 — {ride.course_name}",
        "color": _COLOR_FAIL,
        "description": (
            f"[管理ページを開く]({_admin_url(base_url, secret, ride.ride_id)})"
        ),
        "fields": [
            {"name": "エラー", "value": error_summary[:1000] or "(詳細なし)", "inline": False},
        ],
    }
    return _post(webhook_url, {"embeds": [embed]})


def _post(webhook_url: str, payload: dict[str, object]) -> bool:
    """POST a payload to the Discord webhook, returning success."""
    try:
        resp = httpx.post(webhook_url, json=payload, timeout=10.0)
        resp.raise_for_status()
        return True
    except httpx.HTTPError as e:
        logger.warning("Discord webhook delivery failed: %s", e)
        return False
