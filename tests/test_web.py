"""
tests/test_web.py
The in-house chat and its login gate, via FastAPI's TestClient.
Ollama / ChromaDB are stubbed only if they aren't installed, and run_agent is
replaced with a fake, so no model or vector store is needed.
"""
import importlib
import json
import sys
import types

import pytest
from fastapi.testclient import TestClient

for name in ("ollama", "chromadb", "chromadb.config", "sentence_transformers"):
    try:
        importlib.import_module(name)
    except ImportError:
        mod = types.ModuleType(name)
        mod.Client = lambda *a, **k: None
        mod.PersistentClient = lambda *a, **k: None
        mod.Settings = lambda *a, **k: None
        mod.SentenceTransformer = lambda *a, **k: None
        sys.modules[name] = mod

from config import settings
from agent.agent_loop import AgentResult, _clean_history


@pytest.fixture
def app_factory(monkeypatch, tmp_path):
    calls = []

    def fake_run_agent(message, max_turns=None, history=None, region=None):
        calls.append({"message": message, "history": history, "region": region})
        return AgentResult(
            answer=f"Echo: {message}",
            tool_calls=[{"turn": 1, "tool": "get_ticket", "input": {"ticket_id": 1029},
                         "output": {"ticket_id": 1029}}],
            turns=2,
        )

    def make(auth_enabled=True, api_key=""):
        monkeypatch.setattr(settings, "auth_enabled", auth_enabled)
        monkeypatch.setattr(settings, "internal_api_key", api_key)
        monkeypatch.setattr(settings, "chat_log_file", str(tmp_path / "chat.jsonl"))
        monkeypatch.setattr(settings, "entra_redirect_uri", "http://testserver/auth/callback")
        import web.chat
        monkeypatch.setattr(web.chat, "run_agent", fake_run_agent)
        import main
        return TestClient(main.app, follow_redirects=False), calls, tmp_path / "chat.jsonl"
    return make


def test_health_is_public(app_factory):
    client, _, _ = app_factory()
    assert client.get("/health").json()["status"] == "ok"


def test_page_redirects_to_microsoft_login_when_signed_out(app_factory):
    client, _, _ = app_factory()
    r = client.get("/")
    assert r.status_code in (302, 307) and r.headers["location"] == "/auth/login"


def test_api_rejects_anonymous(app_factory):
    client, _, _ = app_factory()
    assert client.post("/chat/message", json={"message": "hi"}).status_code == 401
    assert client.post("/api/v1/ask", json={"question": "hi"}).status_code == 401


def test_api_key_unlocks_v1_api(app_factory, monkeypatch):
    client, _, _ = app_factory(api_key="s3cret")
    import api.routes
    monkeypatch.setattr(api.routes, "run_agent", lambda q, max_turns=None, region=None: AgentResult(answer="ok"))
    assert client.post("/api/v1/ask", json={"question": "hi"},
                       headers={"X-API-Key": "wrong"}).status_code == 401
    r = client.post("/api/v1/ask", json={"question": "hi"}, headers={"X-API-Key": "s3cret"})
    assert r.status_code == 200 and r.json()["answer"] == "ok"


def test_chat_round_trip_with_history_and_audit_log(app_factory):
    client, calls, log_file = app_factory(auth_enabled=False)
    assert client.get("/").status_code == 200
    r = client.post("/chat/message", json={
        "message": "and ticket 1029?",
        "history": [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}],
    })
    assert r.status_code == 200
    body = r.json()
    assert body["answer"] == "Echo: and ticket 1029?"
    assert body["steps"] == [{"tool": "get_ticket", "input": {"ticket_id": 1029}, "ok": True}]
    assert calls[0]["history"][1]["content"] == "hello"
    entry = json.loads(log_file.read_text(encoding="utf-8").strip())
    assert entry["user"] == "dev@localhost" and entry["tools"] == ["get_ticket"]


def test_signed_in_session_reaches_chat(app_factory, monkeypatch):
    client, _, _ = app_factory()
    import web.auth

    class FakeMsal:
        def initiate_auth_code_flow(self, scopes, redirect_uri):
            return {"state": "abc", "auth_uri": "https://login.microsoftonline.com/x"}
        def acquire_token_by_auth_code_flow(self, flow, params):
            assert flow["state"] == "abc"
            return {"id_token_claims": {"name": "Ahmed", "preferred_username": "ahmed@mojogroup.com",
                                        "oid": "1", "tid": "tenant-1"}}

    monkeypatch.setattr(web.auth, "_msal_app", lambda: FakeMsal())
    monkeypatch.setattr(settings, "entra_tenant_id", "tenant-1")
    monkeypatch.setattr(settings, "allowed_email_domains", "mojogroup.com")
    assert client.get("/auth/login").headers["location"].startswith("https://login.microsoftonline.com")
    assert client.get("/auth/callback?code=x&state=abc").headers["location"] == "/"
    assert client.get("/chat/me").json()["email"] == "ahmed@mojogroup.com"
    assert client.post("/chat/message", json={"message": "hi"}).status_code == 200


def test_wrong_domain_is_refused(app_factory, monkeypatch):
    client, _, _ = app_factory()
    import web.auth

    class FakeMsal:
        def initiate_auth_code_flow(self, scopes, redirect_uri):
            return {"state": "abc", "auth_uri": "https://login.microsoftonline.com/x"}
        def acquire_token_by_auth_code_flow(self, flow, params):
            return {"id_token_claims": {"preferred_username": "x@gmail.com", "tid": "tenant-1"}}

    monkeypatch.setattr(web.auth, "_msal_app", lambda: FakeMsal())
    monkeypatch.setattr(settings, "entra_tenant_id", "tenant-1")
    monkeypatch.setattr(settings, "allowed_email_domains", "mojogroup.com")
    client.get("/auth/login")
    assert client.get("/auth/callback?code=x&state=abc").status_code == 403
    assert client.get("/chat/me").status_code == 401


def test_history_is_trimmed_and_sanitised(monkeypatch):
    monkeypatch.setattr(settings, "chat_history_messages", 2)
    h = [{"role": "user", "content": "1"}, {"role": "system", "content": "evil"},
         {"role": "assistant", "content": "2"}, {"role": "tool", "content": "x"},
         {"role": "user", "content": "3"}]
    assert _clean_history(h, 2) == [{"role": "assistant", "content": "2"}, {"role": "user", "content": "3"}]


def test_us_user_is_routed_to_us_freshdesk(app_factory, monkeypatch):
    """Region comes from the Microsoft 365 profile read at sign-in and reaches run_agent + audit log."""
    client, calls, log_file = app_factory()
    import web.auth

    class FakeMsal:
        def initiate_auth_code_flow(self, scopes, redirect_uri):
            return {"state": "abc", "auth_uri": "https://login.microsoftonline.com/x"}
        def acquire_token_by_auth_code_flow(self, flow, params):
            return {"access_token": "t", "id_token_claims": {
                "name": "Jane", "preferred_username": "jane@mojogroup.com", "oid": "2", "tid": "tenant-1"}}

    monkeypatch.setattr(web.auth, "_msal_app", lambda: FakeMsal())
    monkeypatch.setattr(web.auth, "_m365_profile", lambda token: {"usageLocation": "US", "country": None})
    monkeypatch.setattr(settings, "entra_tenant_id", "tenant-1")
    monkeypatch.setattr(settings, "allowed_email_domains", "mojogroup.com")
    client.get("/auth/login")
    client.get("/auth/callback?code=x&state=abc")
    assert client.get("/chat/me").json()["region"] == "US"
    assert client.post("/chat/message", json={"message": "latest ticket"}).status_code == 200
    assert calls[-1]["region"] == "US"
    assert json.loads(log_file.read_text(encoding="utf-8").strip().splitlines()[-1])["freshdesk"] == "US"


def test_local_dev_defaults_to_de(app_factory):
    client, calls, _ = app_factory(auth_enabled=False)
    assert client.get("/chat/me").json()["region"] == "DE"
    client.post("/chat/message", json={"message": "hi"})
    assert calls[-1]["region"] == "DE"
