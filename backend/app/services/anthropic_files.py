"""Anthropic Files API helpers for Managed Agents sessions (synchronous).

Wraps the beta Files API used by the ride pipeline: uploading the source GPX,
listing session output files, and downloading artifacts. Includes the
exponential-backoff retry for transient 5xx/429 errors that the original
``ride_report.py`` relied on.

These call the synchronous ``anthropic.Anthropic`` client and run inside the
pipeline's worker thread.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

import anthropic

logger = logging.getLogger(__name__)

FILES_BETA = "managed-agents-2026-04-01"


def upload_gpx(client: anthropic.Anthropic, gpx_path: Path, *, max_attempts: int = 5) -> Any:
    """Upload a GPX file to the Files API with backoff on transient errors.

    Args:
        client: Synchronous Anthropic client.
        gpx_path: Path to the GPX file.
        max_attempts: Maximum upload attempts.

    Returns:
        The uploaded file object (has ``.id``).

    Raises:
        anthropic.APIError: If all attempts fail or the error is non-retryable.
    """
    last_exc: Exception | None = None
    for attempt in range(max_attempts):
        try:
            return client.beta.files.upload(file=gpx_path)
        except (anthropic.APIStatusError, anthropic.APIConnectionError) as e:
            last_exc = e
            status = getattr(e, "status_code", None)
            non_retryable = status is not None and status < 500 and status != 429
            if attempt == max_attempts - 1 or non_retryable:
                raise
            wait = 2**attempt
            logger.warning("Files upload attempt %d failed (%s); retry in %ds", attempt + 1, e, wait)
            time.sleep(wait)
    # Unreachable, but keeps type-checkers happy.
    raise last_exc if last_exc else RuntimeError("upload failed")


def list_session_files(client: anthropic.Anthropic, session_id: str, *, retries: int = 5) -> list[Any]:
    """List files in a session scope, retrying through brief indexing lag.

    Args:
        client: Synchronous Anthropic client.
        session_id: Session scope id.
        retries: Number of list attempts (2s apart) before giving up.

    Returns:
        List of file objects (possibly empty).
    """
    for _ in range(retries):
        files = client.beta.files.list(scope_id=session_id, betas=[FILES_BETA])
        if files.data:
            return list(files.data)
        time.sleep(2)
    return []


def find_session_file(
    client: anthropic.Anthropic, session_id: str, filename: str, *, retries: int = 5
) -> Any | None:
    """Find a specific output file by name within a session, with retries.

    Args:
        client: Synchronous Anthropic client.
        session_id: Session scope id.
        filename: Output filename to locate.
        retries: Number of list attempts (2s apart).

    Returns:
        The matching file object, or None if not found after all retries.
    """
    for _ in range(retries):
        files = client.beta.files.list(scope_id=session_id, betas=[FILES_BETA])
        match = next((f for f in files.data if f.filename == filename), None)
        if match:
            return match
        time.sleep(2)
    return None


def download_bytes(client: anthropic.Anthropic, file_id: str) -> bytes:
    """Download a file's content as bytes.

    Args:
        client: Synchronous Anthropic client.
        file_id: File id to download.

    Returns:
        File content bytes.
    """
    return client.beta.files.download(file_id).read()
