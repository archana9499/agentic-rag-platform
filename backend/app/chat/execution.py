from time import perf_counter

from anyio import to_thread

from app.agentic.service import PROMPT_VERSION
from app.chat.claims import CLAIMS_VERSION
from app.chat.prompts import VERSION, application_answer
from app.chat.llm import ChatError
from app.core.observability import token_counts
from app.retrieval.embeddings import EmbeddingError
from app.retrieval.service import RetrievalError
from app.retrieval.vectors import VectorError


async def execute(mode, settings, observability, standard, agent, body):
    started = perf_counter()
    with observability.request(
        mode, model=settings.llm_model,
        prompt_version=(CLAIMS_VERSION if application_answer.get() else
                        PROMPT_VERSION if mode == "agent" else VERSION),
        top_k=body.top_k or (min(settings.chat_top_k, 8) if mode == "agent" else settings.chat_top_k),
        threshold=settings.chat_score_threshold if body.score_threshold is None else body.score_threshold,
    ) as (request_id, trace_id, observation):
        try:
            if mode == "agent":
                result, status = await agent.ask(
                    body.question, body.document_ids, body.top_k, body.score_threshold, body.conversation_id,
                )
            else:
                result = await to_thread.run_sync(
                    standard.ask, body.question, body.top_k, body.document_ids,
                    body.score_threshold, body.conversation_id,
                )
                status = 200
        except (ChatError, RetrievalError, VectorError, EmbeddingError) as error:
            error.request_id, error.trace_id = request_id, trace_id
            observability.update(observation, error_code=getattr(error, "code", type(error).__name__))
            raise
        observability.update(observation, outcome=result["status"], http_status=status)
        metrics = {key: result[key] for key in ("retrieval_ms", "generation_ms", "tool_call_count")
                   if type(result.get(key)) in (int, float)}
        usage = token_counts(result.get("token_usage"))
        observability.update(
            observation, **metrics, **(usage or {}),
            citation_count=len(result.get("citations", [])),
            evidence_count=len(result.get("evidence", [])),
            document_filter_count=len(body.document_ids or []),
        )
        if result.get("error"):
            observability.update(observation, error_code=result["error"]["code"])
        return {
            **result, "request_id": request_id, "trace_id": trace_id,
            "total_ms": (perf_counter() - started) * 1000,
        }, status
