"""Application chat orchestration. Historical runners call execute directly."""
import json
import logging
import re
from time import perf_counter
from uuid import uuid4

from anyio import to_thread
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.chat.execution import execute
from app.chat.llm import ChatError, Generation
from app.chat.prompts import application_answer
from app.chat.service import INSUFFICIENT
from app.core.luna import Allowance, MODEL, active_allowance


class PriorTurn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=1000)
    answer: str = Field(min_length=1, max_length=1200)


class Rewrite(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    query: str | None = Field(min_length=1, max_length=2000)


# Standard text rates per million tokens, reviewed 2026-11-29.
# https://developers.openai.com/api/docs/models/gpt-4.1-mini
PRICING = {model: (0.40, 0.10, 1.60) for model in ("gpt-4.1-mini", "gpt-4.1-mini-2025-04-14")}

PERSONAL = re.compile(
    r"^(?:my favou?rite\b|(?:what|which) (?:is|was) my (?:favou?rite|name|birthday|age)\b|"
    r"remember (?:that |this: )?my\b)", re.I,
)
REFERENCE = re.compile(
    r"\b(?:is|are|was|were|does|do|did|can|could|would|should)\s+(?:it|they|this|that|these|those)\b|"
    r"\b(?:causes?|treats?|diagnoses?|affects?|explain|describe)\s+(?:it|them|that)\b|"
    r"^(?:and\b|(?:explain|describe|expand on)\s+the\s+(?:first|second|last|previous)\b)", re.I,
)
COUNTED_REFERENT = re.compile(
    r"how many (?P<subject>[a-z][a-z'-]*(?: [a-z][a-z'-]*){0,5}) "
    r"(?:are|were) (?P<location>(?:in|on|at|within|inside) [a-z][a-z'-]*(?: [a-z][a-z'-]*){0,7})\?",
    re.I,
)
PLURAL_FOLLOW_UP = re.compile(
    r"(?P<prefix>(?:when|where|how|why) (?:are|were|do|did|can|could|should|will)) "
    r"they (?P<rest>[\w][^?!\n]*)\?", re.I,
)


def recover_explicit_referent(question: str, latest: PriorTurn) -> str | None:
    """Recover a single counted referent confirmed by the latest question and answer."""
    follow_up = PLURAL_FOLLOW_UP.fullmatch(question)
    antecedent = COUNTED_REFERENT.fullmatch(latest.question)
    if not follow_up or not antecedent:
        return None
    referent = f"{antecedent['subject']} {antecedent['location']}"
    if re.search(r"\b(?:and|or|versus|than)\b", referent, re.I):
        return None
    answer = " ".join(latest.answer.casefold().split())
    # The answer may name the location before the subject (for example, "The boiler has three valves").
    location_name = antecedent["location"].split(" ", 1)[1]
    if not all(re.search(r"\b" + re.escape(term.casefold()) + r"\b", answer)
               for term in (antecedent["subject"], location_name)):
        return None
    resolved = f"{follow_up['prefix']} the {referent} {follow_up['rest']}?"
    return resolved if len(resolved) <= 2000 else None


def usage_metrics(calls: list[Generation]) -> tuple[dict | None, float | None]:
    if not calls or any(not call.usage_complete or call.token_usage is None for call in calls):
        return None, None
    totals = {"input_tokens": 0, "output_tokens": 0}
    costs = []
    for call in calls:
        data = call.token_usage
        incoming, outgoing = data.get("input_tokens"), data.get("output_tokens")
        cached = data.get("cached_input_tokens")
        if any(type(value) is not int or value < 0 for value in (incoming, outgoing)):
            return None, None
        totals["input_tokens"] += incoming
        totals["output_tokens"] += outgoing
        prices = PRICING.get(call.model)
        if prices and type(cached) is int and 0 <= cached <= incoming:
            regular, cache_read, output = prices
            costs.append(((incoming - cached) * regular + cached * cache_read + outgoing * output) / 1_000_000)
    return totals, round(sum(costs), 10) if len(costs) == len(calls) else None


GAP = "Evidence gap: The selected documents do not support the rest of the question."
GROUNDING_ABSTENTION = (
    "I couldn’t verify a citation for every claim in the answer. "
    "Try asking about one specific point in the selected documents."
)
CITATION_MARKER = r"\[[1-9][0-9]{0,2}\]"
MARKER = re.compile(CITATION_MARKER)
POST_PUNCTUATION_MARKERS = re.compile(rf"([.!?;])[ \t]+({CITATION_MARKER}(?:[ \t]*{CITATION_MARKER})*)")
CLAUSE_BOUNDARY = re.compile(r"(?<=;)\s+|(?<=[.!?])(?<!\b(?i:e\.g\.|i\.e\.))\s+(?=[*_“\"‘']*[A-Z])")
grounding_logger = logging.getLogger("uvicorn.error.aurora.grounding")
EXTERNAL = re.compile(
    r"\b(?:beyond (?:the )?(?:retrieved|provided|available) evidence|"
    r"from (?:general|medical|outside) knowledge|outside the (?:documents|evidence)|"
    r"(?:not|isn't|aren't) (?:covered|supported|mentioned|documented))\b", re.I,
)


def grounding_failure(answer: str, citations: list[dict]) -> str | None:
    lines = [line.strip() for line in answer.splitlines() if line.strip()]
    partial = bool(lines and lines[-1] == GAP)
    sources = {citation["citation_id"]: citation["excerpt"] for citation in citations}
    for index, line in enumerate(lines):
        if line == GAP and index == len(lines) - 1:
            continue
        if line.startswith("Evidence gap:"):
            return "invalid_evidence_gap"
        if EXTERNAL.search(line):
            return "external_knowledge_disclaimer"
        if re.fullmatch(r"#{1,6} [^.!?\[\]]{1,80}", line):
            continue
        content = re.sub(r"^(?:[-+*]|\d+\.)\s+", "", line)
        # Bind post-punctuation markers to the preceding claim before finding clause boundaries.
        content = POST_PUNCTUATION_MARKERS.sub(r" \2\1", content)
        for clause in CLAUSE_BOUNDARY.split(content):
            markers = list(MARKER.finditer(clause))
            claim = " ".join(MARKER.sub("", clause).split()).strip(" *_\"“”.'!?")
            if not claim or not markers or clause[markers[-1].end():].strip(" \t.!?;\"'”’*_"):
                return "missing_claim_citation"
            ids = [int(marker[0][1:-1]) for marker in markers]
            if any(number not in sources for number in ids):
                return "citation_not_mapped"
            if partial and not any(claim in " ".join(sources[number].split()) for number in ids):
                return "partial_excerpt_mismatch"
    return None


async def execute_application(mode, state, body):
    if state.settings.llm_model != MODEL:
        return await _execute_application(mode, state, body)
    if state.settings.public_demo and active_allowance.get() is None:
        raise ChatError(503, "demo_gate", "No provider allowance was reserved.")
    allowance = active_allowance.get() or Allowance(
        state.settings.agent_max_turns if mode == "agent" else 1, int(bool(body.history)),
    )
    token = active_allowance.set(allowance)
    try:
        result, status = await _execute_application(mode, state, body)
        result["estimated_cost_usd"] = allowance.cost / 1_000_000_000 if allowance.cost and result["provider_used"] else None
        return result, status
    finally:
        active_allowance.reset(token)


async def _execute_application(mode, state, body):
    started = perf_counter()
    calls = []
    query = body.question
    personal = bool(PERSONAL.search(query))
    contextual = bool(REFERENCE.search(query))
    if body.history and body.conversation_id is None:
        raise ChatError(422, "conversation_required", "Conversation history requires a conversation ID.")
    deleted_scope = mode == "agent" and body.document_ids is not None and not (
        await to_thread.run_sync(state.documents.store.scoped_list, frozenset(body.document_ids), 1)
    )
    if body.history and contextual and not deleted_scope and not personal:
        payload = json.dumps({
            "question": body.question, "history": [turn.model_dump() for turn in body.history],
        }, ensure_ascii=False)
        rewrite = await to_thread.run_sync(state.chat.llm.rewrite, payload)
        calls.append(rewrite)
        try:
            query = Rewrite.model_validate_json(rewrite.text).query
        except ValidationError:
            raise ChatError(502, "invalid_rewrite", "The answer service could not resolve this question.") from None
        if query is None:
            query = recover_explicit_referent(body.question, body.history[-1])
    rewrite_ms = (perf_counter() - started) * 1000 if calls else 0.0
    if contextual and not body.history and not personal:
        query = None
    if query is None or deleted_scope or personal:
        usage, cost = usage_metrics(calls)
        clarification = query is None and not deleted_scope
        return {
            "api_version": "1", "conversation_id": body.conversation_id, "status": "insufficient_evidence",
            "answer": ("This assistant answers questions using your selected documents. Please ask a question related to your document library."
                       if personal else "Could you clarify the subject of your question?" if clarification else INSUFFICIENT),
            "needs_clarification": clarification,
            "outside_document_scope": personal,
            "citations": [], "evidence": [], "tools": [], "tool_call_count": 0,
            "model": calls[0].model if calls else state.settings.llm_model, "configuration": {},
            "generation_configuration": {}, "prompt_version": "standalone_query" if clarification else "document_agent_v1",
            "error": None, "retrieval_ms": 0.0, "generation_ms": rewrite_ms,
            "total_ms": (perf_counter() - started) * 1000, "rewrite_ms": rewrite_ms,
            "token_usage": usage, "estimated_cost_usd": cost, "request_id": uuid4().hex, "trace_id": None,
            "provider_used": bool(calls),
        }, 200

    active = application_answer.set(True)
    try:
        result, status = await execute(
            mode, state.settings, state.observability, state.chat, state.agent,
            body.model_copy(update={"question": query}),
        )
    finally:
        application_answer.reset(active)
    if body.document_ids is not None:
        allowed = {str(uid) for uid in body.document_ids}
        if any(str(item["document_id"]) not in allowed
               for field in ("citations", "evidence", "ranked_evidence", "initial_search_evidence")
               for item in result.get(field, [])):
            raise ChatError(502, "invalid_source_scope", "The answer service returned evidence outside the selected scope.")
    reason = result.pop("grounding_rejection", None)
    if result["status"] == "answered":
        reason = grounding_failure(result["answer"], result["citations"])
    if reason:
        grounding_logger.warning("grounding_failure reason=%s citation_count=%d mode=%s",
                                 reason, len(result["citations"]), mode)
        result.update(status="insufficient_evidence", answer=GROUNDING_ABSTENTION, citations=[])
    if result.get("generation_ms") or result.get("token_usage") is not None:
        calls.append(Generation("", result["model"], result.get("token_usage"), result.get("usage_complete", True)))
    usage, cost = usage_metrics(calls)
    result.update(token_usage=usage, estimated_cost_usd=cost, rewrite_ms=rewrite_ms, provider_used=bool(calls))
    result["total_ms"] = (perf_counter() - started) * 1000
    return result, status
