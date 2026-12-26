"""Application configuration and protocol constants for ContextForge."""

from __future__ import annotations

import os
from dataclasses import dataclass

CONTRACT_VERSION = "agent-search/1"

MAX_FIND_RESULTS = 10
MAX_OUTLINE_ENTRIES = 200

MAX_FIND_RESPONSE_BYTES = 65_536
MAX_INSPECT_RESPONSE_BYTES = 65_536
MAX_OPEN_RESPONSE_BYTES = 262_144

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8787
DEFAULT_DEADLINE_SECONDS = 15.0
DEFAULT_CACHE_TTL_SECONDS = 300.0
DEFAULT_CACHE_MAX_ITEMS = 256
MAX_REDIRECTS = 5
MAX_PAGE_BYTES = 2_000_000  # 2 MB raw HTML cap


@dataclass(frozen=True)
class Settings:
    """Runtime settings loaded from environment variables."""

    host: str = os.getenv("CONTEXTFORGE_HOST", DEFAULT_HOST)
    port: int = int(os.getenv("CONTEXTFORGE_PORT", str(DEFAULT_PORT)))
    log_level: str = os.getenv("CONTEXTFORGE_LOG_LEVEL", "INFO")
    default_deadline_seconds: float = float(
        os.getenv("CONTEXTFORGE_DEFAULT_DEADLINE_SECONDS", str(DEFAULT_DEADLINE_SECONDS))
    )
    cache_ttl_seconds: float = float(
        os.getenv("CONTEXTFORGE_CACHE_TTL_SECONDS", str(DEFAULT_CACHE_TTL_SECONDS))
    )
    cache_max_items: int = int(
        os.getenv("CONTEXTFORGE_CACHE_MAX_ITEMS", str(DEFAULT_CACHE_MAX_ITEMS))
    )
    allow_private_networks: bool = (
        os.getenv("CONTEXTFORGE_ALLOW_PRIVATE_NETWORKS", "false").lower() == "true"
    )


settings = Settings()
