"""
integrations/freshdesk.py
Minimal Freshdesk v2 REST client — only what the assistant needs.

    get_ticket(id)                 live lookup incl. last conversations
    iter_tickets(updated_since)    paged listing for the RAG sync job
    me()                           auth check for /health/sources

Two accounts: DE (FRESHDESK_DOMAIN/_API_KEY) and US (FRESHDESK_US_*). They are
separate Freshdesk instances with their own agents and overlapping ticket
numbers. get_freshdesk() returns the client for the region of the current
request — set with use_region(), which run_agent does from the signed-in user.

Read-only: the assistant never creates or changes tickets.

Auth is HTTP Basic with the API key as username and "X" as password.
429 responses are retried after the Retry-After header (Freshdesk rate limits
per account per minute, shared with n8n and everything else using the key).
"""
from __future__ import annotations

import html
import re
import time
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from typing import Iterator

import httpx

from config import settings

STATUS = {2: "Open", 3: "Pending", 4: "Resolved", 5: "Closed"}
PRIORITY = {1: "Low", 2: "Medium", 3: "High", 4: "Urgent"}
SOURCE = {1: "Email", 2: "Portal", 3: "Phone", 7: "Chat", 9: "Feedback widget", 10: "Outbound email"}

_MAX_PAGE = 300            # Freshdesk refuses page numbers above this
_TAGS = re.compile(r"<[^>]+>")


class FreshdeskError(RuntimeError):
    pass


# ── Regions (DE / US accounts) ────────────────────────────────────────────────

REGIONS = ("DE", "US")


def normalise_region(value, default: str | None = None) -> str:
    """'de', ' US ', 'usa' → 'DE' / 'US'. Unknown/empty → default (else FRESHDESK_DEFAULT_REGION)."""
    v = str(value or "").strip().upper()
    v = {"USA": "US", "GER": "DE", "GERMANY": "DE", "DEUTSCHLAND": "DE"}.get(v, v)
    if v in REGIONS:
        return v
    fallback = default if default is not None else settings.freshdesk_default_region
    v = str(fallback or "DE").strip().upper()
    return v if v in REGIONS else "DE"


def region_credentials(region: str) -> tuple[str, str]:
    """(domain, api_key) from .env for a region."""
    if normalise_region(region) == "US":
        return settings.freshdesk_us_domain, settings.freshdesk_us_api_key
    return settings.freshdesk_domain, settings.freshdesk_api_key


def configured_regions() -> list[str]:
    """Regions with both a domain and an API key set."""
    return [r for r in REGIONS if all(x.strip() for x in region_credentials(r))]


def _csv(value: str) -> set[str]:
    return {x.strip().lower() for x in (value or "").split(",") if x.strip()}


_US_COUNTRY_NAMES = {"united states", "united states of america", "usa", "us"}


def region_for_user(email: str | None, profile: dict | None = None) -> str:
    """Which Freshdesk account a signed-in user works with.

    1. explicit lists FRESHDESK_US_USERS / FRESHDESK_DE_USERS
    2. FRESHDESK_US_EMAIL_DOMAINS
    3. Microsoft 365 profile (usageLocation, then country) vs FRESHDESK_US_COUNTRIES
    4. FRESHDESK_DEFAULT_REGION
    """
    email = (email or "").strip().lower()
    if email in _csv(settings.freshdesk_us_users):
        return "US"
    if email in _csv(settings.freshdesk_de_users):
        return "DE"
    if "@" in email and email.rsplit("@", 1)[1] in _csv(settings.freshdesk_us_email_domains):
        return "US"
    us_countries = _csv(settings.freshdesk_us_countries)
    if "us" in us_countries:
        us_countries |= _US_COUNTRY_NAMES
    for key in ("usageLocation", "country"):
        value = str((profile or {}).get(key) or "").strip().lower()
        if value:
            return "US" if value in us_countries else normalise_region(None)
    return normalise_region(None)


_current_region: ContextVar[str | None] = ContextVar("freshdesk_region", default=None)


def current_region() -> str:
    return normalise_region(_current_region.get())


@contextmanager
def use_region(region: str | None):
    """All get_freshdesk() calls inside the block go to this region's account."""
    token = _current_region.set(normalise_region(region))
    try:
        yield
    finally:
        _current_region.reset(token)


def strip_html(value: str | None) -> str:
    text = _TAGS.sub(" ", value or "")
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def parse_ticket_id(value) -> int:
    """Accept 12345, '12345', '#12345' or 'FD-12345'.

    Refuses article-number shapes like '1004626.00' or '10.0815' (easyJOB item
    numbers) instead of gluing their digits into a non-existent ticket id."""
    if isinstance(value, float) or re.fullmatch(r"\s*#?\d+[.,]\d+\s*", str(value)):
        raise ValueError(f"{value!r} looks like an article number (easyJOB), not a ticket number. "
                         "Ticket numbers are whole numbers like 1107.")
    digits = re.sub(r"\D", "", str(value))
    if not digits:
        raise ValueError(f"Not a Freshdesk ticket id: {value!r}")
    return int(digits)


class FreshdeskClient:
    def __init__(self, domain: str | None = None, api_key: str | None = None,
                 timeout: float | None = None, transport: httpx.BaseTransport | None = None,
                 max_retries: int = 3, region: str = "DE"):
        self.region = normalise_region(region)
        env_domain, env_key = region_credentials(self.region)
        domain = (domain if domain is not None else env_domain).strip()
        api_key = api_key if api_key is not None else env_key
        if not domain or not api_key:
            prefix = "FRESHDESK_US_" if self.region == "US" else "FRESHDESK_"
            raise FreshdeskError(f"Freshdesk {self.region} is not configured: set {prefix}DOMAIN and "
                                 f"{prefix}API_KEY in .env")
        domain = domain.removeprefix("https://").removeprefix("http://").rstrip("/")
        self.domain = domain
        self._max_retries = max_retries
        self._http = httpx.Client(
            base_url=f"https://{domain}/api/v2",
            auth=(api_key, "X"),
            timeout=timeout or settings.freshdesk_timeout,
            headers={"Content-Type": "application/json"},
            transport=transport,
        )

    # ── HTTP ──────────────────────────────────────────────────────────────────
    def _request(self, method: str, path: str, **kw) -> httpx.Response:
        for attempt in range(self._max_retries + 1):
            try:
                r = self._http.request(method, path, **kw)
            except httpx.HTTPError as e:
                if attempt == self._max_retries:
                    raise FreshdeskError(f"Freshdesk unreachable: {e}") from e
                time.sleep(2 ** attempt)
                continue
            if r.status_code == 429 and attempt < self._max_retries:
                time.sleep(min(int(r.headers.get("Retry-After", "30") or 30), 120))
                continue
            if r.status_code >= 400:
                raise FreshdeskError(f"Freshdesk {method} {path} → {r.status_code}: {r.text[:300]}")
            return r
        raise FreshdeskError("Freshdesk rate limit: retries exhausted")

    # ── Endpoints ─────────────────────────────────────────────────────────────
    def me(self) -> dict:
        return self._request("GET", "/agents/me").json()

    def get_ticket(self, ticket_id, with_conversations: bool = True) -> dict:
        tid = parse_ticket_id(ticket_id)
        include = "conversations,requester" if with_conversations else "requester"
        return self._request("GET", f"/tickets/{tid}", params={"include": include}).json()

    def recent_tickets(self, per_page: int = 5) -> list[dict]:
        """Newest tickets first (Freshdesk's list covers the last 30 days by default)."""
        return self._request("GET", "/tickets", params={
            "order_by": "created_at", "order_type": "desc",
            "per_page": max(1, min(int(per_page), 100)), "include": "requester",
        }).json()

    def iter_tickets(self, updated_since: str, per_page: int = 100) -> Iterator[dict]:
        """All tickets updated at/after `updated_since` (ISO 8601), oldest first.

        Freshdesk caps the page number, so when the cap is hit the window is
        restarted from the last updated_at seen. Duplicates at the seam are
        harmless — the sync upserts by ticket id.
        """
        since = updated_since
        while True:
            last_seen = None
            for page in range(1, _MAX_PAGE + 1):
                batch = self._request("GET", "/tickets", params={
                    "updated_since": since, "per_page": per_page, "page": page,
                    "order_by": "updated_at", "order_type": "asc", "include": "description",
                }).json()
                yield from batch
                if batch:
                    last_seen = batch[-1]["updated_at"]
                if len(batch) < per_page:
                    return
            if not last_seen or last_seen == since:
                return
            since = last_seen


# ── Shaping for the LLM and for the vector store ──────────────────────────────

def summarise_ticket(t: dict, max_conversations: int = 5) -> dict:
    """Compact, model-friendly view of a ticket (no raw HTML, bounded size)."""
    requester = t.get("requester") or {}
    convs = t.get("conversations") or []
    custom = {k: v for k, v in (t.get("custom_fields") or {}).items() if v not in (None, "", [])}
    return {
        "ticket_id": t["id"],
        "subject": t.get("subject"),
        "status": STATUS.get(t.get("status"), t.get("status")),
        "priority": PRIORITY.get(t.get("priority"), t.get("priority")),
        "source": SOURCE.get(t.get("source"), t.get("source")),
        "group_id": t.get("group_id"),
        "responder_id": t.get("responder_id"),
        "company_id": t.get("company_id"),
        "requester": {"name": requester.get("name"), "email": requester.get("email")} if requester else None,
        "tags": t.get("tags") or [],
        "created_at": t.get("created_at"),
        "updated_at": t.get("updated_at"),
        "due_by": t.get("due_by"),
        "custom_fields": custom,
        "description": strip_html(t.get("description_text") or t.get("description"))[:1500],
        "latest_conversations": [
            {
                "from_customer": bool(c.get("incoming")),
                "private_note": bool(c.get("private")),
                "created_at": c.get("created_at"),
                "text": strip_html(c.get("body_text") or c.get("body"))[:600],
            }
            for c in convs[-max_conversations:]
        ],
        "conversation_count_returned": len(convs),
    }


def ticket_row(t: dict) -> dict:
    """One line of a ticket list: enough to pick a ticket, not its full content."""
    requester = t.get("requester") or {}
    return {
        "ticket_id": t["id"],
        "subject": t.get("subject"),
        "status": STATUS.get(t.get("status"), t.get("status")),
        "priority": PRIORITY.get(t.get("priority"), t.get("priority")),
        "requester": requester.get("name") or requester.get("email"),
        "created_at": t.get("created_at"),
        "updated_at": t.get("updated_at"),
    }


def ticket_to_document(t: dict, region: str = "DE") -> tuple[str, str, dict]:
    """(chroma_id, text, metadata) for one ticket. Metadata values must be scalars.

    DE ids stay fd_<id> (as before the US account was added); US ids are
    fd_us_<id>, because both accounts number tickets from 1."""
    region = normalise_region(region, default="DE")
    custom = {k: v for k, v in (t.get("custom_fields") or {}).items()
              if v not in (None, "", []) and isinstance(v, (str, int, float, bool))}
    parts = [
        f"Ticket #{t['id']}",
        t.get("subject") or "(no subject)",
        f"Status: {STATUS.get(t.get('status'), t.get('status'))}",
        f"Priority: {PRIORITY.get(t.get('priority'), t.get('priority'))}",
    ]
    if t.get("tags"):
        parts.append("Tags: " + ", ".join(t["tags"]))
    parts += [f"{k}: {v}" for k, v in custom.items()]
    body = strip_html(t.get("description_text") or t.get("description"))
    text = " | ".join(str(p) for p in parts) + "\n" + body[:2000]

    meta = {
        "ticket_id": str(t["id"]),
        "source": "freshdesk",
        "region": region,
        "subject": (t.get("subject") or "")[:200],
        "status": STATUS.get(t.get("status"), str(t.get("status"))),
        "priority": PRIORITY.get(t.get("priority"), str(t.get("priority"))),
        "created_at": t.get("created_at") or "",
        "updated_at": t.get("updated_at") or "",
    }
    if t.get("group_id"):
        meta["group_id"] = int(t["group_id"])
    for k in ("cf_event_segment", "cf_firma", "cf_postleitzahl158011", "cf_besucherzahl"):
        if k in custom:
            meta[k] = str(custom[k])[:200]
    doc_id = f"fd_{t['id']}" if region == "DE" else f"fd_{region.lower()}_{t['id']}"
    return doc_id, text, meta


def iso_utc(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


_clients: dict[str, FreshdeskClient] = {}


def get_freshdesk(region: str | None = None) -> FreshdeskClient:
    """Client for `region`, or for the current request's region (see use_region)."""
    region = normalise_region(region) if region else current_region()
    if region not in _clients:
        _clients[region] = FreshdeskClient(region=region)
    return _clients[region]
