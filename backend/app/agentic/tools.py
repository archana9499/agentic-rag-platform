import logging
from typing import Annotated, Literal
from uuid import UUID

from anyio import to_thread
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from pydantic import BaseModel, ConfigDict, Field

from app.documents.store import DocumentStore
from app.retrieval.embeddings import EmbeddingError
from app.retrieval.service import RetrievalError, RetrievalService
from app.retrieval.vectors import VectorError

Page = Annotated[int, Field(strict=True, ge=1, le=1_000_000)]
ChunkIndex = Annotated[int, Field(strict=True, ge=0, le=2**31 - 1)]
SearchLimit = Annotated[int, Field(strict=True, ge=1, le=8)]
CHUNK_LIMIT = 8000
logger = logging.getLogger("uvicorn.error.aurora.agent_tools")


class StrictDocumentMCP(FastMCP):
    async def list_tools(self):
        tools = await super().list_tools()
        for tool in tools:
            tool.inputSchema = {**tool.inputSchema, "additionalProperties": False}
        return tools

    async def call_tool(self, name, arguments):
        tools = await self.list_tools()
        tool = next((item for item in tools if item.name == name), None)
        if tool is None or arguments.keys() - tool.inputSchema["properties"].keys():
            raise ToolError("Invalid document tool or unexpected arguments.")
        return await super().call_tool(name, arguments)


class ToolData(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Source(ToolData):
    source_id: str
    text: str = Field(max_length=CHUNK_LIMIT)
    document_id: UUID
    filename: str = Field(max_length=255)
    page_number: Page
    chunk_index: ChunkIndex | None = None
    char_start: int = Field(ge=0)
    char_end: int = Field(ge=0)
    truncated: bool = False
    score: float | None = Field(default=None, allow_inf_nan=False)


class SearchResult(ToolData):
    sources: list[Source] = Field(max_length=8)
    retrieval_ms: float = Field(ge=0, allow_inf_nan=False)
    top_k: SearchLimit


class DocumentItem(ToolData):
    document_id: UUID
    filename: str = Field(max_length=255)
    page_count: int = Field(ge=1)
    indexing_status: Literal["pending", "indexing", "indexed", "failed"]


class DocumentList(ToolData):
    documents: list[DocumentItem] = Field(max_length=50)


def make_source(row: dict) -> Source:
    identity = f"{row['document_id']}:{row['page_number']}:{row['chunk_index']}"
    return Source.model_validate({"source_id": identity, **row})


def make_server(
    store: DocumentStore, retrieval: RetrievalService, scope: frozenset[UUID] | None,
    top_k: int, threshold: float, *, scoped_search_only: bool = False,
) -> FastMCP:
    server = StrictDocumentMCP("Document intelligence", stateless_http=True, json_response=True)
    search_cap = top_k

    def require_document(document_id: UUID) -> None:
        if scope is not None and document_id not in scope:
            raise ToolError("Source not available in this document scope.")

    async def search_documents(
        query: Annotated[str, Field(strict=True, min_length=1, max_length=2000)],
        top_k: SearchLimit = top_k,
        document_ids: Annotated[list[UUID], Field(min_length=1, max_length=100)] | None = None,
    ) -> SearchResult:
        """Search indexed documents and return ranked excerpts with source coordinates."""
        query = query.strip()
        if not query:
            raise ToolError("A search query is required.")
        top_k = min(top_k, search_cap)
        if document_ids is not None:
            for document_id in document_ids:
                require_document(document_id)
        allowed = document_ids if document_ids is not None else sorted(scope) if scope is not None else None
        try:
            result = await to_thread.run_sync(
                retrieval.search, query, top_k, allowed, threshold, abandon_on_cancel=True,
            )
        except (EmbeddingError, RetrievalError, VectorError) as exc:
            if scoped_search_only:
                logger.warning("agent_search_failed exception=%s", type(exc).__name__)
            raise ToolError("Document search could not complete. Try a shorter query or another tool.") from None
        sources = []
        for hit in result["results"][:top_k]:
            if scope is not None and UUID(hit["document_id"]) not in scope:
                continue
            text = hit["text"][:1600]
            sources.append(make_source({
                **{field: hit[field] for field in (
                    "document_id", "filename", "page_number", "chunk_index", "char_start", "score",
                )},
                "text": text, "char_end": hit["char_start"] + len(text),
                "truncated": len(text) < len(hit["text"]),
            }))
        return SearchResult(sources=sources, retrieval_ms=result["retrieval_ms"], top_k=top_k)

    if scoped_search_only:
        @server.tool(name="search_documents")
        async def search_workspace(
            query: Annotated[str, Field(strict=True, min_length=1, max_length=2000)],
        ) -> SearchResult:
            """Search the selected workspace documents for evidence relevant to the question."""
            return await search_documents(query)

        return server

    server.tool()(search_documents)

    @server.tool()
    async def get_source_chunk(document_id: UUID, page_number: Page, chunk_index: ChunkIndex) -> Source:
        """Fetch an exact stored chunk by document UUID, physical page, and zero-based chunk index."""
        require_document(document_id)
        row = await to_thread.run_sync(
            store.source_chunk, document_id, page_number, chunk_index, CHUNK_LIMIT, abandon_on_cancel=True,
        )
        if row is None:
            raise ToolError("Source not available in this document scope.")
        if len(row["text"]) > CHUNK_LIMIT:
            raise ToolError("This chunk exceeds the tool output limit. Use a page excerpt instead.")
        return make_source(row)

    @server.tool()
    async def list_documents(
        limit: Annotated[int, Field(strict=True, ge=1, le=50)] = 20,
    ) -> DocumentList:
        """List available document UUIDs, filenames, page counts, and index states."""
        rows = await to_thread.run_sync(store.scoped_list, scope, limit, abandon_on_cancel=True)
        return DocumentList(documents=[DocumentItem.model_validate(row) for row in rows])

    @server.tool()
    async def get_document_page(
        document_id: UUID, page_number: Page,
        max_chars: Annotated[int, Field(strict=True, ge=1, le=4000)] = 2000,
    ) -> Source:
        """Read the beginning of a page's extracted text with offsets. Textless pages return empty text."""
        require_document(document_id)
        row = await to_thread.run_sync(
            store.page_excerpt, document_id, page_number, max_chars, abandon_on_cancel=True,
        )
        if row is None:
            raise ToolError("Source not available in this document scope.")
        return make_source(row)

    return server
