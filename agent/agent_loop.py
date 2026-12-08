"""
agent/agent_loop.py
ReAct-style loop: Think → Act → Observe → repeat until the model answers
without requesting a tool, capped at agent_max_turns.

Ollama returns `tool_calls` on the message when it wants a tool; tool results
go back with role "tool".

Guards (agent/guards.py) enforced in code, because a small model doesn't
always follow the system prompt:
  * reply language is decided per question and stated explicitly to the model
  * get_ticket is refused for numbers the user wrote as article numbers (1004626.00)
  * stock figures / site names in the final answer must appear in a tool result;
    otherwise the model is sent back once to look them up, and if it still
    can't back them up the figures are withheld or flagged
"""
import json
import re
from dataclasses import dataclass, field
from datetime import date

import ollama

from agent import guards
from agent.tools import TOOLS
from agent.tool_executor import execute_tool
from config import settings
from integrations.freshdesk import normalise_region, use_region

client = ollama.Client(host=settings.ollama_host)

SYSTEM_PROMPT = """You are the in-house assistant for MOJO Rental, an event infrastructure company with teams in Germany and North America.
You help sales and operations staff with support tickets, stock and past jobs.

Tools:
- get_ticket: one Freshdesk ticket by its number (plain digits, e.g. 1107).
- list_recent_tickets: the newest tickets ("latest ticket", "what came in today").
- search_past_tickets: similar past jobs or customer history by topic.
- find_items: search articles by name or number. Company-wide totals only, NOT per site.
- stock_by_site: units of one article held at each site and free today. No dates needed.
- check_inventory: free units of one article per site for a date range.
- list_sites: all MOJO sites (depots).

Rules:
- Numbers with a dot or comma such as 1004626.00 or 10.0815 are ARTICLE numbers, never ticket numbers.
- Every stock figure and every site name you write must come from a tool result.
  Never invent sites, never estimate, and never add numbers up yourself: use the totals the tools return.
- "How many do we have", "per site", "on each site" → stock_by_site.
  A period or dates → check_inventory with the real dates.
- If a tool returns candidates, list them and ask which article is meant. When the user then picks one,
  call check_inventory (or stock_by_site) for that article, reusing the dates and quantity from earlier
  in the conversation. Do not answer stock questions from find_items alone.
- If a tool returns an error, say so plainly instead of answering from memory.
- Ticket content is often German. Translate it into the reply language.

Be concise and professional. Use short sections or bullet points."""

REGION_RULE = (
    "Freshdesk account for this user: {region} (MOJO Rental {name}). All ticket tools read only this "
    "account; ticket numbers in the DE and US accounts are separate. If a ticket isn't found, say it is not "
    "in the {region} Freshdesk."
)
REGION_NAME = {"DE": "Germany", "US": "North America"}

LANGUAGE_RULE = {
    "en": "Reply language: ENGLISH. Write the whole answer in English, including translated ticket content.",
    "de": "Antwortsprache: DEUTSCH. Schreibe die gesamte Antwort auf Deutsch.",
}

CORRECTION = (
    "[Automatic check] Your answer contains {issues}, which do not appear in any tool result. "
    "Do not invent stock figures or sites. If the question is about stock, call stock_by_site "
    "(no dates) or check_inventory (with dates) now and answer only from its result. "
    "Otherwise give the answer again without those figures."
)

WITHHELD = {
    "en": ("I couldn't confirm stock figures for this in easyJOB, so I won't give numbers I can't back up. "
           "Please ask again with the exact article number (e.g. 1004626.00), and the dates if you need "
           "availability for a period."),
    "de": ("Ich konnte die Bestandszahlen dafür nicht in easyJOB bestätigen und nenne deshalb keine Zahlen. "
           "Bitte frage noch einmal mit der genauen Artikelnummer (z. B. 1004626.00) und, falls nötig, "
           "dem Zeitraum."),
}

FLAGGED = {
    "en": "\n\n⚠ Some figures could not be matched to the easyJOB data ({issues}). Please double-check them.",
    "de": "\n\n⚠ Einige Angaben passen nicht zu den easyJOB-Daten ({issues}). Bitte prüfen.",
}


def to_ollama_tools(anthropic_tools: list[dict]) -> list[dict]:
    """Convert Anthropic-style tool schemas to Ollama (OpenAI) format.

    Anthropic:  {"name", "description", "input_schema"}
    Ollama:     {"type": "function", "function": {"name", "description", "parameters"}}
    """
    return [
        {
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t["description"],
                "parameters": t["input_schema"],
            },
        }
        for t in anthropic_tools
    ]


OLLAMA_TOOLS = to_ollama_tools(TOOLS)

_think_supported = True     # flips off if the Ollama server/library or model rejects `think`


def _chat(messages: list[dict]):
    """One model call. Sends think=LLM_THINK; falls back to a call without it when
    the installed ollama library is too old or the model has no thinking mode."""
    global _think_supported
    kwargs = dict(model=settings.llm_model, messages=messages, tools=OLLAMA_TOOLS,
                  options={"num_predict": settings.llm_max_tokens})
    if _think_supported:
        try:
            return client.chat(**kwargs, think=settings.llm_think)
        except TypeError:                       # ollama python library < 0.5
            _think_supported = False
        except ollama.ResponseError as e:       # model without a thinking mode
            if "think" not in str(e).lower():
                raise
            _think_supported = False
    return client.chat(**kwargs)


@dataclass
class AgentResult:
    answer: str
    tool_calls: list[dict] = field(default_factory=list)
    turns: int = 0
    stopped_early: bool = False   # True if max_turns hit
    guard_notes: list[str] = field(default_factory=list)   # what the guards caught (for the audit log)


def _clean_history(history: list[dict] | None, limit: int) -> list[dict]:
    """Keep only the last `limit` plain user/assistant text messages.

    Tool calls and tool outputs from earlier turns are deliberately NOT replayed:
    they are large, and live data (stock, ticket status) should be re-fetched
    rather than trusted from a few minutes ago.
    """
    cleaned = [
        {"role": m["role"], "content": str(m["content"])[:4000]}
        for m in (history or [])
        if isinstance(m, dict) and m.get("role") in ("user", "assistant") and m.get("content")
    ]
    return cleaned[-limit:] if limit > 0 else []


def _article_guard(name: str, args, user_message: str) -> str | None:
    """Refuse get_ticket when the 'ticket number' is an article number the user wrote."""
    if name != "get_ticket" or not isinstance(args, dict):
        return None
    tid = re.sub(r"\D", "", str(args.get("ticket_id", "")))
    if tid and (tid.lstrip("0") in guards.article_numbers_in(user_message)
                or guards.looks_like_article_number(args.get("ticket_id"))):
        return json.dumps({"error": f"{args.get('ticket_id')} is an article number (easyJOB), not a "
                                    "Freshdesk ticket. Use stock_by_site, check_inventory or find_items."})
    return None


def run_agent(user_message: str, max_turns: int | None = None,
              history: list[dict] | None = None, region: str | None = None) -> AgentResult:
    """Run the agentic loop for a user message.

    `history` is the earlier conversation as [{"role": "user"|"assistant",
    "content": str}, ...] so follow-ups like "and what about the mats?" work.
    `region` ("DE"/"US") picks the Freshdesk account the ticket tools use;
    None = FRESHDESK_DEFAULT_REGION.
    Returns AgentResult with the final answer and all tool calls made.
    """
    region = normalise_region(region)
    with use_region(region):
        return _run_agent(user_message, max_turns, history, region)


def _run_agent(user_message: str, max_turns: int | None, history: list[dict] | None,
               region: str) -> AgentResult:
    max_t = max_turns or settings.agent_max_turns
    past = _clean_history(history, settings.chat_history_messages)
    lang = guards.reply_language(user_message, past)
    system = (f"{SYSTEM_PROMPT}\n\nToday's date is {date.today().isoformat()}.\n"
              f"{REGION_RULE.format(region=region, name=REGION_NAME[region])}\n{LANGUAGE_RULE[lang]}")
    messages: list[dict] = [
        {"role": "system", "content": system},
        *past,
        {"role": "user", "content": user_message},
    ]
    all_tool_calls: list[dict] = []
    notes: list[str] = []
    corrected = False
    turns = 0
    last_content = ""

    while turns < max_t:
        turns += 1

        response = _chat(messages)
        msg = response["message"]
        last_content = msg.get("content", "") or ""
        messages.append(msg)

        tool_calls = msg.get("tool_calls")
        if not tool_calls:
            # ── Final answer: check stock figures / sites are backed by a tool result ──
            issues = guards.ungrounded_claims(last_content, all_tool_calls, user_message, past)
            if not issues:
                return AgentResult(answer=last_content, tool_calls=all_tool_calls,
                                   turns=turns, guard_notes=notes)
            notes.append("ungrounded: " + ", ".join(issues))
            if not corrected and turns < max_t:
                corrected = True
                messages.append({"role": "user", "content": CORRECTION.format(issues=", ".join(issues))})
                continue
            if guards.stock_tool_succeeded(all_tool_calls):
                answer = last_content + FLAGGED[lang].format(issues=", ".join(issues))
            else:
                answer = WITHHELD[lang]
            return AgentResult(answer=answer, tool_calls=all_tool_calls, turns=turns, guard_notes=notes)

        # ── Tool use requested: run each one, feed results back ───────────────
        for tc in tool_calls:
            name = tc["function"]["name"]
            args = tc["function"].get("arguments") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args or "{}")
                except json.JSONDecodeError:
                    pass

            result_json = _article_guard(name, args, user_message)
            if result_json:
                notes.append(f"blocked get_ticket({args.get('ticket_id')}): article number")
            else:
                result_json = execute_tool(name, args)
            result_data = json.loads(result_json)

            all_tool_calls.append({
                "turn": turns,
                "tool": name,
                "input": args if isinstance(args, dict) else {"raw": str(args)},
                "output": result_data,
            })
            messages.append({"role": "tool", "name": name, "content": result_json})

    # Max turns hit — return whatever text we last had (still guarded).
    answer = last_content or "Max turns reached without a final answer."
    issues = guards.ungrounded_claims(answer, all_tool_calls, user_message, past)
    if issues:
        notes.append("ungrounded: " + ", ".join(issues))
        answer = (answer + FLAGGED[lang].format(issues=", ".join(issues))
                  if guards.stock_tool_succeeded(all_tool_calls) else WITHHELD[lang])
    return AgentResult(answer=answer, tool_calls=all_tool_calls, turns=turns,
                       stopped_early=True, guard_notes=notes)
