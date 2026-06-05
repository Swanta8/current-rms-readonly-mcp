"""FastMCP server exposing READ-ONLY Current RMS tools.

This server is read-only by design: it exposes no write operations anywhere, so
it can only ever *read* from Current RMS. The active subdomain + token come from
environment variables (see ``config.py``): set ``CURRENT_RMS_SUBDOMAIN`` to your
Current RMS account's subdomain.

Tools are grouped per resource:
    - Environment:   get_environment_info
    - Members:       list_members, get_member, search_members
                     (members = contacts AND organisations; filter with
                     ``membership_type_eq``)
    - Opportunities: list_opportunities, get_opportunity, list_opportunity_items,
                     list_deliveries, list_collections,
                     audit_opportunity_custom_fields
    - Products:      list_products, get_product, list_stock_levels,
                     check_product_availability
    - Projects:      list_projects, get_project
    - Schema:        list_custom_fields, list_custom_field_groups
    - Documents:     get_opportunity_pdf, get_project_pdf

Every tool response carries an ``_environment`` block (instance, subdomain,
mode) so the active domain is always explicit, and every call is logged to
STDERR.

All tools return the raw JSON from the API (a dict). For list endpoints the
response usually has shape ``{ "<resource>": [...], "meta": { ... } }``.
"""

from __future__ import annotations

import base64
import functools
import os
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from fastmcp import FastMCP

from .client import (
    CurrentRmsClient,
    CurrentRmsError,
    clamp_per_page,
)
from .config import (
    CONFIG,
    environment_block,
    log_environment_banner,
    require_credentials,
)

# .env is loaded centrally in config.py (imported above), so the server picks
# up credentials no matter where it is launched from.

mcp = FastMCP(CONFIG.instance or "current-rms")


def _instrument(fn):
    """Wrap a tool so every call (a) logs the active domain to STDERR and
    (b) injects an ``_environment`` block into the response — making it always
    explicit which Current RMS environment the call ran against.

    Applied UNDER ``@mcp.tool()``; uses ``functools.wraps`` so FastMCP still
    parses the real signature/docstring for the input schema.
    """

    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        print(
            f"[current-rms-mcp] tool {fn.__name__} -> "
            f"{CONFIG.subdomain}/{CONFIG.instance} ({CONFIG.mode})",
            file=sys.stderr,
            flush=True,
        )
        result = await fn(*args, **kwargs)
        if isinstance(result, dict):
            result.setdefault("_environment", environment_block())
        return result

    return wrapper


# Single shared client. FastMCP runs in a single asyncio loop so this is safe.
_client: CurrentRmsClient | None = None


def _get_client() -> CurrentRmsClient:
    global _client
    if _client is None:
        _client = CurrentRmsClient()
    return _client


def _build_q(
    *,
    filters: dict[str, Any] | None,
    sort: str | None,
) -> dict[str, Any]:
    """Translate a flat ``filters`` dict and optional ``sort`` into Ransack ``q`` block."""
    q: dict[str, Any] = {}
    if filters:
        for k, v in filters.items():
            if v is None:
                continue
            q[k] = v
    if sort:
        # Ransack expects an array under q[s][]
        q["s"] = [sort]
    return q


async def _safe_call(coro):
    """Run an API call and convert CurrentRmsError into a friendly dict.

    FastMCP forwards exceptions as tool errors; for a read-only MCP it's nicer
    to return a structured ``{"error": ...}`` so the model can recover.
    """
    try:
        return await coro
    except CurrentRmsError as exc:
        return {
            "error": str(exc),
            "status_code": exc.status_code,
            "body": exc.body,
        }


def _opportunity_web_url(opp_id: Any) -> str | None:
    """Build the Current RMS web-UI URL for an opportunity (active subdomain)."""
    if opp_id is None or not CONFIG.subdomain:
        return None
    return f"{CONFIG.web_base}/opportunities/{opp_id}"


def _add_opportunity_web_url(opp: Any) -> Any:
    """Inject ``web_url`` into a single opportunity dict (in place)."""
    if isinstance(opp, dict) and "id" in opp:
        url = _opportunity_web_url(opp.get("id"))
        if url:
            opp["web_url"] = url
    return opp


def _enrich_opportunities_response(result: Any) -> Any:
    """Add ``web_url`` to each opportunity in a list-endpoint response."""
    if isinstance(result, dict) and isinstance(result.get("opportunities"), list):
        for opp in result["opportunities"]:
            _add_opportunity_web_url(opp)
    return result


# ---------------------------------------------------------------------------
# Environment
# ---------------------------------------------------------------------------


@mcp.tool(
    annotations={
        "title": "Show active Current RMS environment",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    }
)
@_instrument
async def get_environment_info() -> dict[str, Any]:
    """Report which Current RMS environment this MCP instance is bound to.

    Use this to confirm, at any time, which subdomain you are reading from.
    This server is read-only by design. Makes no API call.

    Returns:
        dict with:
            - instance (str): label, e.g. "current-rms-<subdomain>"
            - subdomain (str): active subdomain, e.g. "acme"
            - base_url (str): API base URL
            - web_base (str): Current RMS web-UI base for this subdomain
            - mode (str): always "read-only"
            - read_only (bool): always True
            - read_only_reason (str): why this server is read-only
    """
    return {
        "instance": CONFIG.instance,
        "subdomain": CONFIG.subdomain,
        "base_url": CONFIG.base_url,
        "web_base": CONFIG.web_base,
        "mode": CONFIG.mode,
        "read_only": CONFIG.read_only,
        "read_only_reason": CONFIG.read_only_reason,
    }


# ---------------------------------------------------------------------------
# Members
# ---------------------------------------------------------------------------


@mcp.tool()
@_instrument
async def list_members(
    page: int = 1,
    per_page: int = 25,
    filters: dict[str, Any] | None = None,
    sort: str | None = None,
) -> dict[str, Any]:
    """List Current RMS members (customers, suppliers, venues, staff).

    Args:
        page: 1-indexed page number.
        per_page: page size (max 100).
        filters: Ransack-style filters without the ``q[...]`` wrapping, e.g.
            ``{"name_cont": "Acme", "membership_type_eq": "Organisation"}``.
            Common predicates: ``_eq``, ``_not_eq``, ``_cont`` (substring),
            ``_in[]``, ``_gteq``, ``_lteq``. Filter on record type with
            ``membership_type_eq`` (string): "Organisation", "Contact", "Venue"
            or "User".
        sort: optional sort expression, e.g. ``"created_at desc"`` or ``"name asc"``.
    """
    params: dict[str, Any] = {
        "page": page,
        "per_page": clamp_per_page(per_page),
    }
    q = _build_q(filters=filters, sort=sort)
    if q:
        params["q"] = q
    return await _safe_call(_get_client().get("/members", params=params))


@mcp.tool()
@_instrument
async def get_member(member_id: int) -> dict[str, Any]:
    """Retrieve a single member by id."""
    return await _safe_call(_get_client().get(f"/members/{member_id}"))


@mcp.tool()
@_instrument
async def search_members(
    query: str,
    fields: list[str] | None = None,
    page: int = 1,
    per_page: int = 25,
) -> dict[str, Any]:
    """Search members by free text against one or more fields.

    Args:
        query: text to match (substring).
        fields: which fields to search; defaults to name + email. Other useful
            fields: ``phone``, ``city``, ``tag_list``.
        page: page number.
        per_page: page size (max 100).
    """
    fields = fields or ["name", "email"]
    filters: dict[str, Any] = {}
    if len(fields) == 1:
        filters[f"{fields[0]}_cont"] = query
    else:
        # Use Ransack `_or` grouping for multi-field search
        filters["g"] = {
            "0": {
                "m": "or",
                **{
                    str(i): {f"{field}_cont": query} for i, field in enumerate(fields)
                },
            }
        }
        # Fallback: simpler ``<field1>_or_<field2>_cont`` works for two fields
        if len(fields) == 2:
            filters = {f"{fields[0]}_or_{fields[1]}_cont": query}
    return await list_members(
        page=page,
        per_page=per_page,
        filters=filters,
    )


# ---------------------------------------------------------------------------
# Opportunities
# ---------------------------------------------------------------------------


@mcp.tool()
@_instrument
async def list_opportunities(
    page: int = 1,
    per_page: int = 25,
    member_id: int | None = None,
    status: int | None = None,
    starts_after: str | None = None,
    ends_before: str | None = None,
    filters: dict[str, Any] | None = None,
    sort: str | None = "created_at desc",
) -> dict[str, Any]:
    """List opportunities (quotes / rental orders).

    Args:
        page: 1-indexed page number.
        per_page: page size (max 100).
        member_id: optional - restrict to a specific member (customer).
        status: optional Current RMS status code (0=Draft, 1=Provisional,
            5=Reserved, 10=Booked, 20=Open, 25=Active, 30=Returned, 35=Completed,
            40=Cancelled - verify in your account; codes can be customised).
        starts_after: ISO date (YYYY-MM-DD) - filter opportunities starting on or
            after this date.
        ends_before: ISO date (YYYY-MM-DD) - filter opportunities ending on or
            before this date.
        filters: additional Ransack filters (raw, no ``q[...]`` wrapping).
        sort: sort expression. Default: most recently created first.
    """
    f: dict[str, Any] = dict(filters or {})
    if member_id is not None:
        f["member_id_eq"] = member_id
    if status is not None:
        f["status_eq"] = status
    if starts_after:
        f["starts_at_gteq"] = starts_after
    if ends_before:
        f["ends_at_lteq"] = ends_before

    params: dict[str, Any] = {
        "page": page,
        "per_page": clamp_per_page(per_page),
    }
    q = _build_q(filters=f, sort=sort)
    if q:
        params["q"] = q
    return _enrich_opportunities_response(
        await _safe_call(_get_client().get("/opportunities", params=params))
    )


@mcp.tool()
@_instrument
async def get_opportunity(
    opportunity_id: int,
    include_items: bool = False,
) -> dict[str, Any]:
    """Retrieve a single opportunity by id.

    Args:
        opportunity_id: the opportunity id.
        include_items: if True, also fetch the line items in a second call and
            attach them under ``opportunity_items``.
    """
    client = _get_client()
    opp = await _safe_call(client.get(f"/opportunities/{opportunity_id}"))
    if include_items and "error" not in opp:
        items = await _safe_call(
            client.get(f"/opportunities/{opportunity_id}/opportunity_items")
        )
        if isinstance(opp, dict) and "opportunity" in opp:
            opp["opportunity"]["opportunity_items"] = items
        else:
            opp["opportunity_items"] = items
    if isinstance(opp, dict):
        if isinstance(opp.get("opportunity"), dict):
            _add_opportunity_web_url(opp["opportunity"])
        else:
            _add_opportunity_web_url(opp)
    return opp


@mcp.tool()
@_instrument
async def list_opportunity_items(
    opportunity_id: int,
    page: int = 1,
    per_page: int = 100,
) -> dict[str, Any]:
    """List the line items belonging to a single opportunity."""
    params = {
        "page": page,
        "per_page": clamp_per_page(per_page, default=100),
    }
    return await _safe_call(
        _get_client().get(
            f"/opportunities/{opportunity_id}/opportunity_items",
            params=params,
        )
    )


# ---------------------------------------------------------------------------
# Products & Inventory
# ---------------------------------------------------------------------------


@mcp.tool()
@_instrument
async def list_products(
    page: int = 1,
    per_page: int = 25,
    query: str | None = None,
    product_group_id: int | None = None,
    filters: dict[str, Any] | None = None,
    sort: str | None = None,
) -> dict[str, Any]:
    """List products in the catalogue.

    Args:
        page: 1-indexed page number.
        per_page: page size (max 100).
        query: optional substring to match against product name.
        product_group_id: filter by product group.
        filters: additional Ransack filters.
        sort: sort expression, e.g. ``"name asc"``.
    """
    f: dict[str, Any] = dict(filters or {})
    if query:
        f["name_cont"] = query
    if product_group_id is not None:
        f["product_group_id_eq"] = product_group_id
    params: dict[str, Any] = {
        "page": page,
        "per_page": clamp_per_page(per_page),
    }
    q = _build_q(filters=f, sort=sort)
    if q:
        params["q"] = q
    return await _safe_call(_get_client().get("/products", params=params))


@mcp.tool()
@_instrument
async def get_product(product_id: int) -> dict[str, Any]:
    """Retrieve a single product by id."""
    return await _safe_call(_get_client().get(f"/products/{product_id}"))


@mcp.tool()
@_instrument
async def list_stock_levels(
    page: int = 1,
    per_page: int = 25,
    product_id: int | None = None,
    store_id: int | None = None,
    filters: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """List stock-level rows (one per product/store/serial combination).

    Args:
        page: 1-indexed page number.
        per_page: page size (max 100).
        product_id: optional - restrict to one product.
        store_id: optional - restrict to one store/warehouse.
        filters: extra Ransack filters.
    """
    f: dict[str, Any] = dict(filters or {})
    if product_id is not None:
        f["product_id_eq"] = product_id
    if store_id is not None:
        f["store_id_eq"] = store_id
    params: dict[str, Any] = {
        "page": page,
        "per_page": clamp_per_page(per_page),
    }
    q = _build_q(filters=f, sort=None)
    if q:
        params["q"] = q
    return await _safe_call(_get_client().get("/stock_levels", params=params))


@mcp.tool()
@_instrument
async def check_product_availability(
    product_id: int,
    starts_at: str,
    ends_at: str,
    store_id: int | None = None,
    quantity: float | None = None,
) -> dict[str, Any]:
    """Check whether a product is available for the requested rental window.

    Args:
        product_id: product id to check.
        starts_at: ISO datetime (e.g. ``"2026-06-01T09:00:00"``).
        ends_at: ISO datetime.
        store_id: optional store/warehouse to restrict to.
        quantity: optional quantity to check.

    Note: the availability endpoint is documented at
    ``/products/{id}/availability``. If your account uses a different path,
    fall back to ``list_stock_levels`` for the same product and inspect the
    ``available`` field.
    """
    params: dict[str, Any] = {
        "starts_at": starts_at,
        "ends_at": ends_at,
    }
    if store_id is not None:
        params["store_id"] = store_id
    if quantity is not None:
        params["quantity"] = quantity
    return await _safe_call(
        _get_client().get(f"/products/{product_id}/availability", params=params)
    )


# ---------------------------------------------------------------------------
# Deliveries / Collections (date-window convenience wrappers)
# ---------------------------------------------------------------------------


DEFAULT_TZ_NAME = os.getenv("CURRENT_RMS_TIMEZONE", "Europe/Amsterdam")


def _tz() -> ZoneInfo:
    try:
        return ZoneInfo(DEFAULT_TZ_NAME)
    except Exception:
        return ZoneInfo("UTC")


def _resolve_window(
    window: str | None,
    starts_after: str | None,
    ends_before: str | None,
) -> tuple[str, str, str]:
    """Resolve a window spec into ISO datetimes (from, to_exclusive, label).

    ``window`` shortcuts (in CURRENT_RMS_TIMEZONE):
        - "today"
        - "yesterday"
        - "tomorrow"
        - "this_week"     (Mon 00:00 .. next Mon 00:00)
        - "last_week"     (prev Mon 00:00 .. this Mon 00:00)
        - "next_week"
        - "last_7_days"   (now-7d .. now)
        - "next_7_days"

    Explicit ``starts_after`` / ``ends_before`` override the shortcut.
    """
    tz = _tz()
    now = datetime.now(tz)
    today = now.date()

    def midnight(d: date) -> str:
        return datetime.combine(d, time.min, tz).isoformat()

    label = window or "custom"
    if starts_after or ends_before:
        return (
            starts_after or midnight(today),
            ends_before or midnight(today + timedelta(days=1)),
            "custom",
        )

    if window in (None, "today"):
        return midnight(today), midnight(today + timedelta(days=1)), "today"
    if window == "yesterday":
        return midnight(today - timedelta(days=1)), midnight(today), "yesterday"
    if window == "tomorrow":
        return midnight(today + timedelta(days=1)), midnight(today + timedelta(days=2)), "tomorrow"
    if window in ("this_week", "next_week", "last_week"):
        monday = today - timedelta(days=today.weekday())
        if window == "this_week":
            return midnight(monday), midnight(monday + timedelta(days=7)), "this_week"
        if window == "last_week":
            return midnight(monday - timedelta(days=7)), midnight(monday), "last_week"
        return midnight(monday + timedelta(days=7)), midnight(monday + timedelta(days=14)), "next_week"
    if window == "last_7_days":
        return midnight(today - timedelta(days=7)), midnight(today + timedelta(days=1)), "last_7_days"
    if window == "next_7_days":
        return midnight(today), midnight(today + timedelta(days=8)), "next_7_days"

    # Unknown shortcut — fall back to today
    return midnight(today), midnight(today + timedelta(days=1)), "today"


def _slim_opportunity(opp: dict[str, Any]) -> dict[str, Any]:
    """Strip an opportunity down to the audit-relevant fields."""
    keys = (
        "id",
        "subject",
        "number",
        "status",
        "status_name",
        "state",
        "starts_at",
        "ends_at",
        "deliver_at",
        "collect_at",
        "delivery_date",
        "collection_date",
        "member_id",
        "member_name",
    )
    slim = {k: opp.get(k) for k in keys if k in opp}
    _add_opportunity_web_url(slim)
    return slim


@mcp.tool()
@_instrument
async def list_deliveries(
    window: str | None = "today",
    starts_after: str | None = None,
    ends_before: str | None = None,
    status: int | None = None,
    member_id: int | None = None,
    per_page: int = 100,
    page: int = 1,
) -> dict[str, Any]:
    """List opportunities whose rental starts (i.e. deliveries) fall in a window.

    Args:
        window: shortcut - "today" (default), "tomorrow", "yesterday",
            "this_week", "next_week", "last_week", "last_7_days", "next_7_days".
            Ignored if starts_after/ends_before is given.
        starts_after: ISO datetime - explicit window start (overrides window).
        ends_before: ISO datetime - explicit window end exclusive.
        status: optional status code filter (10=Booked, 25=Active, etc.).
        member_id: optional - restrict to one customer.
        per_page: page size (max 100). Default 100.
        page: page number (1-indexed).

    Times are interpreted in CURRENT_RMS_TIMEZONE (default Europe/Amsterdam).
    """
    win_from, win_to, label = _resolve_window(window, starts_after, ends_before)
    f: dict[str, Any] = {
        "starts_at_gteq": win_from,
        "starts_at_lt": win_to,
    }
    if status is not None:
        f["status_eq"] = status
    if member_id is not None:
        f["member_id_eq"] = member_id

    params: dict[str, Any] = {
        "page": page,
        "per_page": clamp_per_page(per_page, default=100),
        "q": _build_q(filters=f, sort="starts_at asc"),
    }
    result = await _safe_call(_get_client().get("/opportunities", params=params))
    _enrich_opportunities_response(result)
    if isinstance(result, dict):
        result["_window"] = {"label": label, "from": win_from, "to_exclusive": win_to, "filter_field": "starts_at"}
    return result


@mcp.tool()
@_instrument
async def list_collections(
    window: str | None = "today",
    starts_after: str | None = None,
    ends_before: str | None = None,
    status: int | None = None,
    member_id: int | None = None,
    per_page: int = 100,
    page: int = 1,
) -> dict[str, Any]:
    """List opportunities whose rental ends (i.e. collections) fall in a window.

    Same options as ``list_deliveries`` but filters on ``ends_at``.
    """
    win_from, win_to, label = _resolve_window(window, starts_after, ends_before)
    f: dict[str, Any] = {
        "ends_at_gteq": win_from,
        "ends_at_lt": win_to,
    }
    if status is not None:
        f["status_eq"] = status
    if member_id is not None:
        f["member_id_eq"] = member_id

    params: dict[str, Any] = {
        "page": page,
        "per_page": clamp_per_page(per_page, default=100),
        "q": _build_q(filters=f, sort="ends_at asc"),
    }
    result = await _safe_call(_get_client().get("/opportunities", params=params))
    _enrich_opportunities_response(result)
    if isinstance(result, dict):
        result["_window"] = {"label": label, "from": win_from, "to_exclusive": win_to, "filter_field": "ends_at"}
    return result


# ---------------------------------------------------------------------------
# Custom-field audit — the main workflow tool
# ---------------------------------------------------------------------------


def _extract_custom_fields(opp: dict[str, Any]) -> dict[str, Any]:
    """Normalise Current RMS' custom-field payload into {name: value}.

    Current RMS returns custom fields in one of these shapes:
      1. ``custom_fields: { "Delivery Start": "...", ... }``
      2. ``custom_fields: [ { "name": "Delivery Start", "value": "..." }, ... ]``
      3. Nested inside the ``opportunity`` wrapper.
    """
    raw = opp.get("custom_fields")
    if raw is None and isinstance(opp.get("opportunity"), dict):
        raw = opp["opportunity"].get("custom_fields")
    if raw is None:
        return {}
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, list):
        out: dict[str, Any] = {}
        for entry in raw:
            if not isinstance(entry, dict):
                continue
            name = entry.get("name") or entry.get("label") or entry.get("key")
            if not name:
                continue
            out[name] = entry.get("value")
        return out
    return {}


def _is_blank(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str) and value.strip() == "":
        return True
    if isinstance(value, (list, dict)) and len(value) == 0:
        return True
    return False


@mcp.tool()
@_instrument
async def audit_opportunity_custom_fields(
    required_fields: list[str] | None = None,
    direction: str = "deliveries",
    window: str | None = "this_week",
    starts_after: str | None = None,
    ends_before: str | None = None,
    status: int | None = None,
    max_pages: int = 10,
    per_page: int = 100,
) -> dict[str, Any]:
    """Audit opportunities for required custom fields.

    For each opportunity in the date window, check whether the named custom
    fields are filled. Returns a summary plus the list of opportunities still
    missing one or more fields.

    Args:
        required_fields: list of custom field names to check. Defaults to
            ``["Delivery Start", "Pickup End"]``.
        direction: which date to filter on -
            - ``"deliveries"`` (default) -> filter by ``starts_at`` in window
            - ``"collections"`` -> filter by ``ends_at`` in window
            - ``"both"`` -> opportunity matches if starts_at OR ends_at is in window
        window: shortcut like ``"today"``, ``"this_week"`` (default),
            ``"last_week"``, ``"last_7_days"``. Overridden by explicit dates.
        starts_after: ISO datetime - explicit window start.
        ends_before: ISO datetime - explicit window end exclusive.
        status: optional status filter (e.g. 25=Active).
        max_pages: safety cap on pagination (default 10 -> up to 1000 opps).
        per_page: per-page size (max 100).

    Returns:
        ``{
          "window": {label, from, to_exclusive, direction},
          "required_fields": [...],
          "total_checked": N,
          "fully_filled_count": N,
          "missing_count": N,
          "summary": { "<field>": {"filled": x, "missing": y} },
          "missing": [ { id, subject, starts_at, ends_at, member_name, missing_fields, custom_fields } ],
          "truncated": bool  # true if pagination hit max_pages cap
        }``
    """
    fields = required_fields or ["Delivery Start", "Pickup End"]
    win_from, win_to, label = _resolve_window(window, starts_after, ends_before)

    if direction == "collections":
        base_filter: dict[str, Any] = {"ends_at_gteq": win_from, "ends_at_lt": win_to}
        sort = "ends_at asc"
    elif direction == "both":
        # Ransack "OR" grouping
        base_filter = {
            "g": {
                "0": {"m": "or", "0": {"starts_at_gteq": win_from, "starts_at_lt": win_to},
                      "1": {"ends_at_gteq": win_from, "ends_at_lt": win_to}}
            }
        }
        sort = "starts_at asc"
    else:
        base_filter = {"starts_at_gteq": win_from, "starts_at_lt": win_to}
        sort = "starts_at asc"

    if status is not None:
        base_filter["status_eq"] = status

    pp = clamp_per_page(per_page, default=100)
    params: dict[str, Any] = {"q": _build_q(filters=base_filter, sort=sort)}

    client = _get_client()
    summary = {name: {"filled": 0, "missing": 0} for name in fields}
    missing: list[dict[str, Any]] = []
    total_checked = 0
    fully_filled_count = 0
    truncated = False

    try:
        async for opp in client.paginate(
            "/opportunities",
            params=params,
            max_pages=max_pages,
            per_page=pp,
            resource_key="opportunities",
        ):
            total_checked += 1
            cf = _extract_custom_fields(opp)
            missing_for_this = [name for name in fields if _is_blank(cf.get(name))]
            for name in fields:
                if _is_blank(cf.get(name)):
                    summary[name]["missing"] += 1
                else:
                    summary[name]["filled"] += 1
            if not missing_for_this:
                fully_filled_count += 1
            else:
                slim = _slim_opportunity(opp)
                slim["missing_fields"] = missing_for_this
                slim["custom_fields"] = {n: cf.get(n) for n in fields}
                missing.append(slim)

        if total_checked >= max_pages * pp:
            truncated = True

    except CurrentRmsError as exc:
        return {
            "error": str(exc),
            "status_code": exc.status_code,
            "body": exc.body,
        }

    return {
        "window": {
            "label": label,
            "from": win_from,
            "to_exclusive": win_to,
            "direction": direction,
        },
        "required_fields": fields,
        "total_checked": total_checked,
        "fully_filled_count": fully_filled_count,
        "missing_count": len(missing),
        "summary": summary,
        "missing": missing,
        "truncated": truncated,
    }


# ---------------------------------------------------------------------------
# Custom field definitions (schema discovery)
# ---------------------------------------------------------------------------


@mcp.tool()
@_instrument
async def list_custom_fields(
    applies_to: str | None = None,
    page: int = 1,
    per_page: int = 100,
    filters: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """List custom field DEFINITIONS configured in the account.

    Useful to discover exact names (e.g. confirm "Delivery Start" exists and
    what resource it applies to).

    Args:
        applies_to: optional - filter by attached resource, e.g. ``"Opportunity"``,
            ``"Member"``, ``"Product"`` (case-sensitive Rails model name).
        page, per_page: pagination.
        filters: extra Ransack filters.
    """
    f: dict[str, Any] = dict(filters or {})
    if applies_to:
        f["attachable_type_eq"] = applies_to
    params: dict[str, Any] = {
        "page": page,
        "per_page": clamp_per_page(per_page, default=100),
    }
    q = _build_q(filters=f, sort="name asc")
    if q:
        params["q"] = q
    return await _safe_call(_get_client().get("/custom_fields", params=params))


@mcp.tool()
@_instrument
async def list_custom_field_groups(
    page: int = 1,
    per_page: int = 100,
) -> dict[str, Any]:
    """List custom field groups (sections that organise custom fields in the UI)."""
    params = {"page": page, "per_page": clamp_per_page(per_page, default=100)}
    return await _safe_call(_get_client().get("/custom_field_groups", params=params))


# ---------------------------------------------------------------------------
# Projects
# ---------------------------------------------------------------------------


@mcp.tool()
@_instrument
async def list_projects(
    page: int = 1,
    per_page: int = 25,
    member_id: int | None = None,
    query: str | None = None,
    filters: dict[str, Any] | None = None,
    sort: str | None = "created_at desc",
) -> dict[str, Any]:
    """List projects (multi-opportunity engagements).

    Args:
        page, per_page: pagination.
        member_id: optional - restrict to one customer.
        query: optional substring matched against project name.
        filters: extra Ransack filters.
        sort: sort expression.
    """
    f: dict[str, Any] = dict(filters or {})
    if member_id is not None:
        f["member_id_eq"] = member_id
    if query:
        f["name_cont"] = query
    params: dict[str, Any] = {
        "page": page,
        "per_page": clamp_per_page(per_page),
    }
    q = _build_q(filters=f, sort=sort)
    if q:
        params["q"] = q
    return await _safe_call(_get_client().get("/projects", params=params))


@mcp.tool()
@_instrument
async def get_project(project_id: int) -> dict[str, Any]:
    """Retrieve a single project by id."""
    return await _safe_call(_get_client().get(f"/projects/{project_id}"))


# ---------------------------------------------------------------------------
# Document PDF fetchers
# ---------------------------------------------------------------------------


def _pdf_output_dir() -> Path:
    base = os.getenv("CURRENT_RMS_PDF_DIR")
    if base:
        path = Path(base).expanduser()
    else:
        path = Path.cwd() / "tmp"
    path.mkdir(parents=True, exist_ok=True)
    return path


async def _fetch_pdf(
    path: str,
    filename_hint: str,
    include_base64: bool = False,
) -> dict[str, Any]:
    try:
        content, content_type = await _get_client().get_binary(path)
    except CurrentRmsError as exc:
        return {
            "error": str(exc),
            "status_code": exc.status_code,
            "body": exc.body,
            "endpoint": path,
        }

    out_dir = _pdf_output_dir()
    safe_name = "".join(c for c in filename_hint if c.isalnum() or c in ("-", "_", "."))
    file_path = out_dir / f"{safe_name}.pdf"
    file_path.write_bytes(content)

    result: dict[str, Any] = {
        "path": str(file_path),
        "size_bytes": len(content),
        "content_type": content_type,
    }
    if include_base64:
        result["base64"] = base64.b64encode(content).decode("ascii")
    return result


@mcp.tool()
@_instrument
async def get_opportunity_pdf(
    opportunity_id: int,
    include_base64: bool = False,
) -> dict[str, Any]:
    """Download the PDF document for an opportunity (quote/contract).

    Args:
        opportunity_id: the opportunity id.
        include_base64: if True, include the file as a base64 string in the
            response (useful for clients that want to display the PDF inline).
            Default False to keep responses small.

    Saves the PDF to ``$CURRENT_RMS_PDF_DIR`` (or ``./tmp/`` by default) and
    returns the absolute path + size.
    """
    return await _fetch_pdf(
        f"/opportunities/{opportunity_id}/opportunity_documents.pdf",
        filename_hint=f"opportunity_{opportunity_id}",
        include_base64=include_base64,
    )


@mcp.tool()
@_instrument
async def get_project_pdf(
    project_id: int,
    include_base64: bool = False,
) -> dict[str, Any]:
    """Download the PDF document for a project.

    See ``get_opportunity_pdf`` for parameter semantics.
    """
    return await _fetch_pdf(
        f"/projects/{project_id}/project_documents.pdf",
        filename_hint=f"project_{project_id}",
        include_base64=include_base64,
    )


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------


def main() -> None:
    """Run the MCP server over stdio (default FastMCP transport).

    Prints a one-line environment banner to STDERR and fails fast with a clear
    message if credentials are missing, so you always know which environment
    (and mode) the process started in.
    """
    log_environment_banner()
    require_credentials()
    mcp.run()


if __name__ == "__main__":
    main()
