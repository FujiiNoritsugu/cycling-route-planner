"""Firestore persistence for ride and job documents (synchronous).

Operates on a pre-initialized Firestore ``Client`` from :mod:`app.clients`.
Blocking; async callers must wrap with ``asyncio.to_thread``. The pipeline
calls these directly from its worker thread.

Collections (see stage-1 report, item 6):
    rides/{ride_id}  -> RideRecord
    jobs/{job_id}    -> JobRecord
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from ..schemas import JobRecord, RideRecord

if TYPE_CHECKING:
    from google.cloud.firestore import Client as FirestoreClient

RIDES = "rides"
JOBS = "jobs"


def now_utc() -> datetime:
    """Current timezone-aware UTC timestamp."""
    return datetime.now(tz=UTC)


# ---- rides -----------------------------------------------------------------

def create_ride(db: FirestoreClient, ride: RideRecord) -> None:
    """Persist a new ride document."""
    db.collection(RIDES).document(ride.ride_id).set(ride.model_dump(mode="python"))


def get_ride(db: FirestoreClient, ride_id: str) -> RideRecord | None:
    """Fetch a ride by id, or None if it does not exist."""
    snap = db.collection(RIDES).document(ride_id).get()
    if not snap.exists:
        return None
    return RideRecord(**snap.to_dict())


def update_ride(db: FirestoreClient, ride_id: str, fields: dict[str, Any]) -> None:
    """Patch selected fields on a ride document."""
    db.collection(RIDES).document(ride_id).update(fields)


def list_rides(db: FirestoreClient, limit: int = 100) -> list[RideRecord]:
    """List rides, most recent first."""
    from google.cloud.firestore import Query

    query = (
        db.collection(RIDES)
        .order_by("created_at", direction=Query.DESCENDING)
        .limit(limit)
    )
    out: list[RideRecord] = []
    for snap in query.stream():
        data = snap.to_dict()
        if data:
            out.append(RideRecord(**data))
    return out


# ---- jobs ------------------------------------------------------------------

def create_job(db: FirestoreClient, job: JobRecord) -> None:
    """Persist a new job document."""
    db.collection(JOBS).document(job.job_id).set(job.model_dump(mode="python"))


def get_job(db: FirestoreClient, job_id: str) -> JobRecord | None:
    """Fetch a job by id, or None if it does not exist."""
    snap = db.collection(JOBS).document(job_id).get()
    if not snap.exists:
        return None
    return JobRecord(**snap.to_dict())


def update_job(
    db: FirestoreClient,
    job_id: str,
    *,
    status: str | None = None,
    progress_message: str | None = None,
    error_message: str | None = None,
) -> None:
    """Patch a job document, always bumping ``updated_at``.

    Args:
        db: Firestore client.
        job_id: Job document id.
        status: New status, if changing.
        progress_message: New progress note, if changing.
        error_message: New error detail, if changing.
    """
    fields: dict[str, Any] = {"updated_at": now_utc()}
    if status is not None:
        fields["status"] = status
    if progress_message is not None:
        fields["progress_message"] = progress_message
    if error_message is not None:
        fields["error_message"] = error_message
    db.collection(JOBS).document(job_id).update(fields)
