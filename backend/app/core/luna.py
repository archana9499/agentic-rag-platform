"""Wire-level guard for Luna application requests. All amounts are nanodollars."""
import json
import logging
from contextvars import ContextVar
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx2

MODEL = "gpt-6-luna"
ENDPOINT = "https://api.openai.com/v1/responses"
INPUT_CAP = 12_288
ANSWER_CAP = 700
REWRITE_CAP = 220
# Standard rate, with a conservative 10% allowance for regional processing.
# Budget all input at the higher documented 12-hour cache write rate.
INPUT_NUSD = 250
OUTPUT_NUSD = 500
COUNT_FIELDS = frozenset({"model", "input", "instructions", "tools", "text",
                          "reasoning", "tool_choice", "truncation", "parallel_tool_calls"})
TOOL_NAMES = frozenset({"search_documents", "get_source_chunk", "get_document_page", "list_documents"})
logger = logging.getLogger("uvicorn.error.aurora.luna")


def reservation(answers, rewrites=0, answer_cap=ANSWER_CAP):
    base = (answers + rewrites) * INPUT_CAP * INPUT_NUSD
    base += (answers * answer_cap + rewrites * REWRITE_CAP) * OUTPUT_NUSD
    return (base * 11 + 9) // 10


class GateDenied(Exception):
    """A provider request was blocked without exposing its payload."""


@dataclass
class Allowance:
    answers: int
    rewrites: int
    actual: int = 0
    uncertain: bool = False

    def consume(self, rewrite):
        field = "rewrites" if rewrite else "answers"
        available = getattr(self, field)
        if not available or self.uncertain:
            raise GateDenied("Provider attempt limit reached.")
        setattr(self, field, available - 1)

    @property
    def cost(self):
        return None if self.uncertain else self.actual


active_allowance: ContextVar[Allowance | None] = ContextVar("luna_allowance", default=None)


def prepare(request):
    allowance = active_allowance.get()
    target = urlsplit(str(request.url))
    if (allowance is None or request.method != "POST" or str(request.url) != ENDPOINT
            or target.username or target.password):
        raise GateDenied("No authorization for this provider request.")
    try:
        body = json.loads(request.content)
    except (ValueError, TypeError):
        raise GateDenied("Invalid provider payload.") from None
    if not isinstance(body, dict) or set(body) - (COUNT_FIELDS | {"max_output_tokens", "store", "include", "service_tier"}):
        raise GateDenied("Unexpected provider fields.")
    try:
        schema = body["text"]["format"]
        rewrite = schema.get("name") == "standalone_query"
        cap = body["max_output_tokens"]
        tools = body.get("tools") or []
        valid = (
            body["model"] == MODEL and body["store"] is False and body["truncation"] == "disabled"
            and body.get("reasoning") == {"effort": "none"} and body.get("service_tier", "default") == "default"
            and body.get("include", []) in ([], ["reasoning.encrypted_content"])
            and type(cap) is int and 1 <= cap <= (REWRITE_CAP if rewrite else ANSWER_CAP)
            and isinstance(body["input"], (list, str)) and schema.get("type") == "json_schema"
            and all(tool.get("type") == "function" and tool.get("name") in TOOL_NAMES for tool in tools)
            and not (rewrite and tools)
        )
    except (KeyError, AttributeError, TypeError):
        raise GateDenied("Invalid provider payload.") from None
    if not valid:
        raise GateDenied("Provider configuration fell outside the Luna policy.")
    allowance.consume(rewrite)
    headers = {key: value for key, value in request.headers.items()
               if key.lower() in {"authorization", "openai-organization", "openai-project"}}
    count_request = httpx2.Request(
        "POST", ENDPOINT + "/input_tokens", headers=headers,
        json={key: value for key, value in body.items() if key in COUNT_FIELDS},
        extensions=request.extensions,
    )
    return allowance, count_request, cap


def counted(response):
    try:
        if response.status_code != 200:
            logger.warning("Luna exact count failed HTTP status=%d", response.status_code)
            raise GateDenied("The exact input count was unavailable.")
        data = response.json()
        count = data["input_tokens"]
        if data["object"] != "response.input_tokens" or type(count) is not int or not 0 < count <= INPUT_CAP:
            raise ValueError()
        return count
    except (KeyError, TypeError, ValueError):
        logger.warning("Luna exact count missing, invalid, or over limit")
        raise GateDenied("The exact input count was unavailable or exceeded the demo ceiling.") from None


def settle(response, allowance, count, cap):
    try:
        if response.status_code != 200:
            logger.warning("Luna usage unresolved HTTP status=%d", response.status_code)
            return
        data = response.json()
        if data["model"] != MODEL or data.get("service_tier", "default") not in {"default", "standard"}:
            logger.warning("Luna usage unresolved reason=model_or_tier")
            return
        usage = data["usage"]
        incoming, outgoing = usage["input_tokens"], usage["output_tokens"]
        details = usage["input_tokens_details"]
        cached, writes = details["cached_tokens"], details["cache_write_tokens"]
        if (any(type(value) is not int or value < 0 for value in (incoming, outgoing, cached, writes))
                or outgoing > cap or cached + writes > incoming
                or usage.get("total_tokens") != incoming + outgoing):
            logger.warning("Luna usage unresolved reason=invalid_usage_or_limit")
            return
        if incoming != count:
            logger.warning("Luna usage unresolved reason=exact_count_mismatch")
            return
        breakdown = details.get("cache_write_tokens_details")
        if isinstance(breakdown, dict):
            short, long = breakdown["ttl_30m_tokens"], breakdown["ttl_12h_tokens"]
            if any(type(value) is not int or value < 0 for value in (short, long)) or short + long != writes:
                logger.warning("Luna usage unresolved reason=cache_write_breakdown")
                return
        else:
            short, long = 0, writes
        amount = (incoming - cached - writes) * 100 + cached * 10 + short * 125 + long * 250 + outgoing * OUTPUT_NUSD
        allowance.actual += (amount * 11 + 9) // 10
        allowance.uncertain = False
    except (KeyError, TypeError, ValueError):
        logger.warning("Luna usage unresolved reason=missing_or_malformed_metadata")


class SyncGate(httpx2.BaseTransport):
    def __init__(self, delegate=None):
        self.delegate = delegate if delegate is not None else httpx2.HTTPTransport(retries=0, trust_env=False)

    def handle_request(self, request):
        allowance, count_request, cap = prepare(request)
        response = self.delegate.handle_request(count_request)
        try:
            response.read()
            count = counted(response)
        finally:
            response.close()
        allowance.uncertain = True
        response = self.delegate.handle_request(request)
        response.read()
        settle(response, allowance, count, cap)
        return response

    def close(self):
        self.delegate.close()


class AsyncGate(httpx2.AsyncBaseTransport):
    def __init__(self, delegate=None):
        self.delegate = delegate if delegate is not None else httpx2.AsyncHTTPTransport(retries=0, trust_env=False)

    async def handle_async_request(self, request):
        allowance, count_request, cap = prepare(request)
        response = await self.delegate.handle_async_request(count_request)
        try:
            await response.aread()
            count = counted(response)
        finally:
            await response.aclose()
        allowance.uncertain = True
        response = await self.delegate.handle_async_request(request)
        await response.aread()
        settle(response, allowance, count, cap)
        if response.status_code == 200:
            try:
                data = response.json()
                status = data.get("status")
                if status != "completed":
                    details = data.get("incomplete_details")
                    reason = details.get("reason") if isinstance(details, dict) else None
                    logger.warning("agent_provider_response status=%s reason=%s",
                                   status if status in ("failed", "incomplete", "queued", "in_progress", "cancelled") else "unknown",
                                   reason if reason in ("max_output_tokens", "content_filter") else "unknown")
            except (AttributeError, TypeError, ValueError):
                logger.warning("agent_provider_response status=invalid_payload")
        return response

    async def aclose(self):
        await self.delegate.aclose()

