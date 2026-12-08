"""
tests/test_integrations.py
The live adapters, exercised without a real ERP or Freshdesk account:
  * EasyJobInventory runs with canned rows instead of a database (item
    resolution, parameter binding); its SQL is syntax-checked as T-SQL.
  * FreshdeskClient runs against httpx.MockTransport.
"""
from datetime import date

import httpx
import pytest

from integrations.easyjob import EasyJobInventory, InventorySourceError, _like
from integrations.freshdesk import (
    FreshdeskClient, FreshdeskError, parse_ticket_id, summarise_ticket, ticket_to_document,
)
import agent.tool_executor as te
from config import settings


# ── easyJOB adapter ───────────────────────────────────────────────────────────

class RecordingEasyJob(EasyJobInventory):
    """EasyJobInventory with the database replaced by canned rows."""
    def __init__(self, responses):
        super().__init__(db_url="unused")
        self.responses, self.calls = list(responses), []

    def _fetch(self, sql, **params):
        self.calls.append((sql, params))
        return self.responses.pop(0)


ITEM = {"id": 7, "number": "10.0815", "name": "Belt Barrier black", "category": "Barriers",
        "sub_category": "Belt barriers", "owned_total": 300}


def test_like_escapes_wildcards():
    assert _like("50%_[x]") == "%50[%][_][[]x]%"


def test_resolve_exact_match_wins():
    inv = RecordingEasyJob([[ITEM]])
    assert inv.resolve_item(" 10.0815 ") == (ITEM, [])
    assert inv.calls[0][1] == {"q": "10.0815"}


def test_resolve_falls_back_to_single_search_hit():
    inv = RecordingEasyJob([[], [ITEM]])
    assert inv.resolve_item("belt")[0] == ITEM
    assert inv.calls[1][1]["pattern"] == "%belt%"


def test_resolve_ambiguous_returns_candidates():
    inv = RecordingEasyJob([[], [ITEM, dict(ITEM, id=8, number="10.0816")]])
    item, candidates = inv.resolve_item("belt")
    assert item is None and len(candidates) == 2


def test_availability_binds_parameters():
    inv = RecordingEasyJob([[]])
    inv.availability(7, date(2026, 11, 1), date(2026, 11, 3), site="Pyrbaum")
    sql, params = inv.calls[0]
    assert params == {"item_id": 7, "start": date(2026, 11, 1), "end": date(2026, 11, 3), "site": "%Pyrbaum%"}
    assert "GetAvbl2Stocks" in sql and "Pyrbaum" not in sql


def test_missing_db_url_is_a_clear_error():
    with pytest.raises(InventorySourceError, match="INVENTORY_DB_URL"):
        EasyJobInventory(db_url="").sites()


@pytest.mark.parametrize("name", ["SQL_FIND_ITEMS", "SQL_ITEM_EXACT", "SQL_AVAILABILITY",
                                  "SQL_CONFIRMED_JOBS", "SQL_SITES"])
def test_sql_is_valid_tsql_and_read_only(name):
    sqlglot = pytest.importorskip("sqlglot")
    import re
    import integrations.easyjob as ej
    sql = getattr(ej, name)
    # sqlglot doesn't know SQLAlchemy's :name placeholders — swap in T-SQL @vars.
    parsed = sqlglot.parse_one(re.sub(r":(\w+)", r"@\1", sql), read="tsql")
    assert parsed.key in ("select", "with") or parsed.find(sqlglot.exp.Select)
    assert not re.search(r"\b(insert|update|delete|merge|drop|alter|exec)\b", sql, re.I)


# ── Freshdesk ─────────────────────────────────────────────────────────────────

TICKET = {
    "id": 48213, "subject": "Absperrgitter Stadtfest", "status": 2, "priority": 3, "source": 2,
    "group_id": 10000003819, "tags": ["lead-B"], "created_at": "2026-10-01T08:00:00Z",
    "updated_at": "2026-10-02T09:00:00Z",
    "description": "<p>Wir brauchen <b>200</b> Gitter &amp; Matten</p>",
    "custom_fields": {"cf_event_segment": "Live", "cf_firma": "Stadt X", "cf_empty": None},
    "requester": {"name": "Max", "email": "max@example.com"},
    "conversations": [{"incoming": True, "private": False, "created_at": "2026-10-02T09:00:00Z",
                       "body_text": "Gibt es ein Update?"}],
}


def fd(handler):
    return FreshdeskClient(domain="mojo.freshdesk.com", api_key="k",
                           transport=httpx.MockTransport(handler), max_retries=1)


def test_parse_ticket_id():
    assert parse_ticket_id("#48213") == parse_ticket_id("FD-48213") == parse_ticket_id(48213) == 48213
    with pytest.raises(ValueError):
        parse_ticket_id("abc")


def test_get_ticket_summary():
    def handler(req):
        assert req.url.path == "/api/v2/tickets/48213"
        assert "conversations" in req.url.params["include"]
        return httpx.Response(200, json=TICKET)
    s = summarise_ticket(fd(handler).get_ticket("#48213"))
    assert s["status"] == "Open" and s["priority"] == "High"
    assert s["description"] == "Wir brauchen 200 Gitter & Matten"
    assert "cf_empty" not in s["custom_fields"]
    assert s["latest_conversations"][0]["from_customer"] is True


def test_rate_limit_is_retried(monkeypatch):
    monkeypatch.setattr("integrations.freshdesk.time.sleep", lambda s: None)
    calls = {"n": 0}
    def handler(req):
        calls["n"] += 1
        return httpx.Response(429, headers={"Retry-After": "1"}) if calls["n"] == 1 else httpx.Response(200, json=TICKET)
    assert fd(handler).get_ticket(48213)["id"] == 48213
    assert calls["n"] == 2


def test_http_error_raises():
    with pytest.raises(FreshdeskError, match="404"):
        fd(lambda req: httpx.Response(404, text="not found")).get_ticket(1)


def test_iter_tickets_pages():
    pages = {1: [dict(TICKET, id=i, updated_at=f"2026-10-0{i}T00:00:00Z") for i in (1, 2)], 2: [dict(TICKET, id=3)]}
    def handler(req):
        assert req.url.params["updated_since"] == "2026-01-01T00:00:00Z"
        return httpx.Response(200, json=pages[int(req.url.params["page"])])
    ids = [t["id"] for t in fd(handler).iter_tickets("2026-01-01T00:00:00Z", per_page=2)]
    assert ids == [1, 2, 3]


def test_ticket_document_metadata_is_scalar():
    doc_id, text_, meta = ticket_to_document(TICKET)
    assert doc_id == "fd_48213" and "Absperrgitter" in text_
    assert all(isinstance(v, (str, int, float, bool)) for v in meta.values())
    assert meta["cf_event_segment"] == "Live"


# ── get_ticket tool ───────────────────────────────

@pytest.fixture
def use_freshdesk(monkeypatch):
    client = fd(lambda req: httpx.Response(200, json=TICKET))
    monkeypatch.setattr(te, "_freshdesk", lambda: client)


def test_get_ticket_tool(use_freshdesk):
    assert te.get_ticket("48213")["ticket_id"] == 48213
