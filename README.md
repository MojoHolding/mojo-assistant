# MOJO AI Assistant

In-house chat assistant for MOJO Rental staff. Ask in plain language about a
Freshdesk ticket, stock availability for given dates, or similar past jobs —
the assistant looks the answer up in live systems and replies in the chat.

Everything runs locally: the language model (Ollama), the search index
(ChromaDB) and the app. Customer data never leaves the machine.

```
 Browser (Microsoft 365 login)   Postman / n8n (X-API-Key)
              │                          │
           /chat/message            /api/v1/ask
              └──────────┬───────────────┘
                   agent loop (Ollama)
          ┌──────────────┼──────────────────┐
  get_ticket   find_items / check_inventory   search_past_tickets
 Freshdesk API       easyJOB SQL Server         ChromaDB  ← sync_tickets.py ← Freshdesk
```

## Project structure

```
main.py                 FastAPI app: chat page, login, API
config.py               All settings (read from .env)
agent/
  agent_loop.py         Tool-calling loop around Ollama, with system prompt
  tools.py              Tool descriptions the model sees
  tool_executor.py      Tool implementations (+ demo inventory)
integrations/
  freshdesk.py          Freshdesk API client (read-only)
  easyjob.py            easyJOB SQL Server adapter (read-only)
rag/
  embedder.py           Sentence-transformer embeddings
  vector_store.py       ChromaDB wrapper
web/
  auth.py               Microsoft 365 sign-in
  chat.py               Chat page + chat endpoint + audit log
api/                    /api/v1/ask and /api/v1/health/sources
static/chat.html        The chat page
sync_tickets.py         Copy Freshdesk tickets into ChromaDB (run on a schedule)
check_sources.py        Test Freshdesk + easyJOB connections
make_cert.py            Self-signed HTTPS certificate for the office pilot
tests/
```

## Quick start (your PC, no login)

```bat
python -m venv venv && venv\Scripts\activate
pip install -r requirements.txt
ollama pull llama3.2:3b

copy .env.example .env      :: fill FRESHDESK_DOMAIN / FRESHDESK_API_KEY, set AUTH_ENABLED=false
python check_sources.py --ticket 1029
python sync_tickets.py --since 2025-01-01
uvicorn main:app --reload    :: http://localhost:8000
```

Tests: `pytest` (no Ollama, Freshdesk or database needed).

## Data sources

| What | Source | How |
|---|---|---|
| One ticket by number | Freshdesk, live | `get_ticket` |
| Newest tickets | Freshdesk, live | `list_recent_tickets` |
| Units per site, free today | easyJOB, live | `stock_by_site` |
| List of sites (depots) | easyJOB, live | `list_sites` |
| Similar past jobs | ChromaDB copy of Freshdesk | `sync_tickets.py` (incremental; schedule every ~30 min) |
| Articles + availability per site | easyJOB (SQL Server), live | `INVENTORY_SOURCE=easyjob` |

**Two Freshdesk accounts (DE and US).** They are separate instances with their
own agents, so each needs its own domain and API key (`FRESHDESK_*` for DE,
`FRESHDESK_US_*` for US). Ticket numbers overlap between them, so every chat
user is pinned to one account: explicit lists (`FRESHDESK_US_USERS` /
`FRESHDESK_DE_USERS`) first, then `FRESHDESK_US_EMAIL_DOMAINS`, then the
user's Microsoft 365 usage location/country (read once at sign-in; countries in
`FRESHDESK_US_COUNTRIES` → US), else `FRESHDESK_DEFAULT_REGION`. The chat header
shows which one a user is on, and the audit log records it. `sync_tickets.py`
syncs both into ChromaDB tagged with `region`; past-ticket search only returns
the user's own region. `/api/v1/ask` takes `"region": "US"` in the body.

The assistant is **read-only**: it never creates or changes tickets or ERP data.
Use a `db_datareader` login for easyJOB anyway.

**How availability is calculated.** `check_inventory` uses easyJOB's own
function `dbo.GetAvbl2Stocks`, the same one behind the MOJO ERP dashboard and
easyJOB's "Avlb" column, so confirmed jobs, offers and workshop are already
subtracted. For each site it reports the **lowest** free quantity on any day of
the requested period (that's what can be promised for the whole period), the
day that low point falls on, and the confirmed jobs using the article.
Negative = overbooked. Periods are capped at `INVENTORY_MAX_DAYS` (92).

Switching inventory to easyJOB:
1. Set `INVENTORY_DB_URL` in `.env`.
2. `python check_sources.py --item "Bauzaun" --from 2026-11-01 --to 2026-11-03`
   — must list sites, matching articles and per-site availability.
3. Set `INVENTORY_SOURCE=easyjob`, restart.

## In-house chat (browser + Microsoft 365 login)

Colleagues open `https://<your-pc>:8443` in a browser, sign in with their
Microsoft 365 account, and chat. Follow-up questions work (the last few
messages are sent along), each answer shows which live lookups it made, and
every question/answer is logged with the user's email to `logs/chat.jsonl`.

| Path | What | Who can call it |
|---|---|---|
| `/` | Chat page | Signed-in MOJO users |
| `/chat/message` | JSON used by the page | Signed-in MOJO users |
| `/api/v1/*` | JSON API (`/ask`, `/health/sources`) | Signed-in users, or `X-API-Key: <INTERNAL_API_KEY>` (Postman / n8n) |
| `/health` | Liveness | Anyone |

**1. Register the app in Entra ID** (portal.azure.com → Microsoft Entra ID →
App registrations → New registration):

- Name `MOJO Assistant`, *Accounts in this organizational directory only*.
- Redirect URI: platform **Web**, `https://<your-pc>:8443/auth/callback`
  (must match `ENTRA_REDIRECT_URI` exactly; add `http://localhost:8000/auth/callback` too for local testing).
- Certificates & secrets → New client secret → copy the **Value**.
- API permissions: `User.Read` (delegated) is there by default — nothing else needed.
- Optional: Enterprise applications → MOJO Assistant → *Assignment required = Yes*,
  then add the users/groups who may use it.

**2. Fill `.env`** (see `.env.example`): `ENTRA_TENANT_ID`, `ENTRA_CLIENT_ID`,
`ENTRA_CLIENT_SECRET`, `ENTRA_REDIRECT_URI`, `SESSION_SECRET`, optionally
`ALLOWED_EMAIL_DOMAINS` and `INTERNAL_API_KEY`.

**3. HTTPS + start for the network:**

```bat
pip install -r requirements.txt
python make_cert.py                 :: prints the redirect URI to register
uvicorn main:app --host 0.0.0.0 --port 8443 --ssl-keyfile certs/key.pem --ssl-certfile certs/cert.pem
```

Allow the port once in Windows Firewall (admin PowerShell):
`New-NetFirewallRule -DisplayName "MOJO Assistant" -Direction Inbound -Protocol TCP -LocalPort 8443 -Action Allow -Profile Domain,Private`

Microsoft only accepts `https://` redirect addresses (except `localhost`), so
HTTPS is required. The self-signed certificate shows a browser warning — OK
for a pilot; for real use get a certificate from IT / the company CA, or put
the app behind the existing reverse proxy.

Local development without login: `AUTH_ENABLED=false` and `uvicorn main:app --reload`
→ `http://localhost:8000`.

## Safety checks (agent/guards.py)

The small model doesn't always follow the system prompt, so three rules are enforced in code:

- **No invented stock figures.** Every stock number and site name in an answer must appear in a
  tool result (or in the question). If not, the model is sent back once to look it up; if it still
  can't, the figures are withheld (or flagged with ⚠ if a stock lookup did run). Caught cases are
  logged under `"guard"` in `logs/chat.jsonl`.
- **Article numbers aren't tickets.** `1004626.00` is never looked up as a Freshdesk ticket.
- **Reply language** follows the question (or an explicit "in English" / "auf Deutsch"); ticket
  content is translated.

## Known limitations

- **Inventory is demo data** until `INVENTORY_SOURCE=easyjob` is set.
- **Laptop pilot.** The chat is only reachable while the laptop is on and awake.
- **One question at a time.** The local model handles requests sequentially;
  with several users, questions queue. An always-on server with a GPU is the
  next step after the pilot.
- **Small model.** `llama3.2:3b` is fast on a laptop but sometimes picks the
  wrong tool or phrases things oddly. Answers show which lookups were made so
  users can tell.
- **Conversation memory is in the browser.** The page sends the last few
  messages with each question; nothing is stored server-side.
- **No automated answer-quality checks yet.** `logs/chat.jsonl` is the place to
  look for wrong answers.
