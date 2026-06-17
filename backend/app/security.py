"""Access control for the private ride-report routes.

The ``/r/{secret}/...`` URL space is gated by a single shared secret stored in
Secret Manager (``REPORT_URL_SECRET``). We compare in constant time and return
404 (not 403) on mismatch so the existence of the route space is not revealed.
"""

from __future__ import annotations

import secrets

from fastapi import HTTPException, Path

from .config import get_settings


async def verify_secret(secret: str = Path(..., description="Shared access secret")) -> str:
    """FastAPI dependency that validates the path secret for ``/r/{secret}/*``.

    Args:
        secret: The secret path segment supplied by the client.

    Returns:
        The validated secret (so downstream handlers can build URLs with it).

    Raises:
        HTTPException: 404 if the secret is unset or does not match.
    """
    expected = get_settings().report_url_secret
    # If the server has no secret configured, deny everything (fail closed).
    if not expected or not secrets.compare_digest(secret, expected):
        raise HTTPException(status_code=404, detail="Not Found")
    return secret
