#!/usr/bin/env python3
"""Validate that this server is READ-ONLY BY CONSTRUCTION — no network needed.

This MCP exposes no write operations at all. Rather than testing a runtime
"write blocked" guard (there is none anymore), this check proves the codebase is
physically incapable of writing:

  1. The HTTP client (CurrentRmsClient) has no post / put / delete methods.
  2. The server module registers no create_/update_/delete_ tools.
  3. CONFIG is always read-only (mode == "read-only").
  4. A read still works (HTTP layer mocked, so no real network call).

Run it:  python tests/validate_guard.py
Exit code is non-zero if any check fails.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

SRC = str(Path(__file__).resolve().parents[1] / "src")


# ---------------------------------------------------------------------------
# Mock HTTP layer (installed before importing the package)
# ---------------------------------------------------------------------------
def _install_fake_httpx() -> None:
    import httpx

    class FakeResponse:
        def __init__(self, status_code: int, json_data: dict) -> None:
            self.status_code = status_code
            self._json = json_data
            self.text = json.dumps(json_data)
            self.content = self.text.encode()
            self.headers = {"content-type": "application/json"}

        def json(self) -> dict:
            return self._json

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        async def get(self, path, params=None):
            return FakeResponse(
                200,
                {"members": [{"id": 1, "name": "Test"}],
                 "meta": {"total_row_count": 1}},
            )

        async def aclose(self):
            pass

    httpx.AsyncClient = FakeAsyncClient  # type: ignore[assignment]


def _check(cond: bool, label: str, results: list[tuple[bool, str]]) -> None:
    results.append((bool(cond), label))


async def _run() -> int:
    _install_fake_httpx()
    sys.path.insert(0, SRC)

    # Self-contained: provide dummy credentials so the test runs without a .env.
    # The HTTP layer is mocked, so no real subdomain/token is ever used.
    os.environ.setdefault("CURRENT_RMS_SUBDOMAIN", "demo")
    os.environ.setdefault("CURRENT_RMS_API_KEY", "dummy-token-network-is-mocked")

    from current_rms_mcp.config import CONFIG
    from current_rms_mcp.client import CurrentRmsClient
    from current_rms_mcp import server, client as client_mod

    results: list[tuple[bool, str]] = []

    print(
        f"\n=== read-only validation | instance={CONFIG.instance} "
        f"subdomain={CONFIG.subdomain} mode={CONFIG.mode} ==="
    )

    # 1. The client exposes no write methods, at all.
    for verb in ("post", "put", "delete", "_write"):
        _check(
            not hasattr(CurrentRmsClient, verb),
            f"CurrentRmsClient has no '{verb}' method",
            results,
        )

    # And no read-only error type lingers (there is nothing to raise it).
    _check(
        not hasattr(client_mod, "CurrentRmsReadOnlyError"),
        "no CurrentRmsReadOnlyError type remains",
        results,
    )

    # 2. The server registers no write tools.
    for tool_name in ("create_member", "update_member", "delete_member"):
        _check(
            not hasattr(server, tool_name),
            f"server has no '{tool_name}' tool",
            results,
        )

    # 3. CONFIG is always read-only.
    _check(CONFIG.read_only is True, "CONFIG.read_only is True", results)
    _check(CONFIG.mode == "read-only", "CONFIG.mode == 'read-only'", results)

    # 4. A read still works and is tagged with the active environment.
    read = await server.list_members()
    _check("_environment" in read, "list_members carries _environment", results)
    _check("error" not in read, "list_members returns no error", results)
    _check(
        read["_environment"]["read_only"] is True,
        "_environment shows read_only=True",
        results,
    )

    ok = all(c for c, _ in results)
    for passed, label in results:
        print(f"  [{'PASS' if passed else 'FAIL'}] {label}")
    print("\n========================================")
    print("VALIDATION:", "READ-ONLY CONFIRMED" if ok else "SOME CHECKS FAILED")
    print("========================================")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(_run()))
