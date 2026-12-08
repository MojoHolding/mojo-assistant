"""
web/chat.py
The in-house chat: serves the page at "/" and a JSON endpoint the page calls.

Every question and answer is appended to CHAT_LOG_FILE (JSON lines) with who
asked it — useful for spotting wrong answers, and for audit since the
assistant reads live customer data.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import BaseModel, Field

from agent.agent_loop import run_agent
from config import settings
from web.auth import current_user, require_user

router = APIRouter(tags=["chat"])
log = logging.getLogger("mojo.chat")

STATIC = Path(__file__).resolve().parent.parent / "static"
_log_lock = threading.Lock()


class ChatMessage(BaseModel):
    role: str
    content: str


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=4000)
    history: list[ChatMessage] = Field(default_factory=list)


class ChatStep(BaseModel):
    tool: str
    input: dict
    ok: bool


class ChatReply(BaseModel):
    answer: str
    steps: list[ChatStep]
    seconds: float


def _audit(user: dict, question: str, answer: str, tools: list[str], seconds: float, error: str = "",
           guard_notes: list[str] | None = None) -> None:
    record = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "user": user.get("email"),
        "freshdesk": user.get("region"),
        "question": question,
        "answer": answer,
        "tools": tools,
        "seconds": round(seconds, 1),
    }
    if error:
        record["error"] = error
    if guard_notes:
        record["guard"] = guard_notes   # what the safety checks caught — review these first
    try:
        path = Path(settings.chat_log_file)
        path.parent.mkdir(parents=True, exist_ok=True)
        with _log_lock, path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError as e:   # logging must never break the chat
        log.warning("could not write chat log: %s", e)


@router.get("/", include_in_schema=False)
def chat_page(request: Request):
    if not current_user(request):
        return RedirectResponse("/auth/login")
    return FileResponse(STATIC / "chat.html", headers={"Cache-Control": "no-store"})


@router.get("/chat/me")
def me(user: dict = Depends(require_user)) -> dict:
    return {"name": user.get("name"), "email": user.get("email"), "region": user.get("region"),
            "auth_enabled": settings.auth_enabled}


@router.post("/chat/message", response_model=ChatReply)
def chat_message(body: ChatRequest, user: dict = Depends(require_user)) -> ChatReply:
    started = time.monotonic()
    try:
        result = run_agent(body.message, history=[m.model_dump() for m in body.history],
                           region=user.get("region"))
    except Exception as e:
        elapsed = time.monotonic() - started
        _audit(user, body.message, "", [], elapsed, error=str(e))
        log.exception("chat failed")
        raise HTTPException(502, "The assistant is not responding right now. "
                                 "Check that Ollama is running, then try again.")
    elapsed = time.monotonic() - started
    steps = [
        ChatStep(tool=c["tool"], input=c["input"] if isinstance(c["input"], dict) else {},
                 ok=not (isinstance(c["output"], dict) and "error" in c["output"]))
        for c in result.tool_calls
    ]
    answer = result.answer.strip() or "I couldn't produce an answer. Please rephrase the question."
    if result.stopped_early:
        answer += "\n\n_(Stopped after the maximum number of steps — the answer may be incomplete.)_"
    _audit(user, body.message, answer, [s.tool for s in steps], elapsed, guard_notes=result.guard_notes)
    return ChatReply(answer=answer, steps=steps, seconds=round(elapsed, 1))
