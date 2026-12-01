from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field

from app.api.chat import ChatRequest, ChatResponse
from app.chat.application import execute_application
from app.chat.llm import ChatError

router = APIRouter(prefix="/api/v1/agent", tags=["agent"])


class AgentCitation(BaseModel):
    citation_id: int
    source_id: str
    document_id: UUID
    filename: str
    page_number: int
    chunk_index: int | None
    char_start: int
    char_end: int
    excerpt: str
    truncated: bool
    score: float | None


class ToolCall(BaseModel):
    name: str
    status: Literal["ok", "failed", "timeout"]
    latency_ms: float
    top_k: int | None = None
    evidence_count: int | None = None


class AgentError(BaseModel):
    code: str
    detail: str


class AgentResponse(BaseModel):
    api_version: Literal["1"]
    conversation_id: UUID | None
    status: Literal["answered", "insufficient_evidence", "failed"]
    answer: str | None
    citations: list[AgentCitation]
    tools: list[ToolCall]
    tool_call_count: int
    model: str
    prompt_version: str
    configuration: dict
    retrieval_ms: float
    generation_ms: float
    total_ms: float
    error: AgentError | None
    request_id: str
    trace_id: str | None = None
    token_usage: dict[str, int] | None = None
    estimated_cost_usd: float | None = None
    rewrite_ms: float = 0
    needs_clarification: bool = False
    grounding_rejected: bool = False
    outside_document_scope: bool = False
    evidence: list[AgentCitation] = Field(default_factory=list)
    ranked_evidence: list[dict] = Field(default_factory=list)
    initial_search_evidence: list[dict] = Field(default_factory=list)


class AgentRequest(ChatRequest):
    top_k: int | None = Field(default=None, ge=1, le=8)


@router.post("/chat", response_model=AgentResponse)
async def agent_chat(request: Request, response: Response, body: AgentRequest):
    state = request.app.state
    if state.demo:
        payload, status = await state.demo.answer(request, "agent", body)
        if status >= 400:
            raise ChatError(status, "demo_provider", payload["detail"])
    else:
        payload, status = await execute_application("agent", state, body)
    response.status_code = status
    return payload


@router.post("/compare")
async def demo_compare(request: Request, body: ChatRequest):
    demo = request.app.state.demo
    if not demo:
        raise ChatError(404, "not_found", "This comparison endpoint is for the public demo.")
    if body.history or body.conversation_id:
        raise ChatError(422, "standalone_only", "Comparison uses a standalone question.")
    outcomes = await demo.workflows(request, ("standard", "agent"), body)
    return {mode: ({"answer": (ChatResponse if mode == "standard" else AgentResponse).model_validate(result)}
                   if status < 400 else {"error": result["detail"]})
            for mode, (result, status) in outcomes.items()}
