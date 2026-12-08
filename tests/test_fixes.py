"""
tests/test_fixes.py
The safety guards and new tools, including replays of real failures from
logs/chat.jsonl (invented sites and stock figures, article numbers looked up
as tickets, German replies to English questions, no "latest ticket" lookup).
"""
import json

import httpx
import pytest

import agent.agent_loop as loop
import agent.tool_executor as te
from agent import guards
from integrations.freshdesk import FreshdeskClient, parse_ticket_id


# ── 1. Invented stock figures and sites ───────────────────────────────────────

FIND_ITEMS_OUT = {"items": [{"number": "1004626.00", "name": "Banner for Heras-fence", "owned_total": 1}],
                  "count": 1}
STOCK_OUT = {"article": {"number": "1004626.00", "owned_total": 3600},
             "sites": [{"site": "DE - Pyrbaum", "owned": 2800, "free_today": 2500},
                       {"site": "DE - Köln", "owned": 800, "free_today": 700}],
             "total_owned_all_sites": 3600, "total_free_today_all_sites": 3200}


def calls(tool, output):
    return [{"tool": tool, "input": {}, "output": output}]


def test_invented_sites_and_numbers_after_find_items_are_caught():
    # 2026-10-22 in the log: only find_items ran, the answer invented four cities.
    answer = ("For 2026-11-12 to 2026-11-14:\n* Site 1 (Munich): 120 units available\n"
              "* Site 2 (Berlin): 80 units available")
    issues = guards.ungrounded_claims(answer, calls("find_items", FIND_ITEMS_OUT),
                                      "looking for MOJO Barrier G1/G3")
    assert "number 120" in issues and "number 80" in issues


def test_fake_easyjob_style_site_is_caught():
    # 2026-10-19: "DE - Hannover: 0 units available" — Hannover isn't a MOJO site.
    answer = "* **DE - Pyrbaum**: 1 unit available\n* **DE - Hannover**: 1 unit available"
    out = {"sites": [{"site": "DE - Pyrbaum", "owned": 1, "free_today": 1}]}
    issues = guards.ungrounded_claims(answer, calls("stock_by_site", out))
    assert issues == ["site 'DE - Hannover'"]


def test_self_added_total_is_caught_but_tool_total_is_fine():
    assert "number 2900" in guards.ungrounded_claims("We have 2900 units in total.",
                                                     calls("stock_by_site", STOCK_OUT))
    good = ("Total 3600 units:\n* **DE - Pyrbaum**: 2800 units (2500 free today)\n"
            "* **DE - Köln**: 800 units (700 free today)")
    assert guards.ungrounded_claims(good, calls("stock_by_site", STOCK_OUT)) == []


def test_numbers_from_the_question_and_dates_are_allowed():
    answer = "You need 200 units from 12 to 14 November; DE - Pyrbaum has 2500 free."
    assert guards.ungrounded_claims(answer, calls("stock_by_site", STOCK_OUT),
                                    "We need 200 between 2026-11-12 and 2026-11-14") == []


def test_ticket_answers_without_stock_words_are_not_touched():
    answer = "Ticket #1107: Pending. Order form: 2 Strahlertische, 10 Akku-Strahler."
    assert guards.ungrounded_claims(answer, calls("get_ticket", {"ticket_id": 1107})) == []


# ── 2. Article numbers are not ticket numbers ─────────────────────────────────

def test_parse_ticket_id_refuses_article_numbers():
    for bad in ("1004626.00", "10.0815", "#1015002,00", 1015002.0):
        with pytest.raises(ValueError, match="article number"):
            parse_ticket_id(bad)
    assert parse_ticket_id("#1107") == 1107


def test_agent_blocks_get_ticket_for_an_article_number_the_user_typed():
    # 2026-10-19: "find me details for 1015002.00" → model called get_ticket(1015002).
    blocked = loop._article_guard("get_ticket", {"ticket_id": 1015002}, "find me details for 1015002.00")
    assert "article number" in json.loads(blocked)["error"]
    assert loop._article_guard("get_ticket", {"ticket_id": 1107}, "details for ticket 1107") is None


# ── 3. Reply language ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("message,history,expected", [
    ("What's the status of ticket #1029?", [], "en"),
    ("Wie viele Bauzäune haben wir im November frei?", [], "de"),
    ("give details in english", [], "en"),
    ("they are still in german aso ticket id is 1107", [], "en"),   # a complaint, not a request
    ("Bitte auf Deutsch", [{"role": "user", "content": "status of ticket 1107"}], "de"),
    ("1107", [{"role": "user", "content": "give details in english"}], "en"),
    ("1107", [], "en"),
])
def test_reply_language(message, history, expected):
    assert guards.reply_language(message, history) == expected


# ── 4. New tools ──────────────────────────────────────────────────────────────

def test_stock_by_site_on_demo_data():
    r = te.stock_by_site("MB-200")
    assert r["sites"][0]["site"] == "DE - Demo" and r["sites"][0]["owned"] == 450
    assert r["total_owned_all_sites"] == 450 and "free_today" in r["sites"][0]


def test_stock_by_site_ambiguous_returns_candidates():
    assert "candidates" in te.stock_by_site("e")


def test_list_sites_on_demo_data():
    assert te.list_sites()["sites"] == ["DE - Demo"]


def test_find_items_says_it_has_no_per_site_numbers():
    assert "stock_by_site" in te.find_items("barrier")["note"]


def test_list_recent_tickets(monkeypatch):
    tickets = [{"id": 1107, "subject": "Anfrage", "status": 3, "priority": 1,
                "requester": {"name": "Bernd"}, "created_at": "2026-10-19T11:31:21Z"},
               {"id": 1106, "subject": "Zaun", "status": 2, "priority": 2, "requester": {},
                "created_at": "2026-10-18T09:00:00Z"}]

    def handler(req):
        assert req.url.params["order_by"] == "created_at" and req.url.params["order_type"] == "desc"
        return httpx.Response(200, json=tickets)

    client = FreshdeskClient(domain="x.freshdesk.com", api_key="k", transport=httpx.MockTransport(handler))
    monkeypatch.setattr(te, "_freshdesk", lambda: client)
    r = te.list_recent_tickets(limit=1)
    assert r["tickets"] == [{"ticket_id": 1107, "subject": "Anfrage", "status": "Pending", "priority": "Low",
                             "requester": "Bernd", "created_at": "2026-10-19T11:31:21Z", "updated_at": None}]
    assert [t["ticket_id"] for t in te.list_recent_tickets(status="open")["tickets"]] == [1106]


def test_tools_without_arguments_work_through_the_dispatcher():
    assert json.loads(te.execute_tool("list_sites", None))["count"] == 1


# ── The agent loop with a scripted model ──────────────────────────────────────

class ScriptedModel:
    def __init__(self, *replies):
        self.replies, self.seen = list(replies), []

    def chat(self, model, messages, tools, options, think=None):
        self.seen.append([m if isinstance(m, dict) else dict(m) for m in messages])
        return {"message": self.replies.pop(0)}


def say(text):
    return {"role": "assistant", "content": text}


def call(name, **args):
    return {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": name, "arguments": args}}]}


def test_invented_answer_is_sent_back_and_corrected(monkeypatch):
    model = ScriptedModel(
        call("find_items", query="barrier"),
        say("DE - Hannover has 700 units available."),         # invented
        call("stock_by_site", item="MB-200"),
        say("DE - Demo holds 450 units."),                      # from the tool
    )
    monkeypatch.setattr(loop, "client", model)
    r = loop.run_agent("How many crowd barriers do we have on each site?")
    assert r.answer == "DE - Demo holds 450 units."
    assert [c["tool"] for c in r.tool_calls] == ["find_items", "stock_by_site"]
    assert "[Automatic check]" in model.seen[2][-1]["content"]
    assert r.guard_notes and "Hannover" in r.guard_notes[0]


def test_answer_is_withheld_if_the_model_keeps_inventing(monkeypatch):
    model = ScriptedModel(say("Munich: 120 units available."), say("Munich: 120 units free."))
    monkeypatch.setattr(loop, "client", model)
    r = loop.run_agent("How many barriers are free in Germany?")
    assert "120" not in r.answer and "couldn't confirm" in r.answer


def test_language_rule_is_in_the_system_prompt(monkeypatch):
    model = ScriptedModel(say("Ticket 1029 is pending."))
    monkeypatch.setattr(loop, "client", model)
    loop.run_agent("What's the status of ticket #1029?")
    assert "Reply language: ENGLISH" in model.seen[0][0]["content"]


# ── Thinking mode (LLM_THINK) ─────────────────────────────────────────────────

def test_think_flag_is_sent(monkeypatch):
    seen = {}

    class Model:
        def chat(self, **kw):
            seen.update(kw)
            return {"message": say("ok")}

    monkeypatch.setattr(loop, "client", Model())
    monkeypatch.setattr(loop, "_think_supported", True)
    loop.run_agent("hi")
    assert seen["think"] is False


def test_model_without_thinking_falls_back(monkeypatch):
    import ollama
    calls = []

    class Model:
        def chat(self, **kw):
            calls.append("think" in kw)
            if "think" in kw:
                raise ollama.ResponseError('"llama3.2:3b" does not support thinking')
            return {"message": say("ok")}

    monkeypatch.setattr(loop, "client", Model())
    monkeypatch.setattr(loop, "_think_supported", True)
    assert loop.run_agent("hi").answer == "ok"
    loop.run_agent("again")
    assert calls == [True, False, False]      # tried once, then stopped sending it
