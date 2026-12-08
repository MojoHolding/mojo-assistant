"""
api/routes.py
JSON API for scripts, Postman and n8n (the browser chat uses web/chat.py).

    POST /api/v1/ask              natural-language question → answer + tool-call trace
    GET  /api/v1/health/sources   are inventory and Freshdesk reachable?
"""
from fastapi import APIRouter, HTTPException

from agent.agent_loop import run_agent
from api.models import AskRequest, AskResponse, ToolCallRecord
from config import settings

router = APIRouter()


@router.post("/ask", response_model=AskResponse)
def ask(payload: AskRequest) -> AskResponse:
    """Run a question through the agent; returns the answer plus every tool call it made."""
    try:
        result = run_agent(payload.question, max_turns=payload.max_turns, region=payload.region)
    except Exception as e:
        # Most common cause: Ollama isn't running, or the model isn't pulled.
        raise HTTPException(status_code=502, detail=f"Agent run failed: {e}")

    return AskResponse(
        answer=result.answer,
        tool_calls=[ToolCallRecord(**tc) for tc in result.tool_calls],
        turns=result.turns,
        stopped_early=result.stopped_early,
    )


@router.get("/health/sources")
def health_sources() -> dict:
    """Which backends are active and whether they answer. Read-only, no LLM."""
    from integrations.freshdesk import REGIONS, configured_regions, get_freshdesk
    out = {"inventory": {"source": settings.inventory_source}, "tickets": {"source": "freshdesk"}}
    if settings.inventory_source.lower() == "easyjob":
        try:
            from integrations.easyjob import get_easyjob
            out["inventory"].update(get_easyjob().ping())
        except Exception as e:
            out["inventory"].update({"ok": False, "error": str(e)})
    configured = configured_regions()
    for region in REGIONS:
        if region not in configured:
            out["tickets"][region] = {"configured": False}
            continue
        try:
            get_freshdesk(region).me()
            out["tickets"][region] = {"configured": True, "ok": True}
        except Exception as e:
            out["tickets"][region] = {"configured": True, "ok": False, "error": str(e)}
    out["tickets"]["ok"] = bool(configured) and all(out["tickets"][r].get("ok") for r in configured)
    return out
