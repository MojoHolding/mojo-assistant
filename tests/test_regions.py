"""
tests/test_regions.py
Two Freshdesk accounts (DE / US): which account a user gets, which client the
tools use, and how synced tickets are kept apart. No network.
"""
import json

import httpx
import pytest

import agent.tool_executor as te
import integrations.freshdesk as fd
from config import settings
from integrations.freshdesk import (
    FreshdeskClient, FreshdeskError, configured_regions, current_region, get_freshdesk,
    normalise_region, region_for_user, ticket_to_document, use_region,
)


@pytest.fixture
def both_accounts(monkeypatch):
    monkeypatch.setattr(settings, "freshdesk_domain", "mojo-de.freshdesk.com")
    monkeypatch.setattr(settings, "freshdesk_api_key", "de-key")
    monkeypatch.setattr(settings, "freshdesk_us_domain", "mojo-us.freshdesk.com")
    monkeypatch.setattr(settings, "freshdesk_us_api_key", "us-key")


def test_normalise_region():
    assert normalise_region("us") == normalise_region(" USA ") == "US"
    assert normalise_region("de") == normalise_region("Deutschland") == "DE"
    assert normalise_region(None) == normalise_region("xx") == "DE"


def test_region_for_user_order(monkeypatch):
    assert region_for_user("a@mojogroup.com") == "DE"                                  # default
    assert region_for_user("a@mojogroup.com", {"usageLocation": "US"}) == "US"         # M365
    assert region_for_user("a@mojogroup.com", {"usageLocation": None, "country": "United States"}) == "US"
    assert region_for_user("a@mojogroup.com", {"usageLocation": "AT"}) == "DE"
    monkeypatch.setattr(settings, "freshdesk_us_email_domains", "mojorental.us")
    assert region_for_user("b@MojoRental.us") == "US"                                  # email domain
    monkeypatch.setattr(settings, "freshdesk_de_users", "a@mojogroup.com")
    assert region_for_user("A@mojogroup.com", {"usageLocation": "US"}) == "DE"         # explicit list wins
    monkeypatch.setattr(settings, "freshdesk_us_users", "c@mojogroup.com")
    assert region_for_user("c@mojogroup.com", {"usageLocation": "DE"}) == "US"
    monkeypatch.setattr(settings, "freshdesk_us_countries", "US,CA")
    assert region_for_user("d@mojogroup.com", {"usageLocation": "CA"}) == "US"


def test_clients_per_region(both_accounts):
    assert configured_regions() == ["DE", "US"]
    assert get_freshdesk("DE").domain == "mojo-de.freshdesk.com"
    assert get_freshdesk().domain == "mojo-de.freshdesk.com"
    with use_region("US"):
        assert current_region() == "US"
        assert get_freshdesk().domain == "mojo-us.freshdesk.com"
    assert current_region() == "DE"


def test_us_not_configured_is_a_clear_error(monkeypatch):
    monkeypatch.setattr(settings, "freshdesk_us_domain", "")
    with pytest.raises(FreshdeskError, match="FRESHDESK_US_DOMAIN"):
        FreshdeskClient(region="US")


def test_us_key_is_used_for_us_requests(both_accounts, monkeypatch):
    seen = {}

    def handler(req):
        seen["host"], seen["auth"] = req.url.host, req.headers["authorization"]
        return httpx.Response(200, json={"id": 7, "subject": "Fence", "status": 2, "priority": 1})

    monkeypatch.setattr(fd, "_clients", {"US": FreshdeskClient(region="US", transport=httpx.MockTransport(handler))})
    with use_region("US"):
        out = te.get_ticket(7)
    assert out["freshdesk"] == "US" and out["ticket_id"] == 7
    assert seen["host"] == "mojo-us.freshdesk.com"
    assert seen["auth"] == httpx.BasicAuth("us-key", "X")._auth_header


def test_ticket_documents_do_not_collide():
    t = {"id": 1107, "subject": "x", "status": 2, "priority": 1}
    de_id, _, de_meta = ticket_to_document(t)
    us_id, _, us_meta = ticket_to_document(t, region="US")
    assert (de_id, de_meta["region"]) == ("fd_1107", "DE")
    assert (us_id, us_meta["region"]) == ("fd_us_1107", "US")


def test_search_past_tickets_filters_by_region(monkeypatch):
    seen = {}

    class Store:
        def query(self, collection, query, n_results, where=None):
            seen["where"] = where
            return []

    monkeypatch.setattr(te, "get_store", lambda: Store())
    with use_region("US"):
        assert te.search_past_tickets("barriers")["freshdesk"] == "US"
    assert seen["where"] == {"region": "US"}


def test_agent_pins_region_and_tells_the_model(monkeypatch):
    import agent.agent_loop as al
    seen = {}

    class Model:
        def chat(self, model, messages, tools, options, think=None):
            seen["system"] = messages[0]["content"]
            seen["region"] = current_region()
            return {"message": {"role": "assistant", "content": "ok"}}

    monkeypatch.setattr(al, "client", Model())
    al.run_agent("hi", region="us")
    assert seen["region"] == "US" and "Freshdesk account for this user: US" in seen["system"]
    assert current_region() == "DE"     # reset afterwards


def test_sync_state_legacy_format_counts_as_de(tmp_path, monkeypatch):
    import sync_tickets
    f = tmp_path / ".sync_state.json"
    f.write_text(json.dumps({"last_updated_at": "2026-10-08T12:00:43Z", "last_run": "x"}))
    monkeypatch.setattr(sync_tickets, "STATE_FILE", f)
    assert sync_tickets.load_state() == {"DE": {"last_updated_at": "2026-10-08T12:00:43Z", "last_run": "x"}}
