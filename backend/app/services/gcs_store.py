"""Google Cloud Storage helpers (synchronous).

All functions operate on a pre-initialized ``Bucket`` handle from
:mod:`app.clients`. They are blocking; async callers (route handlers) must wrap
them with ``asyncio.to_thread``. The ride pipeline calls them directly from its
worker thread.

Per the chosen design (Cloud Run proxied delivery, see stage-1 report), no ACLs
are set here: objects inherit bucket defaults and are served back through the
backend, never via direct public links.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from google.cloud.storage import Bucket

# GCS object name conventions (see stage-1 report, item 7).
def private_dashboard_path(ride_id: str) -> str:
    """GCS path for the private dashboard HTML."""
    return f"reports/{ride_id}/dashboard.html"


def source_gpx_path(ride_id: str) -> str:
    """GCS path for the archived source GPX (debug)."""
    return f"reports/{ride_id}/source.gpx"


def public_dashboard_path(public_id: str) -> str:
    """GCS path for the masked public dashboard HTML."""
    return f"public/{public_id}/dashboard.html"


def public_og_path(public_id: str) -> str:
    """GCS path for the public OGP card image."""
    return f"public/{public_id}/og.png"


def upload_bytes(
    bucket: Bucket,
    path: str,
    data: bytes,
    content_type: str,
) -> str:
    """Upload bytes to ``path`` in the bucket.

    Args:
        bucket: Target GCS bucket handle.
        path: Object name.
        data: Payload bytes.
        content_type: MIME type.

    Returns:
        The object path (echoed for convenience).
    """
    blob = bucket.blob(path)
    blob.upload_from_string(data, content_type=content_type)
    return path


def upload_text(bucket: Bucket, path: str, text: str, content_type: str) -> str:
    """Upload a text payload (UTF-8) to ``path``."""
    return upload_bytes(bucket, path, text.encode("utf-8"), content_type)


def download_bytes(bucket: Bucket, path: str) -> bytes:
    """Download an object's bytes.

    Args:
        bucket: Source GCS bucket handle.
        path: Object name.

    Returns:
        Object content bytes.

    Raises:
        google.cloud.exceptions.NotFound: If the object does not exist.
    """
    blob = bucket.blob(path)
    data: bytes = blob.download_as_bytes()
    return data


def download_text(bucket: Bucket, path: str) -> str:
    """Download an object as UTF-8 text."""
    return download_bytes(bucket, path).decode("utf-8")
