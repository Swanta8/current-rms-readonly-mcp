"""Thin async HTTP wrapper around the Current RMS REST API.

Current RMS uses two auth headers:
    X-SUBDOMAIN: <your-subdomain>
    X-AUTH-TOKEN: <api-key>

Filtering and sorting use the Ransack syntax (q[<attr>_<predicate>]=<value>).
Pagination is page + per_page (max 100).

This client is **READ-ONLY BY DESIGN**: it exposes ``get`` / ``get_binary`` /
``paginate`` and nothing else. There is no ``post`` / ``put`` / ``delete`` — the
class is physically incapable of mutating Current RMS. Every call logs its
target subdomain to STDERR.
"""

from __future__ import annotations

import asyncio
import sys
from typing import Any, AsyncIterator

import httpx

from .config import CONFIG

DEFAULT_BASE_URL = CONFIG.base_url
DEFAULT_TIMEOUT = CONFIG.timeout
MAX_PER_PAGE = 100


class CurrentRmsError(RuntimeError):
    """Raised when the Current RMS API returns an error response."""

    def __init__(self, status_code: int, message: str, body: Any = None) -> None:
        super().__init__(f"Current RMS API error {status_code}: {message}")
        self.status_code = status_code
        self.body = body


class CurrentRmsClient:
    """Async, read-only client for the Current RMS REST API."""

    def __init__(
        self,
        subdomain: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout: float | None = None,
        *,
        instance: str | None = None,
    ) -> None:
        # Defaults come from the central CONFIG (the single source of truth for
        # which subdomain/token is active). Explicit args override, mainly for
        # tests.
        self.subdomain = subdomain or CONFIG.subdomain
        self.api_key = api_key or CONFIG.api_key
        self.base_url = (base_url or CONFIG.base_url).rstrip("/")
        self.timeout = timeout or CONFIG.timeout
        self.instance = instance or CONFIG.instance

        if not self.subdomain or not self.api_key:
            raise RuntimeError(
                "Missing Current RMS credentials. Set CURRENT_RMS_SUBDOMAIN and "
                "CURRENT_RMS_API_KEY environment variables (see .env.example)."
            )

        self._client: httpx.AsyncClient | None = None

    def _log(self, method: str, path: str) -> None:
        """Log a single call to STDERR (never stdout: that's the MCP transport).

        Makes the active domain explicit on every call so you can never silently
        work against the wrong environment.
        """
        print(
            f"[current-rms-mcp] {self.subdomain}/{self.instance} "
            f"{method.upper()} {path} (read-only)",
            file=sys.stderr,
            flush=True,
        )

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self.base_url,
                headers={
                    "X-SUBDOMAIN": self.subdomain,
                    "X-AUTH-TOKEN": self.api_key,
                    "Accept": "application/json",
                    "User-Agent": "current-rms-mcp/1.0",
                },
                timeout=self.timeout,
            )
        return self._client

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def get(
        self,
        path: str,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """GET a Current RMS endpoint and return decoded JSON.

        ``params`` may contain nested lists/dicts; httpx serialises them as
        ``key[]=value`` repeat-style which is what Ransack expects.
        """
        self._log("GET", path)
        client = await self._get_client()
        try:
            response = await client.get(path, params=_flatten_params(params or {}))
        except httpx.HTTPError as exc:
            raise CurrentRmsError(0, f"HTTP transport error: {exc}") from exc

        if response.status_code >= 400:
            try:
                body = response.json()
                message = body.get("error") or body.get("errors") or response.text
            except Exception:
                body = response.text
                message = response.text
            raise CurrentRmsError(response.status_code, str(message)[:500], body)

        return response.json()

    async def get_binary(
        self,
        path: str,
        params: dict[str, Any] | None = None,
    ) -> tuple[bytes, str]:
        """GET a binary endpoint (PDF) — returns (bytes, content_type)."""
        self._log("GET", path)
        client = await self._get_client()
        try:
            response = await client.get(path, params=_flatten_params(params or {}))
        except httpx.HTTPError as exc:
            raise CurrentRmsError(0, f"HTTP transport error: {exc}") from exc

        if response.status_code >= 400:
            try:
                message = response.json()
            except Exception:
                message = response.text
            raise CurrentRmsError(response.status_code, str(message)[:500], message)

        return response.content, response.headers.get("content-type", "application/octet-stream")

    async def paginate(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        max_pages: int = 10,
        per_page: int = 100,
        resource_key: str | None = None,
        concurrency: int = 4,
    ) -> AsyncIterator[dict[str, Any]]:
        """Yield records across multiple pages.

        Fetches page 1 sequentially to learn total_row_count, then fans the
        remaining pages out concurrently (bounded by ``concurrency``).

        ``resource_key`` is the JSON key holding the list. If None, we pick the
        first list-valued key in the response (Current RMS uses pluralized
        resource names like "opportunities", "members", "products").
        """
        base_params: dict[str, Any] = dict(params or {})
        base_params["per_page"] = clamp_per_page(per_page, default=per_page)

        async def fetch(page: int) -> dict[str, Any]:
            p = dict(base_params)
            p["page"] = page
            return await self.get(path, params=p)

        def extract(payload: dict[str, Any]) -> list[dict[str, Any]]:
            if resource_key and resource_key in payload:
                return payload[resource_key] or []
            for value in payload.values():
                if isinstance(value, list):
                    return value
            return []

        pp = base_params["per_page"]
        first = await fetch(1)
        first_records = extract(first)
        for record in first_records:
            yield record

        meta = first.get("meta") or {}
        total = meta.get("total_row_count") or meta.get("row_count")

        if total:
            total_pages = min((int(total) + pp - 1) // pp, max_pages)
            if total_pages <= 1:
                return
            remaining = list(range(2, total_pages + 1))
            sem = asyncio.Semaphore(concurrency)

            async def fetch_guarded(page: int) -> list[dict[str, Any]]:
                async with sem:
                    payload = await fetch(page)
                    return extract(payload)

            pending = [asyncio.create_task(fetch_guarded(p)) for p in remaining]
            for task in asyncio.as_completed(pending):
                for record in await task:
                    yield record
        else:
            # No total in meta — walk sequentially until short page or max_pages.
            if len(first_records) < pp:
                return
            for page in range(2, max_pages + 1):
                payload = await fetch(page)
                records = extract(payload)
                for record in records:
                    yield record
                if len(records) < pp:
                    return


def _flatten_params(params: dict[str, Any]) -> list[tuple[str, str]]:
    """Convert nested dict/list params to a flat list of (key, value) pairs.

    Current RMS uses Ransack query strings like:
        q[name_cont]=Acme
        q[id_in][]=1&q[id_in][]=2
        q[s][]=created_at+desc

    The user passes them as e.g. ``{"q": {"name_cont": "Acme"}}`` and we flatten.
    Lists become repeated ``key[]=value`` pairs.
    """
    flat: list[tuple[str, str]] = []
    for key, value in params.items():
        if value is None:
            continue
        flat.extend(_encode(key, value))
    return flat


def _encode(key: str, value: Any) -> list[tuple[str, str]]:
    if isinstance(value, dict):
        out: list[tuple[str, str]] = []
        for k, v in value.items():
            out.extend(_encode(f"{key}[{k}]", v))
        return out
    if isinstance(value, (list, tuple)):
        out = []
        for item in value:
            out.extend(_encode(f"{key}[]", item))
        return out
    if isinstance(value, bool):
        return [(key, "true" if value else "false")]
    return [(key, str(value))]


def clamp_per_page(per_page: int | None, default: int = 25) -> int:
    if per_page is None:
        return default
    return max(1, min(int(per_page), MAX_PER_PAGE))
