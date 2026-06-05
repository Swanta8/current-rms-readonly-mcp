<div align="center">

<img src="assets/banner.svg" alt="Current RMS MCP" width="100%" />

<br/>

[![Read-only](https://img.shields.io/badge/mode-read--only-22D3A6?style=for-the-badge)](#why-read-only)
[![Python](https://img.shields.io/badge/python-3.10%2B-3776AB?style=for-the-badge&logo=python&logoColor=white)](#requirements)
[![FastMCP](https://img.shields.io/badge/built%20with-FastMCP-38BDF8?style=for-the-badge)](https://github.com/jlowin/fastmcp)
[![License: MIT](https://img.shields.io/badge/license-MIT-64748B?style=for-the-badge)](LICENSE)

**A read-only [Model Context Protocol](https://modelcontextprotocol.io/) server for the [Current RMS](https://current-rms.com/) rental management API.**
Plug your opportunities, products, and contacts into Claude — safely.

</div>

---

## ✨ Highlights

- 🔒 **Read-only by design.** There is *no* write code anywhere in the codebase — no `POST`/`PUT`/`DELETE`, no write tools. It physically cannot create, update, or delete. Not "blocked" — *non-existent*.
- 📦 **20 tools out of the box** — opportunities, products & stock, members (contacts *and* organisations), projects, PDFs, custom-field discovery, and a delivery/collection audit.
- 🧭 **Always knows where it is.** Every response carries an `_environment` block and every call is logged to stderr, so you never read the wrong account by accident.
- ⚡ **One-command install** and a copy-paste client config.
- 🔑 **Your token stays local.** `.env` and `.mcp.json` are gitignored; nothing secret is ever committed.

## 🚀 Quick start

```bash
git clone https://github.com/Swanta8/current-rms-readonly-mcp.git
cd current-rms-mcp
./install.sh
```

`install.sh` creates the virtualenv, installs the package, prepares your local
`.env` + `.mcp.json` from templates, and verifies the read-only build. Then just
**add your API key** (next section) and point your MCP client at it.

> Windows / manual install? See [Manual install](#-manual-install) below.

## 🔑 Add your API key

Find your key in Current RMS: **Profile (top-right) → System Setup → API**.
Then add it in **one** of these two places (whichever your client uses):

**Option A — `.env`** (for a quick local run / tests):

```dotenv
CURRENT_RMS_SUBDOMAIN=your-subdomain
CURRENT_RMS_API_KEY=paste-your-token-here
```

**Option B — `.mcp.json` / client config** (recommended for Claude):

```jsonc
"env": {
  "CURRENT_RMS_SUBDOMAIN": "your-subdomain",
  "CURRENT_RMS_API_KEY": "paste-your-token-here"
}
```

That's it. Set `CURRENT_RMS_SUBDOMAIN` to your Current RMS subdomain (the part
before `.current-rms.com` when you log in). **Never commit your real token** —
`.env` and `.mcp.json` are gitignored on purpose.

## 🔌 Connect to your client

<details open>
<summary><b>Claude Code</b></summary>

A ready template lives in **`.mcp.json.example`** (copied to `.mcp.json` by the
installer). Or add it from the CLI:

```bash
claude mcp add current-rms \
  -e CURRENT_RMS_SUBDOMAIN=your-subdomain \
  -e CURRENT_RMS_API_KEY=paste-your-token-here \
  -- "$(pwd)/.venv/bin/python" -m current_rms_mcp
```
</details>

<details>
<summary><b>Claude Desktop</b></summary>

Open `~/Library/Application Support/Claude/claude_desktop_config.json` (macOS)
or `%APPDATA%\Claude\claude_desktop_config.json` (Windows) and add:

```json
{
  "mcpServers": {
    "current-rms": {
      "command": "/ABSOLUTE/PATH/TO/current-rms-mcp/.venv/bin/python",
      "args": ["-m", "current_rms_mcp"],
      "env": {
        "CURRENT_RMS_SUBDOMAIN": "your-subdomain",
        "CURRENT_RMS_API_KEY": "paste-your-token-here"
      }
    }
  }
}
```

Restart Claude Desktop — the `current-rms` server appears.
</details>

## 🧰 What it exposes

All tools are **read-only**.

| Group | Tools |
| ----- | ----- |
| **Environment** | `get_environment_info` |
| **Members** *(contacts **and** organisations)* | `list_members`, `get_member`, `search_members` |
| **Opportunities** | `list_opportunities`, `get_opportunity`, `list_opportunity_items`, `list_deliveries`, `list_collections`, `audit_opportunity_custom_fields` |
| **Products & inventory** | `list_products`, `get_product`, `list_stock_levels`, `check_product_availability` |
| **Projects & documents** | `list_projects`, `get_project`, `get_opportunity_pdf`, `get_project_pdf` |
| **Schema discovery** | `list_custom_fields`, `list_custom_field_groups` |

> **Contacts vs. organisations:** Current RMS calls both "members". Filter by type:
> `list_members(filters={"membership_type_eq": "Organisation"})` for companies,
> `"Contact"` for people (also `"Venue"`, `"User"`).

## 🛡️ Why read-only

The strongest safety guarantee isn't a runtime check you can misconfigure — it's
the *absence* of capability. This server's HTTP client (`client.py`) only
implements `get` / `get_binary` / `paginate`; the server (`server.py`) only
registers read tools. There is no code path to a write, regardless of how a tool
is invoked.

Prove it yourself (no network, no token needed):

```bash
python tests/validate_guard.py
```

It asserts the client has no `post`/`put`/`delete`, the server registers no
write tools, and reads still work — exiting non-zero if a write ever sneaks back
in.

## 🔎 Filter syntax cheatsheet

Current RMS uses [Ransack](https://github.com/activerecord-hackery/ransack)
predicates. Tools take a flat `filters` dict — no `q[...]` wrapping needed.

| Predicate | Meaning | Example |
| --------- | ------- | ------- |
| `_eq` | equals | `{"status_eq": 10}` |
| `_not_eq` | not equals | `{"status_not_eq": 40}` |
| `_cont` | substring (case-insensitive) | `{"name_cont": "Acme"}` |
| `_start` | starts with | `{"name_start": "AV"}` |
| `_in` | in a set (pass a list) | `{"id_in": [1, 2, 3]}` |
| `_gt`/`_gteq` | greater than / ≥ | `{"starts_at_gteq": "2026-01-01"}` |
| `_lt`/`_lteq` | less than / ≤ | `{"ends_at_lteq": "2026-12-31"}` |

Sort with `sort` (`"created_at desc"`). Paginate with `page` (1-indexed) and
`per_page` (max 100). Window shortcuts (`today`, `this_week`, `last_week`,
`last_7_days`, …) are interpreted in `CURRENT_RMS_TIMEZONE` (default
`Europe/Amsterdam`).

## 💬 Example prompts

- "Show all opportunities for member 1234 that start this month."
- "List the 10 most recently added customers."
- "Find products with 'wireless mic' in the name and their stock levels."
- "Is product 5678 available between 2026-06-01 and 2026-06-15?"
- "Which deliveries are happening today?" → `list_deliveries(window="today")`
- "Audit last week: are *Delivery Start* and *Pickup End* filled on every delivery and collection?" → `audit_opportunity_custom_fields(direction="both", window="last_week")`
- "List all organisations" → `list_members(filters={"membership_type_eq": "Organisation"})`
- "Get the PDF for opportunity 9876." → `get_opportunity_pdf(opportunity_id=9876)`
- "Which environment am I on?" → `get_environment_info()`

## 🧱 Manual install

Requires **Python 3.10+**.

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e .
cp .env.example .env               # then paste your token into .env
python -m current_rms_mcp          # waits on stdio for an MCP client
```

## 🧩 Extending it

This project is intentionally read-only — **do not add write tools.** To add a
new *read* tool, follow the existing pattern in `server.py`: decorate with
`@mcp.tool(annotations={"readOnlyHint": True, ...})` + `@_instrument`, then use
the client's `get` / `paginate`. API endpoints are documented at
<https://api.current-rms.com/doc>.

## 🩺 Troubleshooting

- **`Missing Current RMS credentials`** — env vars not picked up. Ensure `.env`
  is in the repo root, or pass them via your client's `env` block.
- **HTTP 401 / 403** — wrong subdomain or API key, or the key was disabled.
- **HTTP 404 on `/products/{id}/availability`** — some accounts don't expose it.
  Fall back to `list_stock_levels` filtered by `product_id`.
- **Index endpoints miss records** — they default to active records only. Add a
  filter like `{"active_eq": false}` to include archived ones.

## 📄 License

[MIT](LICENSE) © Swanta8
