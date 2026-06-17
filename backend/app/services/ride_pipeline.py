"""Ride-report generation pipeline (synchronous, runs in a worker thread).

Ported from ``~/work/managed-agents-test/ride_report.py`` and adapted to the
backend. The whole pipeline is synchronous (it reuses the synchronous Anthropic
Managed Agents SDK and Files API) and is launched from the request handler via
``asyncio.to_thread`` so it never blocks the event loop.

Responsibilities:
    1. Parse the GPX and compute the (full-track) ride summary.
    2. Upload the GPX to the Anthropic Files API.
    3. Create a Managed Agents session reusing the existing ENV/AGENT and the
       rider memory store (read_write). The agent system prompt / skill / memory
       are NOT modified — only the per-request kickoff message is supplied.
    4. Stream the session, handling the custom tools (get_pass_coords,
       render_screenshot) and returning their results.
    5. Download the produced dashboard.html and store it (private) in GCS.
    6. Mark the ride/job completed and send a Discord notification.

Errors mark the ride/job ``failed`` and attempt a Discord failure notice; a
failed Discord delivery never fails the job (logged only).
"""

from __future__ import annotations

import logging
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from ..config import Settings, estimate_cost_usd
from ..schemas import RideRecord
from . import (
    agent_tools,
    anthropic_files,
    dashboard_extract,
    discord,
    firestore_store,
    gcs_store,
)
from .firestore_store import now_utc
from .gpx_utils import parse_gpx

if TYPE_CHECKING:
    from ..clients import AppClients

logger = logging.getLogger(__name__)

DASHBOARD_FILENAME = "dashboard.html"

# Memory-store attach instructions — copied verbatim from ride_report.py so the
# agent's established memory behavior is preserved.
_MEMORY_INSTRUCTIONS = (
    "/mnt/memory/rider-profile/ に過去のライド分析が蓄積されている。"
    "レポート生成前に必ず一度ディレクトリを ls で見渡し、関連ファイルを読んで"
    "から今回のライドを書くこと。今回新たに学んだことは "
    "rides/<日付>_<コース名>.md に追記し、必要なら rider_profile.md や "
    "recent_learnings.md も更新する。"
)


def _capture_and_store_usage(client: object, db: object, ride_id: str, session_id: str) -> None:
    """Retrieve a session's token usage (read-only) and persist cost fields.

    Never raises — usage accounting must not affect ride processing. Records the
    cache read/creation/fresh/output token counts, an estimated USD cost, and the
    session's active processing seconds. Called from both the success and failure
    paths so failed-session cost is also captured.

    Args:
        client: Synchronous Anthropic client.
        db: Firestore client.
        ride_id: Ride document id to patch.
        session_id: The session to read usage from.
    """
    try:
        s = client.beta.sessions.retrieve(  # type: ignore[attr-defined]
            session_id, betas=[anthropic_files.FILES_BETA]
        )
        u = s.usage
        cc = getattr(u, "cache_creation", None)
        cc5 = (getattr(cc, "ephemeral_5m_input_tokens", 0) or 0) if cc else 0
        cc1 = (getattr(cc, "ephemeral_1h_input_tokens", 0) or 0) if cc else 0
        fresh = u.input_tokens or 0
        cache_read = u.cache_read_input_tokens or 0
        output = u.output_tokens or 0
        cost = estimate_cost_usd(fresh, cache_read, cc5, cc1, output)
        stats = getattr(s, "stats", None)
        active = getattr(stats, "active_seconds", None) if stats else None
        firestore_store.update_ride(
            db,
            ride_id,
            {
                "usage_cache_read_tokens": cache_read,
                "usage_cache_creation_tokens": cc5 + cc1,
                "usage_fresh_input_tokens": fresh,
                "usage_output_tokens": output,
                "usage_total_cost_usd": round(cost, 4),
                "session_duration_sec": int(active) if active else None,
            },
        )
        logger.info(
            "[ride %s] usage read=%d create=%d fresh=%d out=%d cost=$%.3f",
            ride_id, cache_read, cc5 + cc1, fresh, output, cost,
        )
    except Exception:
        logger.exception("[ride %s] usage capture failed (non-fatal)", ride_id)


def _kickoff_prompt(mount_path: str, course_name: str, ride_date: str) -> str:
    """Build the per-request kickoff message (unchanged from ride_report.py)."""
    return f"""次のGPXファイルからライドレポートのHTMLダッシュボードを作成してください。

- GPXファイルのパス: {mount_path}
- コース名(暫定): {course_name}
- ライド日(JST): {ride_date}
- ライダー情報: 関西在住、グラベルバイク、普段は50〜100kmのライドをこなす
  （自分のプロフィールに合わせて編集してください）

system promptに従い、Step 6では get_pass_coords custom tool を使って
峠座標を取得し、最終的に /mnt/session/outputs/dashboard.html を出力してください。

なお、レポートのタイトル（dashboard の <h1>）は SNS（X）で共有されることを
前提に、次の方針で生成してください（既存の番号付きステップはそのまま守ること）:
- 構成: 季節・情景のフック + 主要な峠/エリア名 + 距離か獲得標高のうち印象的な方
  例:「年末の生駒山系縦走 — 清滝峠・暗峠 82km」
     「最大14%の壁を越えて — 暗峠 505m」
- 長さ: 全角25〜35文字程度。X の OGP カードは全角40文字前後で切られるため、
  フックと峠名を必ず前半に置くこと。
- 禁止: 誇張・釣りタイトル（「衝撃の」「ヤバすぎる」等）、GPXデータにない事実の
  創作、絵文字。
- 上で渡した「コース名(暫定)」はファイル名由来の内部値なので、タイトルには
  使わず必ず上記方針で作り直すこと。"""


def _compute_summary(db_update: dict[str, object], gpx_bytes: bytes, ride: RideRecord) -> None:
    """Parse GPX and fill the ride summary into the update dict and record."""
    track = parse_gpx(gpx_bytes)
    ride.summary.distance_km = round(track.distance_km(), 2)
    ride.summary.elevation_gain_m = round(track.elevation_gain_m(), 1)
    ride.summary.duration_min = track.duration_min()
    ride.summary.point_count = track.point_count
    db_update["summary"] = ride.summary.model_dump(mode="python")


def run_ride_report(
    clients: AppClients,
    settings: Settings,
    ride: RideRecord,
    job_id: str,
    gpx_bytes: bytes,
    secret: str,
) -> None:
    """Execute the full ride-report pipeline for one ride (blocking).

    Args:
        clients: Shared app clients (Anthropic/Firestore/GCS/browser).
        settings: Resolved settings (agent ids, webhook, urls).
        ride: The ride record (status=queued); mutated as work progresses.
        job_id: The associated job id for progress updates.
        gpx_bytes: Raw GPX content.
        secret: Report-space secret (for the Discord admin link).
    """
    db = clients.firestore
    client = clients.anthropic_client
    assert db is not None and client is not None  # guarded by the caller

    def progress(msg: str) -> None:
        logger.info("[ride %s] %s", ride.ride_id, msg)
        firestore_store.update_job(db, job_id, status="running", progress_message=msg)

    session_id: str | None = None
    try:
        firestore_store.update_ride(db, ride.ride_id, {"status": "running"})

        # 1. Summary from full track
        progress("GPXを解析中…")
        ride_update: dict[str, object] = {}
        _compute_summary(ride_update, gpx_bytes, ride)
        firestore_store.update_ride(db, ride.ride_id, ride_update)

        # Archive the source GPX (private, debug) — best effort.
        if clients.bucket is not None:
            try:
                src_path = gcs_store.source_gpx_path(ride.ride_id)
                gcs_store.upload_bytes(clients.bucket, src_path, gpx_bytes, "application/gpx+xml")
                firestore_store.update_ride(db, ride.ride_id, {"source_gcs_path": src_path})
            except Exception as e:
                logger.warning("source GPX archive failed: %s", e)

        # 2. Upload GPX to Files API
        progress("GPXをFiles APIにアップロード中…")
        with tempfile.NamedTemporaryFile(suffix=f"_{ride.gpx_filename}", delete=False) as tf:
            tf.write(gpx_bytes)
            tmp_gpx = Path(tf.name)
        try:
            uploaded = anthropic_files.upload_gpx(client, tmp_gpx)
        finally:
            tmp_gpx.unlink(missing_ok=True)

        # 3. Create session (reuse ENV/AGENT + rider memory store)
        progress("セッションを起動中…")
        mount_path = f"/mnt/session/uploads/{ride.gpx_filename}"
        resources: list[dict[str, object]] = [
            {"type": "file", "file_id": uploaded.id, "mount_path": mount_path},
        ]
        if settings.rider_store_id:
            resources.append(
                {
                    "type": "memory_store",
                    "memory_store_id": settings.rider_store_id,
                    "access": "read_write",
                    "instructions": _MEMORY_INSTRUCTIONS,
                }
            )
        assert settings.agent_id is not None and settings.env_id is not None
        session = client.beta.sessions.create(
            agent=settings.agent_id,
            environment_id=settings.env_id,
            resources=resources,  # type: ignore[arg-type]
            title=f"Ride report: {ride.course_name}"[:80],
        )
        session_id = session.id
        logger.info("[ride %s] session %s", ride.ride_id, session.id)

        # 4. Stream + custom tool handling
        progress("エージェントがレポートを生成中…")
        _run_stream(clients, client, session.id, mount_path, ride.course_name, ride.ride_date)

        # 5. Download dashboard.html
        progress("ダッシュボードを取得中…")
        match = anthropic_files.find_session_file(client, session.id, DASHBOARD_FILENAME)
        if match is None:
            raise RuntimeError("agent did not produce dashboard.html")
        html = anthropic_files.download_bytes(client, match.id).decode("utf-8")

        # Store dashboard (private) in GCS
        if clients.bucket is None:
            raise RuntimeError("GCS bucket unavailable; cannot store dashboard")
        dash_path = gcs_store.private_dashboard_path(ride.ride_id)
        gcs_store.upload_text(clients.bucket, dash_path, html, "text/html; charset=utf-8")

        # Adopt the dashboard as the single source of truth: take the agent's
        # title and headline metrics from the rendered dashboard so the admin
        # page, Discord and OGP all match what the user sees. The backend
        # gpx_utils summary remains the fallback for anything not parseable.
        metrics = dashboard_extract.extract_metrics(html)
        completed_fields: dict[str, object] = {
            "status": "completed",
            "dashboard_gcs_path": dash_path,
        }
        if metrics.title:
            ride.display_title = metrics.title
            completed_fields["display_title"] = metrics.title
        if metrics.distance_km is not None:
            ride.summary.distance_km = metrics.distance_km
        if metrics.elevation_gain_m is not None:
            ride.summary.elevation_gain_m = metrics.elevation_gain_m
        if metrics.duration_min is not None:
            ride.summary.duration_min = metrics.duration_min
        completed_fields["summary"] = ride.summary.model_dump(mode="python")

        # 6. Mark completed
        ride.status = "completed"
        ride.dashboard_gcs_path = dash_path
        ride.completed_at = now_utc()
        completed_fields["completed_at"] = ride.completed_at
        firestore_store.update_ride(db, ride.ride_id, completed_fields)
        firestore_store.update_job(db, job_id, status="completed", progress_message="完了")

        # Record token usage / cost (read-only; never fails the job)
        _capture_and_store_usage(client, db, ride.ride_id, session_id)

        # Discord success notification (failure here never fails the job)
        if settings.discord_webhook_url:
            ok = discord.notify_completed(
                settings.discord_webhook_url,
                ride,
                base_url=settings.public_base_url,
                secret=secret,
            )
            if not ok:
                logger.warning("[ride %s] Discord completion notice failed", ride.ride_id)

    except Exception as e:
        logger.exception("[ride %s] pipeline failed", ride.ride_id)
        err = f"{type(e).__name__}: {e}"
        try:
            firestore_store.update_ride(
                db, ride.ride_id, {"status": "failed", "error_message": err}
            )
            firestore_store.update_job(db, job_id, status="failed", error_message=err)
        except Exception:
            logger.exception("[ride %s] failed to persist failure state", ride.ride_id)
        # Capture cost even for failed sessions (this is the key metric: failed
        # sessions still incur token cost).
        if session_id is not None:
            _capture_and_store_usage(client, db, ride.ride_id, session_id)
        if settings.discord_webhook_url:
            try:
                discord.notify_failed(
                    settings.discord_webhook_url,
                    ride,
                    err,
                    base_url=settings.public_base_url,
                    secret=secret,
                )
            except Exception:
                logger.warning("[ride %s] Discord failure notice failed", ride.ride_id)


def _run_stream(
    clients: AppClients,
    client: object,
    session_id: str,
    mount_path: str,
    course_name: str,
    ride_date: str,
) -> None:
    """Drive the bidirectional session stream, handling custom tool calls.

    Mirrors ride_report.py's loop: open the stream, send the kickoff message,
    then for each ``agent.custom_tool_use`` event run the handler and send back
    a ``user.custom_tool_result``. Breaks on idle (non-action) or termination.

    Args:
        clients: Shared app clients (for tool handlers).
        client: Synchronous Anthropic client.
        session_id: Active session id.
        mount_path: GPX mount path passed in the kickoff prompt.
        course_name: Course name for the kickoff prompt.
        ride_date: Ride date for the kickoff prompt.
    """
    prompt = _kickoff_prompt(mount_path, course_name, ride_date)

    with client.beta.sessions.events.stream(session_id=session_id) as stream:  # type: ignore[attr-defined]
        client.beta.sessions.events.send(  # type: ignore[attr-defined]
            session_id=session_id,
            events=[{"type": "user.message", "content": [{"type": "text", "text": prompt}]}],
        )

        for event in stream:
            etype = event.type
            if etype == "agent.custom_tool_use":
                block, is_error = agent_tools.handle_tool_call(
                    clients, client, session_id, event.name, event.input  # type: ignore[arg-type]
                )
                client.beta.sessions.events.send(  # type: ignore[attr-defined]
                    session_id=session_id,
                    events=[
                        {
                            "type": "user.custom_tool_result",
                            "custom_tool_use_id": event.id,
                            "content": [block],
                            "is_error": is_error,
                        }
                    ],
                )
            elif etype == "session.status_idle":
                if event.stop_reason.type != "requires_action":
                    break
            elif etype == "session.status_terminated":
                logger.warning("session %s terminated", session_id)
                break
