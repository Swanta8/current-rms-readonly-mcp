# CLAUDE.md — Projectinstructies current-rms-mcp

Vaste spelregels voor dit project. Lees dit eerst en houd je hier altijd aan,
ongeacht de opdracht. Bij twijfel: veiligheid (read-only) wint.

## 1. Eén omgeving, read-only by design

Deze MCP-server is **read-only**: hij leest uit Current RMS en kan **nooit**
schrijven (geen create/update/delete). Er is letterlijk geen write-code in de
codebase — geen `post`/`put`/`delete` op de client, geen write-tools op de
server. Dat is de sterkste garantie: niet "geblokkeerd", maar "bestaat niet".

De actieve omgeving wordt bepaald door environment-variabelen:

| Variabele                | Doel                                                    |
| ------------------------ | ------------------------------------------------------- |
| `CURRENT_RMS_SUBDOMAIN`  | Welk Current RMS-subdomein je leest (verplicht).        |
| `CURRENT_RMS_API_KEY`    | De `X-AUTH-TOKEN` voor dat subdomein.                   |
| `CURRENT_RMS_INSTANCE`   | Label in logs/output (default `current-rms-<subdomain>`).|

De API draait via `https://api.current-rms.com/api/v1/` met de headers
`X-SUBDOMAIN` en `X-AUTH-TOKEN`.

## 2. Read-only is structureel, geen runtime-vlag

- Er is **geen** `CURRENT_RMS_READ_ONLY`-vlag meer en **geen** write-pad om te
  blokkeren. De client (`client.py`) biedt enkel `get`, `get_binary` en
  `paginate`. De server (`server.py`) registreert uitsluitend read-tools.
- Nieuwe tools mogen **alleen lezen**. Voeg nooit `post`/`put`/`delete` of een
  write-tool toe — dat breekt de kerngarantie van dit project.

## 3. Actief subdomain altijd zichtbaar

Bij **elke** tool-call moet zichtbaar zijn tegen welk domein de call gaat:

- Elke tool-response bevat een `_environment`-blok:
  `{ instance, subdomain, base_url, mode, read_only }` (`mode` is altijd
  `read-only`).
- Elke HTTP-call logt naar **stderr** (nooit stdout — dat is het MCP-transport):
  `[current-rms-mcp] <subdomain>/<instance> GET <path> (read-only)`.
- Er is een read-only tool `get_environment_info()` om de actieve omgeving op te
  vragen.

## 4. Secrets & config

- Tokens en subdomain komen uit **environment-variabelen** (`.env` lokaal, of de
  `env`-blokken in de MCP-clientconfig). **Nooit** tokens committen.
- `.env` en `.mcp.json` staan in `.gitignore`. Gebruik `.env.example` en
  `.mcp.json.example` als template.
- Relevante env-vars: `CURRENT_RMS_SUBDOMAIN`, `CURRENT_RMS_API_KEY`,
  `CURRENT_RMS_INSTANCE`, optioneel `CURRENT_RMS_BASE_URL`,
  `CURRENT_RMS_TIMEOUT`, `CURRENT_RMS_TIMEZONE`, `CURRENT_RMS_PDF_DIR`.

## 5. Architectuur & conventies

- `src/current_rms_mcp/config.py` — leest env **één keer** in, exposeert een
  immutable `CONFIG` (altijd read-only) en helpers (`environment_block()`,
  `log_api_call()`, `log_environment_banner()`, `require_credentials()`).
- `src/current_rms_mcp/client.py` — `CurrentRmsClient`, async `httpx`-wrapper.
  Alleen read-calls: `get`, `get_binary`, `paginate`. Auth-headers staan hier.
- `src/current_rms_mcp/server.py` — FastMCP-server met de read-tools. Elke tool
  is versierd met `@_instrument` (logt de call + injecteert `_environment`).
- Filtering/sortering = **Ransack** (`q[<attr>_<predicate>]=<value>`). Tools
  nemen een platte `filters`-dict aan; de client wrapt naar `q[...]`.
  Predicaten: `_eq`, `_not_eq`, `_cont`, `_in[]`, `_gt/_gteq`, `_lt/_lteq`,
  `_start`. Sorteren via `sort` (bv. `"created_at desc"`). Paginatie: `page`
  (1-indexed) + `per_page` (max 100).
- Members = **contacten én organisaties**. Onderscheid met
  `membership_type_eq`: `"Organisation"`, `"Contact"`, `"Venue"`, `"User"`.
- Tijdvensters (`today`, `this_week`, ...) worden geïnterpreteerd in
  `CURRENT_RMS_TIMEZONE` (default `Europe/Amsterdam`).
- Stack: Python ≥3.10, `fastmcp`, `httpx`, `python-dotenv`. Transport = stdio.
  Run via `python -m current_rms_mcp`.

## 6. Werkregels voor wijzigingen

- Volg de `mcp-builder` best practices voor nieuwe (read-)tools: duidelijke
  docstrings met input/output-schema, `annotations` (`readOnlyHint: True`),
  actionable foutmeldingen.
- Log nooit tokens. Schrijf logging naar stderr, niet stdout.
- Verifieer de read-only garantie met `python tests/validate_guard.py` — die
  faalt als er ooit write-code (post/put/delete of een write-tool) terugkomt.
