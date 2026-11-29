"""One gated synthetic smoke. Paid execution requires a pinned owner approval event."""
import asyncio
from copy import deepcopy
from dataclasses import asdict
import hashlib
import json
import logging
from pathlib import Path
import re
import sys
from time import perf_counter, time

import httpx

from app.core.config import Settings
from evaluation.provider_gate import Attempt, Denied, Grant, Journal, OfflineAsyncTransport, Plan, Terms, digest

ROOT = Path(__file__).resolve().parents[1]
PRIVATE = ROOT / "experiments/private/phase-7e-final-readiness"
LOCK = PRIVATE / "synthetic-smoke-lock-v2.json"
APPROVAL = PRIVATE / "approval-events/synthetic-smoke-v2-execution-approved.json"
JOURNAL = PRIVATE / "synthetic-smoke-execution-v2.sqlite"
DIAGNOSTICS = PRIVATE / "synthetic-smoke-diagnostics-v2.jsonl"
PRIOR_JOURNAL = PRIVATE / "synthetic-smoke-execution.sqlite"
PRIOR_COST = 55600000  # picodollars, reconciled
ENDPOINT = "https://api.openai.com/v1/responses"
# Set only when recording separate, explicit execution approval. No CLI or environment override.
APPROVED_EVENT_SHA256 = "b2a693e43759af76f115670a37d73fac385ba53c9c025092c46a6f4c62c03ec8"
CREDENTIAL_SCOPE_SHA256 = "928fbc1eeefff48efc4208ed3dfb1d49f56c88855ec8051fcacce5fc0a7bf094"
LOCK_SHA256 = "bb2cb20e3e214d0d8aaf2e4ba9f1c98f332b480867a478db8ec29fe4a6c093bb"
CALL_ID = re.compile(r"call_[A-Za-z0-9_-]{1,120}\Z")
PLACEHOLDER = "<initial-call-id>"
FIXTURE = "fixture-lumen"
PICODOLLARS = 10**12
PROJECT_LIMIT = 12 * PICODOLLARS
SMOKE_LIMIT = 2 * PICODOLLARS
INPUT_LIMIT = 1047576
MAXIMUM_REQUEST = 420150400000
PRICING_EXPIRY = 1796169600  # 2 December 2026 UTC, reviewed pricing record


def wire(payload):
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def approval_statement(lock_sha256):
    return (
        f"Approve one paid synthetic smoke execution for fixture-lumen under SHA-256 {lock_sha256}, "
        "using gpt-4.1-mini, at most three attempts, zero retries, a conditional maximum reservation of "
        "$1.2604512 for the new run and $1.2605068 cumulative including the prior $0.0000556 reconciled "
        "cost, within the same $2 local allocation. I accept delayed enforcement of the owner-confirmed "
        "$12 project limit and residual billing uncertainty for failed, interrupted or ambiguously "
        "transmitted attempts; neither limit is a guaranteed invoice cap. No benchmark, real corpus, "
        "judges or external telemetry."
    )


def load_approval(path, pinned_hash, lock_hash, now):
    if not pinned_hash:
        raise Denied("explicit paid smoke approval has not been recorded")
    if path.is_symlink() or not path.is_file():
        raise Denied("trusted smoke approval record is unavailable")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != pinned_hash:
        raise Denied("execution approval digest mismatch")
    data = json.loads(raw)
    if (set(data) != {"scope", "lock_sha256", "statement", "expires"}
            or data["scope"] != "synthetic-smoke-execution" or data["lock_sha256"] != lock_hash
            or data["statement"] != approval_statement(lock_hash)
            or type(data["expires"]) is not int or not now < data["expires"] <= PRICING_EXPIRY):
        raise Denied("execution approval is invalid, expired or out of scope")
    return data["expires"]


def load_lock():
    raw = LOCK.read_bytes()
    if hashlib.sha256(raw).hexdigest() != LOCK_SHA256:
        raise Denied("synthetic configuration digest differs")
    config = json.loads(raw)
    packet = config["reviewed_packet_sha256"] | {"verified-pricing-and-budget.json": config["pricing_sha256"]}
    if any(hashlib.sha256((PRIVATE / name).read_bytes()).hexdigest() != expected for name, expected in packet.items()):
        raise Denied("reviewed packet digest differs")
    if any(hashlib.sha256(wire(body)).hexdigest() != config["wire_template_sha256"][name]
           for name, body in config["requests"].items()):
        raise Denied("wire template digest differs")
    history = config["prior_execution"]
    if (PRIOR_JOURNAL.is_symlink() or hashlib.sha256(PRIOR_JOURNAL.read_bytes()).hexdigest() != history["journal_sha256"]
            or history["reconciled_cost_picodollars"] != PRIOR_COST):
        raise Denied("prior reconciled execution ledger differs")
    return config


def verify_credential_scope():
    path = PRIVATE / "approval-events/credential-scope-owner-confirmed.json"
    if not path.is_file() or path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != CREDENTIAL_SCOPE_SHA256:
        raise Denied("configured credential project scope has not been confirmed")


def make_plan(config):
    terms = Terms("gpt-4.1-mini", config["pricing_sha256"], 400000, 1600000, True,
                  PRICING_EXPIRY, 0, True)
    if INPUT_LIMIT * terms.input_rate + 700 * terms.output_rate != MAXIMUM_REQUEST:
        raise Denied("conditional reservation differs from reviewed amount")
    plan = Plan("synthetic", FIXTURE, "phase-7e-benchmark", terms.model, 700, MAXIMUM_REQUEST,
                SMOKE_LIMIT - PRIOR_COST, SMOKE_LIMIT - PRIOR_COST, PROJECT_LIMIT - PRIOR_COST, 3, 2, 2, 0, 1, 70, 20,
                tuple(hashlib.sha256(wire(x)).hexdigest() for x in config["requests"].values()),
                LOCK_SHA256, digest(asdict(terms)))
    return plan, terms


class _FixtureTransport(OfflineAsyncTransport):
    """One exact fixture send at a time, with no SDK retry/redirect or fallback."""
    def __init__(self, delegate, journal, plan, grant, terms, attempt, exact_body):
        if type(delegate) is not httpx.MockTransport and (
            not APPROVED_EVENT_SHA256 or grant.reference != APPROVED_EVENT_SHA256
        ):
            raise Denied("socket-backed transport requires pinned execution approval")
        self._bind(delegate, journal, plan, grant, terms, attempt)
        self._exact_body = exact_body

    def body_bound(self, request, raw):
        if raw != self._exact_body:
            raise Denied("wire request differs from the locked fixture")
        return INPUT_LIMIT

    def response_models(self):
        return {"gpt-4.1-mini", "gpt-4.1-mini-2025-04-14"}

    async def aclose(self):
        # The run owns the shared delegate.
        pass


def continuation_payload(template, call_id):
    if not isinstance(call_id, str) or not CALL_ID.fullmatch(call_id):
        raise Denied("invalid local-tool correlation identifier")
    result = deepcopy(template)
    for item in result["input"][1:]:
        if item.get("call_id") != PLACEHOLDER:
            raise Denied("locked correlation template differs")
        item["call_id"] = call_id
    return result


ANSWER = re.compile(
    r"(?:teal|(?:the )?(?:synthetic )?lumen beacon(?: colou?r)? is teal|"
    r"(?:the )?colou?r(?: of the (?:synthetic )?lumen beacon)? is teal|it is teal)"
    r"(?:[.!]?\s*\[1\]|\s*\[1\][.!]?)",
    re.IGNORECASE,
)


def answer(response, *, diagnostic=None):
    parsed = None
    verdict = "rejected"
    try:
        parsed = extract_answer(response)
        if not ANSWER.fullmatch(" ".join(parsed.split())):
            raise Denied("synthetic answer or citation differs")
        verdict = "accepted"
        return parsed
    finally:
        if diagnostic:
            diagnostic(dict(response=response, parsed_answer=parsed, validation=verdict))


def extract_answer(response):
    items = response.get("output", [])
    if len(items) != 1 or items[0].get("type") != "message":
        raise Denied("expected one structured answer")
    content = items[0].get("content", [])
    if len(content) != 1 or content[0].get("type") != "output_text":
        raise Denied("expected a completed text answer")
    try:
        parsed = json.loads(content[0]["text"], object_pairs_hook=list)
    except (KeyError, TypeError, ValueError) as exc:
        raise Denied("malformed structured answer") from exc
    if (not isinstance(parsed, list) or len(parsed) != 1 or not isinstance(parsed[0], tuple)
            or parsed[0][0] != "answer" or not isinstance(parsed[0][1], str)):
        raise Denied("structured answer must contain exactly one answer string")
    return parsed[0][1]


async def run_fixture(config, delegate, journal, grant, plan, terms, credential, *, observed=None, diagnostic=None):
    if type(delegate) is not httpx.MockTransport:
        expires = load_approval(APPROVAL, APPROVED_EVENT_SHA256, LOCK_SHA256, time())
        verify_credential_scope()
        locked = load_lock()
        if (config != locked or (plan, terms) != make_plan(locked) or journal.path != JOURNAL
                or grant.reference != APPROVED_EVENT_SHA256 or grant.expires != expires):
            raise Denied("live dispatch configuration or approval differs")
    async def send(payload, attempt):
        exact = wire(payload)
        gate = _FixtureTransport(delegate, journal, plan, grant, terms, attempt, exact)
        async with httpx.AsyncClient(transport=gate, follow_redirects=False, trust_env=False) as client:
            response = await client.post(ENDPOINT, content=exact, headers={
                "Authorization": "Bearer " + credential, "Content-Type": "application/json",
            })
            response.raise_for_status()
            result = response.json()
            if result.get("status") != "completed":
                raise Denied("incomplete provider response")
            if observed:
                observed(dict(mode=attempt.mode, turn=attempt.turn, model=result["model"]))
            return result

    async with asyncio.timeout(70):
        requests = config["requests"]
        def save(mode, turn):
            return (lambda result: diagnostic(dict(mode=mode, turn=turn, **result))) if diagnostic else None

        started = perf_counter()
        standard = answer(await send(requests["standard"], Attempt(FIXTURE, "standard")), diagnostic=save("standard", 1))
        if observed:
            observed(dict(mode="standard", answer=standard, latency_ms=round((perf_counter()-started)*1000)))
        started = perf_counter()
        agent = await send(requests["agent_initial"], Attempt(FIXTURE, "agent"))
        if diagnostic:
            diagnostic(dict(mode="agent", turn=1, response=agent, parsed_answer=None))
        calls = agent.get("output", [])
        if (len(calls) != 1 or calls[0].get("type") != "function_call" or
                calls[0].get("name") != "get_fixture" or json.loads(calls[0].get("arguments", "null")) != {}):
            raise Denied("expected exactly one get_fixture call")
        # Deterministic local function; its text is already literal in the locked template.
        async with asyncio.timeout(2):
            await asyncio.sleep(0)
            payload = continuation_payload(requests["agent_continuation"], calls[0].get("call_id"))
        if observed:
            observed(dict(mode="agent", tool="get_fixture", status="succeeded"))
        final = answer(await send(payload, Attempt(FIXTURE, "agent", turn=2, tool_calls=1)), diagnostic=save("agent", 2))
        if observed:
            observed(dict(mode="agent", answer=final, latency_ms=round((perf_counter()-started)*1000)))


async def main():
    if not APPROVED_EVENT_SHA256:
        raise Denied("explicit paid smoke approval has not been recorded")
    config = load_lock()
    expires = load_approval(APPROVAL, APPROVED_EVENT_SHA256, LOCK_SHA256, time())
    verify_credential_scope()
    plan, terms = make_plan(config)
    if time() >= terms.pricing_expires:
        raise Denied("reviewed pricing expired")
    secret = Settings().openai_api_key
    if not secret or not secret.get_secret_value().strip():
        raise Denied("existing project credential unavailable")
    for logger in ("httpx", "httpcore", "openai", "agents"):
        logging.getLogger(logger).setLevel(logging.CRITICAL)
    grant = Grant(APPROVED_EVENT_SHA256, "synthetic", digest(asdict(plan)), expires, True, True)
    # Exclusive creation prevents a second invocation from replaying a started smoke.
    try:
        with JOURNAL.open("xb"):
            pass
    except FileExistsError as exc:
        raise Denied("smoke journal already exists; review it without replay") from exc
    journal = Journal(JOURNAL)
    credential = secret.get_secret_value().strip()
    with DIAGNOSTICS.open("x", encoding="utf-8") as stream:
        def capture(result):
            # Only the synthetic response body is persisted, never request or response headers.
            stream.write(json.dumps(result, ensure_ascii=False).replace(credential, "[redacted]") + "\n")
            stream.flush()

        async with httpx.AsyncHTTPTransport(retries=0, trust_env=False) as delegate:
            await run_fixture(config, delegate, journal, grant, plan, terms, credential,
                              observed=lambda result: print(json.dumps(result), flush=True), diagnostic=capture)
    print("Synthetic smoke passed; inspect the private usage journal.")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as exc:
        # Never surface arbitrary SDK error payloads or authentication headers.
        print(f"Synthetic smoke stopped ({type(exc).__name__}).", file=sys.stderr)
        sys.exit(2)

