"""api/models.py — request/response schemas for /api/v1/ask."""
from pydantic import BaseModel, Field


class AskRequest(BaseModel):
    question: str = Field(..., min_length=1, description="Natural language question")
    max_turns: int | None = Field(None, description="Override the agent's default max reasoning turns")
    region: str | None = Field(None, description="Freshdesk account: DE or US (default FRESHDESK_DEFAULT_REGION)")


class ToolCallRecord(BaseModel):
    turn: int
    tool: str
    input: dict
    output: dict


class AskResponse(BaseModel):
    answer: str
    tool_calls: list[ToolCallRecord]
    turns: int
    stopped_early: bool
