import json
import re
from time import perf_counter
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, ValidationError

from app.chat.claims import (CLAIMS_FORMAT, CLAIMS_INSTRUCTIONS, CLAIMS_VERSION, ClaimAnswer,
                             evidence_spans, offered_spans, render_claims)
from app.chat.llm import ChatError, LLMService
from app.chat.prompts import INSTRUCTIONS, OUTPUT_FORMAT, VERSION, application_answer, user_input
from app.core.config import Settings
from app.core.observability import traced
from app.retrieval.service import RetrievalService

INSUFFICIENT = "I don’t have enough evidence in the selected documents to answer that question."
BRACKETS = re.compile(r"\[([^\[\]\r\n]*)\]")
FRAMING_ALLOWANCE = 128
FIXED_PROMPT_COST = len(INSTRUCTIONS.encode()) + len(json.dumps(OUTPUT_FORMAT).encode()) + FRAMING_ALLOWANCE
CLAIMS_PROMPT_COST = len(CLAIMS_INSTRUCTIONS.encode()) + len(json.dumps(CLAIMS_FORMAT).encode()) + FRAMING_ALLOWANCE


class ModelAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["answered", "insufficient_evidence"]
    answer: str


def citation_ids(answer: str, maximum: int) -> list[int]:
    ids = []
    for match in BRACKETS.finditer(answer):
        marker = match[1]
        if not any(character.isdigit() for character in marker):
            continue
        if not re.fullmatch(r"[1-9][0-9]{0,2}", marker) or int(marker) > maximum:
            raise ChatError(502, "invalid_citations", "The generated answer contained an invalid source citation.")
        ids.append(int(marker))
    if not ids:
        raise ChatError(502, "invalid_citations", "The generated answer did not cite the supplied evidence.")
    return list(dict.fromkeys(ids))


class ChatService:
    def __init__(self, settings: Settings, retrieval: RetrievalService, llm: LLMService):
        self.settings = settings
        self.retrieval = retrieval
        self.llm = llm

    @traced("context.assembly")
    def assemble(self, question, hits):
        sources = []
        evidence = []
        context = []
        prompt_input = user_input(question, context)
        budget_overhead = CLAIMS_PROMPT_COST if application_answer.get() else FIXED_PROMPT_COST
        for hit in hits:
            source = {key: value for key, value in hit.items() if key != "text"}
            evidence.append({**source, "citation_id": None, "excerpt": hit["text"]})
            if not hit["text"].strip():
                continue
            number = len(context) + 1
            registered = {**source, "citation_id": number, "excerpt": hit["text"]}
            if application_answer.get():
                spans = evidence_spans(registered)
                if not spans:
                    continue
                candidate = {"id": number, "spans": offered_spans(spans)}
            else:
                candidate = {"id": number, "text": hit["text"]}
            proposed = user_input(question, [*context, candidate])
            if budget_overhead + len(proposed.encode()) > self.settings.chat_context_tokens:
                continue
            context.append(candidate)
            prompt_input = proposed
            evidence[-1]["citation_id"] = number
            sources.append(registered)
        return sources, evidence, prompt_input

    def ask(
        self, question: str, top_k: int | None, document_ids: list[UUID] | None,
        threshold: float | None, conversation_id: UUID | None,
    ) -> dict:
        result = self.retrieval.search(
            question, top_k if top_k is not None else self.settings.chat_top_k, document_ids,
            threshold if threshold is not None else self.settings.chat_score_threshold,
        )
        hits = result["results"]
        if application_answer.get() and document_ids is not None:
            allowed = {str(uid) for uid in document_ids}
            if any(str(hit["document_id"]) not in allowed for hit in hits):
                raise ChatError(502, "invalid_source_scope", "Retrieval returned evidence outside the selected scope.")
        sources, evidence, prompt_input = self.assemble(question, hits)
        version = CLAIMS_VERSION if application_answer.get() else VERSION
        budget_overhead = CLAIMS_PROMPT_COST if application_answer.get() else FIXED_PROMPT_COST
        response = {
            "api_version": "1",
            "conversation_id": conversation_id,
            "status": "insufficient_evidence",
            "answer": INSUFFICIENT,
            "citations": [],
            "evidence": evidence,
            "model": self.settings.llm_model,
            "configuration": result["configuration"],
            "generation_configuration": {
                "requested_model": self.settings.llm_model,
                "prompt_version": version,
                "temperature": self.settings.llm_temperature,
                "max_output_tokens": self.settings.llm_max_output_tokens,
                "context_token_budget": self.settings.chat_context_tokens,
                "estimated_input_tokens_upper_bound": (
                    budget_overhead + len(prompt_input.encode()) if sources else 0
                ),
            },
            "retrieval_ms": result["retrieval_ms"],
            "generation_ms": 0.0,
        }
        if not sources:
            return response

        started = perf_counter()
        generation = self.llm.generate(prompt_input)
        response["generation_ms"] = (perf_counter() - started) * 1000
        response["model"] = generation.model
        response["token_usage"] = generation.token_usage
        response["usage_complete"] = generation.usage_complete
        if application_answer.get():
            try:
                draft = ClaimAnswer.model_validate_json(generation.text)
            except ValidationError:
                return {**response, "grounding_rejection": "malformed_claim_response"}
            return {**response, **render_claims(draft, sources, document_ids)}
        try:
            answer = ModelAnswer.model_validate_json(generation.text)
        except ValidationError:
            raise ChatError(502, "llm_invalid_response", "The answer service returned an invalid response.") from None
        if answer.status == "insufficient_evidence":
            return response
        identifiers = citation_ids(answer.answer, len(sources))
        return {
            **response, "status": "answered", "answer": answer.answer.strip(),
            "citations": [sources[number - 1] for number in identifiers],
        }
