"""Centralized configuration for the ride-report feature.

All values are read from environment variables. On Cloud Run these are injected
from Secret Manager via ``--set-secrets`` and from ``--set-env-vars``; locally
they come from the project ``.env`` loaded in :mod:`app.main`.

This module intentionally does NOT call ``load_dotenv`` itself — that is done
once at application startup. Importing this module only reads ``os.environ``.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache

# Infrastructure identifiers are environment-specific and MUST be provided via
# environment variables (no real values are hard-coded — this repo is public).

# Upload guard: GPX files are normally 1-3MB; allow generous headroom but stay
# well under Cloud Run's 32MiB request limit.
MAX_UPLOAD_BYTES = 20 * 1024 * 1024  # 20 MB

# Home masking radius (M1): exclude trackpoints within this distance of home.
HOME_MASK_RADIUS_M = 500.0

# --- Cost accounting (claude-sonnet-4-6, standard speed) --------------------
# Anthropic pricing in USD per million tokens. Used only for the cost estimate
# shown in the admin UI; not billing-authoritative.
PRICE_FRESH_INPUT_PER_MTOK = 3.0
PRICE_OUTPUT_PER_MTOK = 15.0
PRICE_CACHE_WRITE_5M_PER_MTOK = 3.75
PRICE_CACHE_WRITE_1H_PER_MTOK = 6.0
PRICE_CACHE_READ_PER_MTOK = 0.30

# JPY conversion for display (rough, fixed). Update if the rate drifts.
USD_JPY_RATE = 150.0


def estimate_cost_usd(
    fresh_input_tokens: int,
    cache_read_tokens: int,
    cache_creation_5m_tokens: int,
    cache_creation_1h_tokens: int,
    output_tokens: int,
) -> float:
    """Estimate the USD cost of a session from its token usage.

    Args:
        fresh_input_tokens: Uncached input tokens.
        cache_read_tokens: Tokens read from prompt cache.
        cache_creation_5m_tokens: Tokens written to the 5-minute cache.
        cache_creation_1h_tokens: Tokens written to the 1-hour cache.
        output_tokens: Generated output tokens.

    Returns:
        Estimated cost in USD.
    """
    return (
        fresh_input_tokens * PRICE_FRESH_INPUT_PER_MTOK
        + cache_read_tokens * PRICE_CACHE_READ_PER_MTOK
        + cache_creation_5m_tokens * PRICE_CACHE_WRITE_5M_PER_MTOK
        + cache_creation_1h_tokens * PRICE_CACHE_WRITE_1H_PER_MTOK
        + output_tokens * PRICE_OUTPUT_PER_MTOK
    ) / 1_000_000


def _get_float(key: str) -> float | None:
    """Read an optional float environment variable.

    Args:
        key: Environment variable name.

    Returns:
        Parsed float, or None if unset/blank/invalid.
    """
    raw = os.getenv(key, "").strip()
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


@dataclass(frozen=True)
class Settings:
    """Resolved configuration for the ride-report feature."""

    # Secret / access control
    report_url_secret: str
    discord_webhook_url: str | None

    # Anthropic Managed Agents resources (reused, never mutated)
    anthropic_api_key: str | None
    env_id: str | None
    agent_id: str | None
    rider_store_id: str | None

    # GCP
    gcp_project_id: str
    gcs_bucket: str

    # Public URL base used to build absolute OGP image / page URLs.
    # e.g. https://cycling-backend-xxxxx.asia-northeast1.run.app
    public_base_url: str | None

    # Home masking (M1)
    home_lat: float | None
    home_lng: float | None
    # Place-name masking: collapse home neighborhood names to the city level in
    # the public report text. Sourced from env/Secret (never hard-coded — repo
    # is public). e.g. HOME_CITY="YourCity", HOME_PLACE_NAMES="yourtown,yourarea".
    home_city: str | None
    home_place_names: tuple[str, ...]

    @property
    def has_anthropic_agent(self) -> bool:
        """Whether the Managed Agents resources are fully configured."""
        return bool(self.anthropic_api_key and self.env_id and self.agent_id)

    @property
    def has_home_coords(self) -> bool:
        """Whether home coordinates for start masking are available."""
        return self.home_lat is not None and self.home_lng is not None


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Build the Settings object from the current environment (cached).

    Returns:
        Resolved :class:`Settings`.
    """
    return Settings(
        report_url_secret=os.getenv("REPORT_URL_SECRET", "").strip(),
        discord_webhook_url=os.getenv("DISCORD_WEBHOOK_URL", "").strip() or None,
        anthropic_api_key=os.getenv("ANTHROPIC_API_KEY", "").strip() or None,
        env_id=os.getenv("ENV_ID", "").strip() or None,
        agent_id=os.getenv("AGENT_ID", "").strip() or None,
        rider_store_id=os.getenv("RIDER_STORE_ID", "").strip() or None,
        gcp_project_id=(
            os.getenv("GCP_PROJECT_ID", "").strip()
            or os.getenv("GOOGLE_CLOUD_PROJECT", "").strip()
        ),
        gcs_bucket=os.getenv("GCS_BUCKET", "").strip(),
        public_base_url=(os.getenv("PUBLIC_BASE_URL", "").strip().rstrip("/") or None),
        home_lat=_get_float("HOME_LAT"),
        home_lng=_get_float("HOME_LNG"),
        home_city=os.getenv("HOME_CITY", "").strip() or None,
        home_place_names=tuple(
            n.strip() for n in os.getenv("HOME_PLACE_NAMES", "").split(",") if n.strip()
        ),
    )
