"""Central runtime configuration for the Current RMS MCP server.

This is the ONLY place that decides, for the running process, which Current RMS
subdomain + API token are active.

This server is **READ-ONLY BY DESIGN**: there is no write code anywhere in the
codebase (no POST/PUT/DELETE), so the process can only ever *read* from
Current RMS — it cannot create, update, or delete anything.

Environment variables:

    CURRENT_RMS_SUBDOMAIN   which Current RMS subdomain to read (required)
    CURRENT_RMS_API_KEY     the X-AUTH-TOKEN for that subdomain
    CURRENT_RMS_INSTANCE    human label, e.g. "current-rms" (optional)
    CURRENT_RMS_BASE_URL    override the API base URL (optional)
    CURRENT_RMS_TIMEOUT     HTTP timeout in seconds (optional)

Config is read ONCE at import time into the immutable ``CONFIG`` object.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

# Load .env from the project root (../.. from this file), not the CWD, so the
# server picks up credentials no matter where it is launched from.
load_dotenv(Path(__file__).resolve().parents[2] / ".env")

DEFAULT_BASE_URL = "https://api.current-rms.com/api/v1"
DEFAULT_TIMEOUT = 30.0

_LOG_PREFIX = "[current-rms-mcp]"


@dataclass(frozen=True)
class CurrentRmsConfig:
    """Immutable, process-wide configuration. Always read-only."""

    subdomain: str
    api_key: str
    base_url: str
    timeout: float
    instance: str

    # This server ships no write operations at all, so it is read-only by
    # construction. These two fields are constants kept for the ``_environment``
    # block and logging, so the read-only nature is always visible in output.
    read_only: bool = True
    read_only_reason: str = (
        "read-only by design: this MCP exposes no write operations"
    )

    @property
    def mode(self) -> str:
        return "read-only"

    @property
    def web_base(self) -> str:
        """Base URL of the Current RMS web UI for the active subdomain."""
        return f"https://{self.subdomain}.current-rms.com"

    @property
    def has_credentials(self) -> bool:
        return bool(self.subdomain and self.api_key)


def _build_config() -> CurrentRmsConfig:
    subdomain = os.getenv("CURRENT_RMS_SUBDOMAIN", "").strip()
    api_key = os.getenv("CURRENT_RMS_API_KEY", "").strip()
    base_url = (os.getenv("CURRENT_RMS_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")

    try:
        timeout = float(os.getenv("CURRENT_RMS_TIMEOUT", DEFAULT_TIMEOUT))
    except (TypeError, ValueError):
        timeout = DEFAULT_TIMEOUT

    instance = (
        os.getenv("CURRENT_RMS_INSTANCE", "").strip()
        or f"current-rms-{subdomain}"
    )

    return CurrentRmsConfig(
        subdomain=subdomain,
        api_key=api_key,
        base_url=base_url,
        timeout=timeout,
        instance=instance,
    )


# Read once at import.
CONFIG: CurrentRmsConfig = _build_config()


def require_credentials() -> None:
    """Raise a clear error if subdomain/token are missing.

    Called by the client (lazy) and at server startup so the process fails fast
    with an actionable message instead of an opaque 401 later on.
    """
    if not CONFIG.has_credentials:
        raise RuntimeError(
            "Missing Current RMS credentials. Set CURRENT_RMS_SUBDOMAIN and "
            "CURRENT_RMS_API_KEY environment variables (see .env.example), or "
            "pass them via the MCP client's env block."
        )


def environment_block() -> dict[str, Any]:
    """The block injected into every tool response so the active domain is
    always explicit in the tool output."""
    return {
        "instance": CONFIG.instance,
        "subdomain": CONFIG.subdomain,
        "base_url": CONFIG.base_url,
        "mode": CONFIG.mode,
        "read_only": CONFIG.read_only,
    }


def log_api_call(method: str, path: str, *, blocked: bool = False) -> None:
    """Log a single API call to STDERR (never stdout: that's the MCP transport).

    Makes it visible, on every call, which domain was targeted.
    """
    state = "BLOCKED" if blocked else CONFIG.mode
    print(
        f"{_LOG_PREFIX} {CONFIG.subdomain}/{CONFIG.instance} "
        f"{method.upper()} {path} ({state})",
        file=sys.stderr,
        flush=True,
    )


def log_environment_banner() -> None:
    """Print a one-line startup banner to STDERR identifying the active env."""
    creds = "credentials set" if CONFIG.has_credentials else "NO CREDENTIALS"
    print(
        f"{_LOG_PREFIX} starting instance={CONFIG.instance} "
        f"subdomain={CONFIG.subdomain} mode={CONFIG.mode} "
        f"({CONFIG.read_only_reason}) [{creds}]",
        file=sys.stderr,
        flush=True,
    )
