import json
import logging
from contextlib import asynccontextmanager
from contextvars import ContextVar
from time import perf_counter
from uuid import UUID

import httpx
from agents.mcp import MCPServerStreamableHttp
from anyio import fail_after
from mcp.types import CallToolResult, TextContent

from app.agentic.tools import DocumentList, SearchResult, Source
from app.chat.claims import evidence_spans, offered_spans
from app.chat.prompts import application_answer
from app.core.config import Settings
from app.core.observability import Observability, span, traced

logger = logging.getLogger("uvicorn.error.aurora.mcp")

TOOL_OUTPUTS = {
    "search_documents": SearchResult,
    "get_source_chunk": Source,
    "list_documents": DocumentList,
    "get_document_page": Source,
}

# Optional local observation sink. Production requests leave it unset.
evaluation_events = ContextVar("evaluation_mcp_events", default=None)


def evidence_coordinates(source):
    return {key: source.get(key) for key in (
        "source_id", "document_id", "page_number", "chunk_index",
        "char_start", "char_end", "citation_id",
    )}


def tool_result(data: dict, *, error: bool = False) -> CallToolResult:
    return CallToolResult(
        structuredContent=data,
        content=[TextContent(type="text", text=json.dumps(data, ensure_ascii=False))],
        isError=error,
    )


class DocumentConnection(MCPServerStreamableHttp):
    def __init__(self, app, settings: Settings, scope: frozenset[UUID] | None):
        def client_factory(**options):
            return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), **options)

        super().__init__(
            {
                "url": "http://localhost:8765/mcp",
                "httpx_client_factory": client_factory,
                "terminate_on_close": False,
            },
            name="private_document_tools",
            cache_tools_list=True,
            use_structured_content=True,
            client_session_timeout_seconds=settings.agent_tool_timeout_seconds + 1,
            max_retry_attempts=1,
            retry_backoff_seconds_base=0.25,
        )
        self.settings = settings
        self.scope = scope
        self.calls: list[dict] = []
        self.evidence: dict[int, dict] = {}
        self.identifiers: dict[tuple, int] = {}
        self.evidence_bytes = 0
        self.limit_reached = False
        self.retrieval_ms = 0.0
        self.ranked_evidence = {}
        self.initial_search_evidence = None

    @traced("context.assembly")
    def register(self, source: Source) -> dict | None:
        data = source.model_dump(mode="json")
        if self.scope is not None and source.document_id not in self.scope:
            raise ValueError("Out-of-scope tool response")
        if source.char_end - source.char_start != len(source.text):
            raise ValueError("Invalid source offsets")
        if not source.text.strip():
            return data
        identity = (source.source_id, source.char_start, source.char_end, source.text)
        number = self.identifiers.get(identity)
        number = number if number is not None else len(self.evidence) + 1
        registered = {
            **{key: value for key, value in data.items() if key != "text"},
            "citation_id": number, "excerpt": source.text,
        }
        if application_answer.get():
            spans = evidence_spans(registered)
            if not spans:
                return None
            outbound = {key: value for key, value in registered.items() if key != "excerpt"}
            outbound["spans"] = offered_spans(spans)
        else:
            outbound = {**data, "citation_id": number}
        if identity not in self.identifiers:
            budget_data = outbound if application_answer.get() else data
            cost = len(json.dumps(budget_data, ensure_ascii=False).encode())
            if self.evidence_bytes + cost > self.settings.chat_context_tokens:
                return None
            self.identifiers[identity] = number
            self.evidence_bytes += cost
            self.evidence[number] = registered
        return outbound

    async def call_tool(self, tool_name, arguments, meta=None):
        with span("mcp.tool", tool=tool_name if tool_name in TOOL_OUTPUTS else "unknown") as observation:
            events = evaluation_events.get()
            event = None
            if events is not None:
                event = {
                    "order": len(events) + 1,
                    "tool": tool_name if tool_name in TOOL_OUTPUTS else "unknown",
                    "status": "interrupted",
                }
                events.append(event)
            started = perf_counter()
            try:
                result = await self._call(tool_name, arguments, meta, event)
                if event is not None:
                    event.setdefault("retrieved", [])
                    event.setdefault("offered", [])
                    event["status"] = event.get("outcome", "failed" if result.isError else "ok")
            finally:
                if event is not None:
                    event["duration_ms"] = (perf_counter() - started) * 1000
            Observability.update(observation, outcome="error" if result.isError else "ok")
            return result

    async def _call(self, tool_name, arguments, meta, event=None):
        if tool_name not in TOOL_OUTPUTS:
            return tool_result({"error": "Unknown document tool."}, error=True)
        if len(self.calls) >= self.settings.agent_max_tool_calls:
            self.limit_reached = True
            if event is not None:
                event["outcome"] = "tool_limit"
            return tool_result({"error": "Tool call limit reached."}, error=True)
        record = {"name": tool_name, "status": "failed", "latency_ms": 0.0}
        self.calls.append(record)
        started = perf_counter()
        try:
            with fail_after(self.settings.agent_tool_timeout_seconds):
                result = await super().call_tool(tool_name, arguments, meta)
            if result.isError:
                if self.settings.public_demo:
                    logger.warning("Demo MCP tool failed tool=%s reason=tool_error", tool_name)
                return tool_result({"error": "Tool could not complete the request."}, error=True)
            parsed = TOOL_OUTPUTS[tool_name].model_validate(result.structuredContent)
            if isinstance(parsed, SearchResult):
                self.retrieval_ms += parsed.retrieval_ms
                record["top_k"] = parsed.top_k
                # Check the full batch before adding any entry to the citation ledger.
                for source in parsed.sources:
                    if (self.scope is not None and source.document_id not in self.scope
                            or source.char_end - source.char_start != len(source.text)):
                        raise ValueError("Invalid source response")
                data = {"sources": [item for source in parsed.sources if (item := self.register(source)) is not None]}
                if event is not None:
                    event["retrieved"] = [evidence_coordinates(source.model_dump(mode="json"))
                                          for source in parsed.sources]
                    event["offered"] = [evidence_coordinates(item) for item in data["sources"]
                                        if item.get("citation_id")]
                for item in parsed.sources:
                    self.ranked_evidence.setdefault(item.source_id, item.model_dump(mode="json"))
                if self.initial_search_evidence is None:
                    self.initial_search_evidence = [item.model_dump(mode="json") for item in parsed.sources]
            elif isinstance(parsed, Source):
                source = self.register(parsed)
                if event is not None:
                    event["retrieved"] = [evidence_coordinates(parsed.model_dump(mode="json"))]
                    event["offered"] = ([evidence_coordinates(source)]
                                        if source and source.get("citation_id") else [])
                data = source if source is not None else {"note": "Evidence output limit reached."}
            else:
                if self.scope is not None and any(item.document_id not in self.scope for item in parsed.documents):
                    raise ValueError("Out-of-scope document list")
                data = parsed.model_dump(mode="json")
            output = tool_result(data)
            if isinstance(parsed, SearchResult):
                record["evidence_count"] = len(data["sources"])
            elif isinstance(parsed, Source):
                record["evidence_count"] = int(source is not None and source.get("citation_id") is not None)
            record["status"] = "ok"
            return output
        except TimeoutError:
            record["status"] = "timeout"
            if self.settings.public_demo:
                logger.warning("agent_tool_timeout tool=%s deadline_s=%.2f elapsed_ms=%.0f",
                               tool_name, self.settings.agent_tool_timeout_seconds,
                               (perf_counter() - started) * 1000)
            if event is not None:
                event["outcome"] = "timeout"
            return tool_result({"error": "Document tool timed out."}, error=True)
        except Exception:
            if self.settings.public_demo:
                logger.warning("Demo MCP tool failed tool=%s reason=invalid_or_unavailable", tool_name)
            return tool_result({"error": "Document tool returned an invalid or unavailable response."}, error=True)
        finally:
            record["latency_ms"] = (perf_counter() - started) * 1000


@asynccontextmanager
async def connect_documents(server, settings: Settings, scope: frozenset[UUID] | None):
    app = server.streamable_http_app()
    async with server.session_manager.run():
        async with DocumentConnection(app, settings, scope) as connection:
            yield connection
