"""Ride-report endpoints.

Two URL spaces:

* ``/r/{secret}/...`` — private, gated by the shared secret (owner only):
  upload form, upload API, job status, report list/detail, private dashboard
  proxy, and publish action.
* ``/public/ride/{public_id}...`` — unauthenticated public delivery of the
  start-masked dashboard and OGP card image (served via Cloud Run from GCS).

Background generation is launched with ``asyncio.create_task`` wrapping
``asyncio.to_thread`` so the request returns immediately while the synchronous
pipeline runs in a worker thread. A semaphore bounds concurrent generations
(Chromium is memory-heavy). On Cloud Run this requires ``--no-cpu-throttling``
so the task keeps running after the response is sent.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, Response

from ..clients import AppClients, get_clients
from ..config import MAX_UPLOAD_BYTES, USD_JPY_RATE, Settings, get_settings
from ..schemas import (
    JobRecord,
    RideRecord,
    RideReportAccepted,
)
from ..security import verify_secret
from ..services import firestore_store, gcs_store, publish
from ..services.firestore_store import now_utc
from ..services.ride_pipeline import run_ride_report

logger = logging.getLogger(__name__)

router = APIRouter(tags=["ride-report"])

# Keep strong references to background tasks so they are not GC'd mid-flight,
# and bound concurrent generations (Chromium memory).
_BACKGROUND_TASKS: set[asyncio.Task[Any]] = set()
_GEN_SEMAPHORE = asyncio.Semaphore(2)

_MAX_MB = MAX_UPLOAD_BYTES // (1024 * 1024)


def _require_firestore(clients: AppClients) -> Any:
    """Return the Firestore client or raise 503 if unavailable."""
    if clients.firestore is None:
        raise HTTPException(status_code=503, detail="Persistence backend unavailable")
    return clients.firestore


def _require_bucket(clients: AppClients) -> Any:
    """Return the GCS bucket or raise 503 if unavailable."""
    if clients.bucket is None:
        raise HTTPException(status_code=503, detail="Storage backend unavailable")
    return clients.bucket


def _render(clients: AppClients, template: str, **ctx: Any) -> HTMLResponse:
    """Render a Jinja template to an HTMLResponse."""
    tmpl = clients.jinja.get_template(template)
    return HTMLResponse(tmpl.render(**ctx))


def _public_url(settings: Settings, public_id: str | None) -> str:
    """Absolute public dashboard URL for a ride (empty if not published)."""
    if not public_id:
        return ""
    base = (settings.public_base_url or "").rstrip("/")
    return f"{base}/public/ride/{public_id}"


# --- private: pages ---------------------------------------------------------

@router.get("/r/{secret}/upload", response_class=HTMLResponse)
async def upload_form(
    secret: str = Depends(verify_secret),
    clients: AppClients = Depends(get_clients),
) -> HTMLResponse:
    """Render the GPX upload form."""
    today = datetime.now(tz=UTC).astimezone().strftime("%Y-%m-%d")
    return _render(clients, "upload.html", secret=secret, today=today, max_mb=_MAX_MB)


@router.get("/r/{secret}/reports", response_class=HTMLResponse)
async def reports_list(
    secret: str = Depends(verify_secret),
    clients: AppClients = Depends(get_clients),
) -> HTMLResponse:
    """Render the admin report list."""
    db = _require_firestore(clients)
    rides = await asyncio.to_thread(firestore_store.list_rides, db)
    total_cost_usd = sum(r.usage_total_cost_usd or 0.0 for r in rides)
    return _render(
        clients,
        "reports.html",
        secret=secret,
        rides=rides,
        total_cost_usd=total_cost_usd,
        jpy_rate=USD_JPY_RATE,
    )


@router.get("/r/{secret}/reports/{ride_id}", response_class=HTMLResponse)
async def report_detail(
    ride_id: str,
    secret: str = Depends(verify_secret),
    clients: AppClients = Depends(get_clients),
    settings: Settings = Depends(get_settings),
) -> HTMLResponse:
    """Render a single report's detail/admin page."""
    db = _require_firestore(clients)
    ride = await asyncio.to_thread(firestore_store.get_ride, db, ride_id)
    if ride is None:
        raise HTTPException(status_code=404, detail="Not Found")
    return _render(
        clients,
        "report_detail.html",
        secret=secret,
        ride=ride,
        public_url=_public_url(settings, ride.public_id),
        jpy_rate=USD_JPY_RATE,
    )


@router.get("/r/{secret}/reports/{ride_id}/dashboard", response_class=HTMLResponse)
async def private_dashboard(
    ride_id: str,
    secret: str = Depends(verify_secret),
    clients: AppClients = Depends(get_clients),
) -> HTMLResponse:
    """Proxy the private dashboard HTML from GCS."""
    db = _require_firestore(clients)
    bucket = _require_bucket(clients)
    ride = await asyncio.to_thread(firestore_store.get_ride, db, ride_id)
    if ride is None or not ride.dashboard_gcs_path:
        raise HTTPException(status_code=404, detail="Not Found")
    try:
        html = await asyncio.to_thread(gcs_store.download_text, bucket, ride.dashboard_gcs_path)
    except Exception as e:
        raise HTTPException(status_code=404, detail="Dashboard not found") from e
    return HTMLResponse(html)


# --- private: APIs ----------------------------------------------------------

@router.post("/r/{secret}/api/ride_report")
async def create_ride_report(
    request: Request,
    secret: str = Depends(verify_secret),
    clients: AppClients = Depends(get_clients),
    settings: Settings = Depends(get_settings),
    course_name: str = Form(...),
    ride_date: str = Form(""),
    gpx: UploadFile = File(...),
) -> RideReportAccepted:
    """Accept a GPX upload, create ride+job docs, and launch generation.

    Returns immediately with the job/ride ids; the report is generated in the
    background and the user is notified via Discord on completion.
    """
    db = _require_firestore(clients)
    _require_bucket(clients)
    if clients.anthropic_client is None or not settings.has_anthropic_agent:
        raise HTTPException(status_code=503, detail="Agent backend not configured")

    # Read with a hard size cap (stay well under Cloud Run's 32MiB request limit).
    gpx_bytes = await gpx.read()
    if len(gpx_bytes) == 0:
        raise HTTPException(status_code=400, detail="Empty GPX file")
    if len(gpx_bytes) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413, detail=f"GPX exceeds {_MAX_MB}MB limit"
        )

    ride_id = uuid.uuid4().hex
    job_id = uuid.uuid4().hex
    created = now_utc()
    filename = gpx.filename or f"{ride_id}.gpx"

    ride = RideRecord(
        ride_id=ride_id,
        course_name=course_name,
        ride_date=ride_date or created.astimezone().strftime("%Y-%m-%d"),
        gpx_filename=filename,
        status="queued",
        created_at=created,
    )
    job = JobRecord(
        job_id=job_id,
        ride_id=ride_id,
        status="queued",
        started_at=created,
        updated_at=created,
        progress_message="受付完了",
    )
    await asyncio.to_thread(firestore_store.create_ride, db, ride)
    await asyncio.to_thread(firestore_store.create_job, db, job)

    # Launch background generation (survives the response on Cloud Run with
    # --no-cpu-throttling).
    task = asyncio.create_task(
        _run_generation(clients, settings, ride, job_id, gpx_bytes, secret)
    )
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)

    return RideReportAccepted(job_id=job_id, ride_id=ride_id, status="queued")


async def _run_generation(
    clients: AppClients,
    settings: Settings,
    ride: RideRecord,
    job_id: str,
    gpx_bytes: bytes,
    secret: str,
) -> None:
    """Background wrapper: bound concurrency, run the blocking pipeline in a thread."""
    async with _GEN_SEMAPHORE:
        try:
            await asyncio.to_thread(
                run_ride_report, clients, settings, ride, job_id, gpx_bytes, secret
            )
        except Exception:  # pragma: no cover - pipeline already self-handles
            logger.exception("background generation crashed for ride %s", ride.ride_id)


@router.get("/r/{secret}/jobs/{job_id}")
async def job_status(
    job_id: str,
    secret: str = Depends(verify_secret),
    clients: AppClients = Depends(get_clients),
) -> JSONResponse:
    """Return job status JSON for progress polling."""
    db = _require_firestore(clients)
    job = await asyncio.to_thread(firestore_store.get_job, db, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Not Found")
    return JSONResponse(job.model_dump(mode="json"))


@router.post("/r/{secret}/api/publish/{ride_id}")
async def publish_report(
    ride_id: str,
    secret: str = Depends(verify_secret),
    clients: AppClients = Depends(get_clients),
    settings: Settings = Depends(get_settings),
) -> JSONResponse:
    """Issue (or refresh) the public, start-masked copy of a completed ride."""
    db = _require_firestore(clients)
    _require_bucket(clients)
    ride = await asyncio.to_thread(firestore_store.get_ride, db, ride_id)
    if ride is None:
        raise HTTPException(status_code=404, detail="Not Found")
    if ride.status != "completed":
        raise HTTPException(status_code=400, detail="Report is not completed yet")
    try:
        result = await asyncio.to_thread(publish.publish_ride, clients, settings, ride, secret)
    except NotImplementedError as e:
        raise HTTPException(status_code=501, detail=str(e)) from e
    except RuntimeError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return JSONResponse(result.model_dump(mode="json"))


# --- public: unauthenticated delivery --------------------------------------

@router.get("/public/ride/{public_id}", response_class=HTMLResponse)
async def public_dashboard(
    public_id: str,
    clients: AppClients = Depends(get_clients),
) -> HTMLResponse:
    """Serve the start-masked public dashboard from GCS (no auth)."""
    bucket = _require_bucket(clients)
    path = gcs_store.public_dashboard_path(public_id)
    try:
        html = await asyncio.to_thread(gcs_store.download_text, bucket, path)
    except Exception as e:
        raise HTTPException(status_code=404, detail="Not Found") from e
    return HTMLResponse(html)


@router.get("/public/ride/{public_id}/og.png")
async def public_og_image(
    public_id: str,
    clients: AppClients = Depends(get_clients),
) -> Response:
    """Serve the public OGP card PNG from GCS (no auth)."""
    bucket = _require_bucket(clients)
    path = gcs_store.public_og_path(public_id)
    try:
        data = await asyncio.to_thread(gcs_store.download_bytes, bucket, path)
    except Exception as e:
        raise HTTPException(status_code=404, detail="Not Found") from e
    return Response(content=data, media_type="image/png")
