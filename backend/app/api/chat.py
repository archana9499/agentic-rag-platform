from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from app.api.search import RetrievalOptions
from app.chat.application import PriorTurn, execute_application
from app.chat.llm import ChatError

router = APIRouter(prefix="/api", tags=["chat"])


class ChatRequest(RetrievalOptions):
    question: str = Field(min_length=1, max_length=2000)
    conversation_id: UUID | None = None
    history: list[PriorTurn] = Field(default_factory=list, max_length=4)


class Evidence(BaseModel):
    document_id: UUID
    filename: str
    page_number: int
    chunk_index: int
    char_start: int
    char_end: int
    score: float
    sha256: str
    chunk_size: int
    chunk_overlap: int
    citation_id: int | None
    excerpt: str | None = None


class Citation(Evidence):
    citation_id: int
    excerpt: str


class ChatResponse(BaseModel):
    api_version: Literal["1"]
    conversation_id: UUID | None
    status: Literal["answered", "insufficient_evidence"]
    answer: str
    citations: list[Citation]
    evidence: list[Evidence]
    model: str
    configuration: dict
    generation_configuration: dict
    retrieval_ms: float
    generation_ms: float
    total_ms: float
    token_usage: dict[str, int] | None = None
    estimated_cost_usd: float | None = None
    rewrite_ms: float = 0
    needs_clarification: bool = False
    grounding_rejected: bool = False
    outside_document_scope: bool = False
    request_id: str
    trace_id: str | None = None


@router.post("/chat", response_model=ChatResponse)
@router.post("/v1/chat", response_model=ChatResponse)
async def chat(request: Request, body: ChatRequest):
    state = request.app.state
    if state.demo:
        result, status = await state.demo.answer(request, "standard", body)
        if status >= 400:
            raise ChatError(status, "demo_provider", result["detail"])
    else:
        result, _ = await execute_application("standard", state, body)
    return result
