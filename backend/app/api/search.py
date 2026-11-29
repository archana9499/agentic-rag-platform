from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field

router = APIRouter(prefix="/api", tags=["retrieval"])


class RetrievalOptions(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    top_k: int | None = Field(default=None, ge=1, le=100)
    document_ids: list[UUID] | None = Field(default=None, min_length=1, max_length=100)
    score_threshold: float | None = Field(default=None, ge=-1, le=1, allow_inf_nan=False)


class SearchQuery(RetrievalOptions):
    query: str = Field(min_length=1, max_length=2000)


class SearchHit(BaseModel):
    text: str
    score: float
    document_id: UUID
    filename: str
    page_number: int
    chunk_index: int
    char_start: int
    char_end: int
    sha256: str
    chunk_size: int
    chunk_overlap: int


class SearchResponse(BaseModel):
    results: list[SearchHit]
    configuration: dict
    retrieval_ms: float


@router.post("/search", response_model=SearchResponse)
def search(request: Request, body: SearchQuery):
    state = request.app.state
    minimum = state.settings.search_score_threshold
    if state.demo:
        return state.retrieval.search(
            body.query, min(body.top_k or 5, 5), state.demo.scope(request.state.demo_owner, body.document_ids), minimum,
        )
    return state.retrieval.search(
        body.query, body.top_k, body.document_ids, minimum if body.score_threshold is None else body.score_threshold,
    )
