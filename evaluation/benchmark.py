"""Phase 7F split-specific benchmark entrypoint. No split is enabled by default."""
import argparse
import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, replace
import json
import logging
import os
from pathlib import Path
import sys
from time import time
from types import SimpleNamespace

import httpx
import openai

from app.agentic.service import AgentService, TimedResponsesModel
from app.chat.llm import LLMService
from app.chat.service import ChatService
from app.core.config import Settings
from app.core.observability import Observability
from app.documents.store import DocumentStore
from app.retrieval.service import RetrievalService
from evaluation.human import blind_rows
from evaluation.partition_attestation import admit_attested_development
from evaluation.protocol import DISCOVERY, PRIVATE_RUNS, admit, file_hash, guard_output, source_digest
from evaluation.provider_gate import Attempt, Denied, Grant, Journal, OfflineAsyncTransport, OfflineTransport, Plan, Terms, digest
from evaluation.runner import export, paired_order, run_dataset
from evaluation.source_egress import SourceEgress
from evaluation.synthetic_smoke import INPUT_LIMIT, MAXIMUM_REQUEST, PICODOLLARS, PRICING_EXPIRY, verify_credential_scope
from scripts.phase7f_approval import ATTESTED_APPROVAL_DIGESTS as APPROVAL_DIGESTS, AGENT_VALIDATION_APPROVAL_SHA256

ROOT = Path(__file__).resolve().parents[1]
PRIVATE = ROOT / "experiments/private"
LOCK = PRIVATE / "phase-7e-final-readiness/benchmark-lock-v3.json"
EGRESS_POLICY = LOCK.parent / "external-processing-policy-v1.json"
ATTESTATION = LOCK.parent / "development-partition-attestation-v1.json"
VALIDATION_LOCK = LOCK.parent / "development-agent-validation-lock.json"
LIMITS = {"development": (16, 112, 4), "held-out": (34, 238, 6)}
SNAPSHOT = "gpt-4.1-mini-2025-04-14"
LOCAL_QDRANT = "http://127.0.0.1:6333"
AGENT_GUIDANCE = (
    "Search first. Use the excerpts already returned when they answer the question. "
    "If evidence is missing, prefer one targeted search or exact chunk lookup to scanning adjacent pages. "
    "Do not reread a page merely to get another citation. Use only numeric citation_id values actually returned; "
    "write each separately as [n]. Never use page numbers, chunk indices, source IDs or document references as inline citations. "
    "Finalize as soon as the evidence supports an answer."
)
FINAL_GUIDANCE = (
    "This is your final model call. Do not call tools. Return the required structured answer now, "
    "using the evidence and citation_id values already returned. If that evidence is insufficient, "
    "return insufficient_evidence."
)


def approval_text(split, checksum, *, agent_validation=False):
    questions, attempts, dollars = LIMITS[split]
    scope = f"{split} benchmark execution"
    allocation = f"a ${dollars} local allocation"
    if agent_validation:
        scope = "Agentic-only development validation"
        attempts = 96
        allocation = "$3.9049272 remaining under the existing $4 cumulative development allocation"
    return (
        f"Approve one paid {scope} under lock SHA-256 {checksum}, using "
        f"gpt-4.1-mini with observed snapshot {SNAPSHOT}, {questions} frozen questions, "
        f"at most {attempts} provider attempts, zero retries, and {allocation}. "
        "I authorize only the classified text and publication metadata allowed by phase-7f-external-processing-v1, "
        "confirm applicable reuse and personal-data requirements are met, and accept the provider processing, "
        "location and retention terms for this project. I accept the conditional $0.4201504 reservation per send, "
        "cumulative accounting including smoke spend, early budget stop, delayed enforcement of the "
        "owner-confirmed $12 project limit, and residual billing uncertainty for failed, interrupted or "
        "ambiguously transmitted attempts. Neither limit guarantees the invoice or benchmark completion. "
        "No other split, judges or external telemetry."
    )


def authorize(split, *, agent_validation=False):
    if agent_validation and split != "development":
        raise Denied("Agent validation is development-only")
    pinned = AGENT_VALIDATION_APPROVAL_SHA256 if agent_validation else APPROVAL_DIGESTS[split]
    if not pinned:
        raise Denied("separate paid split approval has not been recorded")
    lock_path = VALIDATION_LOCK if agent_validation else LOCK
    event_name = "development-agent-validation-approved.json" if agent_validation else f"benchmark-{split}-v3-approved.json"
    path = LOCK.parent / "approval-events" / event_name
    if path.is_symlink() or file_hash(path) != pinned:
        raise Denied("benchmark approval digest differs")
    record = json.loads(path.read_bytes())
    checksum = file_hash(lock_path)
    if (record["scope"] != ("development-agent-validation" if agent_validation else split)
            or record["lock_sha256"] != checksum
            or record["statement"] != approval_text(split, checksum, agent_validation=agent_validation)
            or type(record["expires"]) is not int or not time() < record["expires"] <= PRICING_EXPIRY):
        raise Denied("benchmark approval is expired or mismatched")
    return pinned, checksum, record["expires"]


class _BenchmarkSync(OfflineTransport):
    def __init__(self, delegate, journal, plan, grant, terms, attempt):
        self._bind(delegate, journal, plan, grant, terms, attempt)

    def permits_scope(self, attempt):
        return self.plan.scope in LIMITS

    def body_bound(self, request, raw):
        return INPUT_LIMIT

    def response_models(self):
        return {SNAPSHOT}


class _BenchmarkAsync(_BenchmarkSync, OfflineAsyncTransport):
    pass


class _BenchmarkModel(TimedResponsesModel):
    def _supports_default_prompt_cache_key(self):
        return False


class _BenchmarkAgent(AgentService):
    def make_model(self):
        return _BenchmarkModel(self.client, self.settings)


class _ValidationModel(_BenchmarkModel):
    def __init__(self, client, settings):
        super().__init__(client, settings)
        self.calls = 0

    async def get_response(self, system_instructions, input, model_settings, tools, *args, **kwargs):
        self.calls += 1
        instructions = system_instructions + "\n\n" + AGENT_GUIDANCE
        if self.calls == self.settings.agent_max_turns:
            instructions += "\n" + FINAL_GUIDANCE
            model_settings = replace(model_settings, tool_choice="none")
        return await super().get_response(instructions, input, model_settings, tools, *args, **kwargs)


class _ValidationAgent(_BenchmarkAgent):
    def make_model(self):
        return _ValidationModel(self.client, self.settings)


class GovernedBenchmark:
    """Bind the application's actual SDK clients to one question/mode at a time."""
    def __init__(self, plan, grant, terms, journal, sync_delegate, async_delegate, key, dataset, scope, cfg,
                 *, agent_validation=False):
        self.agent_validation = agent_validation
        self.offline = type(sync_delegate) is httpx.MockTransport and type(async_delegate) is httpx.MockTransport
        if not self.offline:
            reference, checksum, expires = authorize(scope.split, agent_validation=agent_validation)
            if (grant.reference, plan.configuration_sha256, grant.expires) != (reference, checksum, expires):
                raise Denied("provider clients do not match approved lock")
        self.plan, self.dataset, self.scope, self.cfg = plan, dataset, scope, cfg
        self.retrieval = None
        self.current = ContextVar("benchmark_wire_attempt", default=None)

        def attributed(request):
            if isinstance(self.retrieval, SourceEgress):
                body = json.loads(request.read())
                instructions = body.get("instructions")
                if not isinstance(instructions, str):
                    raise Denied("provider request lacks benchmark instructions")
                body["instructions"] = instructions + "\n\nSource attribution and licence notices:\n" + self.retrieval.attribution()
                headers = request.headers.copy()
                headers.pop("Content-Length", None)
                return httpx.Request(request.method, request.url, headers=headers, json=body,
                                     extensions=request.extensions)
            if not self.offline:
                raise Denied("provider request lacks a verified source policy")
            return request

        def dispatch(mode, transport, delegate):
            context = self.current.get()
            if (not context or context.mode != mode or context.failed
                    or (self.agent_validation and mode != "agent")):
                raise Denied("provider call lacks an active evaluation mode")
            context.turn += 1
            attempt = Attempt(context.question, mode, turn=context.turn, tool_calls=len(context.events))
            return transport(delegate, journal, plan, grant, terms, attempt)

        class Sync(httpx.BaseTransport):
            def handle_request(inner, request):
                try:
                    response = dispatch("standard", _BenchmarkSync, sync_delegate).handle_request(attributed(request))
                    if not response.is_success or response.json().get("status") != "completed":
                        self.latch()
                    return response
                except BaseException as exc:
                    self.latch(exc)
                    raise

        class Async(httpx.AsyncBaseTransport):
            async def handle_async_request(inner, request):
                try:
                    response = await dispatch("agent", _BenchmarkAsync, async_delegate).handle_async_request(attributed(request))
                    if not response.is_success or response.json().get("status") != "completed":
                        self.latch()
                    return response
                except BaseException as exc:
                    self.latch(exc)
                    raise

        common = dict(api_key=key, base_url="https://api.openai.com/v1", max_retries=0)
        self.standard = openai.OpenAI(**common, http_client=httpx.Client(
            transport=Sync(), follow_redirects=False, trust_env=False))
        self.agent = openai.AsyncOpenAI(**common, http_client=httpx.AsyncClient(
            transport=Async(), follow_redirects=False, trust_env=False))

    def latch(self, exc=None):
        context = self.current.get()
        if context:
            context.failed = True
            if isinstance(exc, Denied):
                context.denial = exc

    def services(self, retrieval):
        if not self.offline and not isinstance(retrieval, SourceEgress):
            raise Denied("live benchmark requires verified source egress")
        self.retrieval = retrieval
        llm = LLMService(self.cfg)
        agent = (_ValidationAgent if self.agent_validation else _BenchmarkAgent)(self.cfg, retrieval)
        llm.client, agent.client = self.standard, self.agent
        return SimpleNamespace(settings=self.cfg, chat=ChatService(self.cfg, retrieval, llm),
                               agent=agent, observability=Observability(self.cfg))

    def verify_run(self, dataset, state, scope, concurrency):
        if (dataset is not self.dataset or scope != self.scope or scope.condition != DISCOVERY
                or state.settings is not self.cfg or concurrency != 1 or self.cfg.llm_retries != 0
                or state.chat.llm.client is not self.standard or state.agent.client is not self.agent
                or state.chat.retrieval is not self.retrieval or state.agent.retrieval is not self.retrieval):
            raise Denied("benchmark runner is not bound to the authorized clients and scope")

    @contextmanager
    def mode(self, question, mode, events):
        if question not in {row.id for row in self.dataset.questions}:
            raise Denied("question is outside the approved split")
        context = SimpleNamespace(question=question, mode=mode, turn=0, events=events, failed=False)
        token = self.current.set(context)
        try:
            yield
        finally:
            self.current.reset(token)
            if context.failed:
                raise getattr(context, "denial", None) or Denied("governed transport stopped the run")

    async def close(self):
        self.standard.close()
        await self.agent.close()


def scope_paths(split):
    final = PRIVATE / "phase-7d-heldout/frozen/phase-7d-final-v1"
    paths = {"development": PRIVATE / "phase-7c-dev/frozen/phase-7c-development-v1/dataset.json",
             "held-out": final / "phase-7d-heldout-v1/dataset.json"}
    corpus = PRIVATE / "phase-7b-5/corpus.json"
    return paths[split], final / "phase-7d-combined-50-v1/dataset.json", corpus, corpus.with_name("development-ids.json")


def preflight(split, *, agent_validation=False):
    if agent_validation and split != "development":
        raise Denied("Agent validation is development-only")
    if time() >= PRICING_EXPIRY:
        raise Denied("reviewed pricing expired")
    lock = json.loads((VALIDATION_LOCK if agent_validation else LOCK).read_bytes())
    if (source_digest(ROOT) != lock["code_sha256"] or file_hash(LOCK.parent/"verified-pricing-and-budget.json") != lock["pricing_sha256"]
            or any(file_hash(LOCK.parent / name) != sha for name, sha in lock["smoke_journals"].items())):
        raise Denied("locked source, pricing or cumulative smoke history differs")
    if file_hash(EGRESS_POLICY) != lock["external_processing"]["policy_sha256"]:
        raise Denied("locked external-processing policy differs")
    if agent_validation:
        validation = lock["validation"]
        if (validation["guidance"] != AGENT_GUIDANCE or validation["final_guidance"] != FINAL_GUIDANCE
                or any(file_hash(PRIVATE_RUNS / name) != sha for name, sha in validation["baseline_sha256"].items())):
            raise Denied("validation guidance or immutable baseline differs")
    policy = json.loads(EGRESS_POLICY.read_bytes())
    split_policy = policy["splits"][split]
    if not split_policy["egress"]:
        raise Denied("external processing is blocked for this split")
    verify_credential_scope()
    dataset_path, combined, corpus_path, ids = scope_paths(split)
    if split == "development":
        dataset, scope = admit_attested_development(dataset_path, corpus_path, ids, ATTESTATION,
                                                    lock, lock["partition_attestation"]["verification_implementation_sha256"])
    else:
        dataset, _, scope = admit(dataset_path, combined, corpus_path, ids, DISCOVERY, split)
    row = lock["splits"][split]
    questions, attempts, dollars = LIMITS[split]
    if (len(dataset.questions) != questions or paired_order((q.id for q in dataset.questions), seed=0) != row["paired_order"]
            or file_hash(Path(row["sqlite_path"])) != row["sqlite_sha256"]):
        raise Denied("locked dataset, schedule or SQLite changed")
    from huggingface_hub import constants as hub
    if not hub.HF_HUB_OFFLINE or os.environ.get("TRANSFORMERS_OFFLINE") != "1":
        raise Denied("local embedding offline mode is required")
    cache = json.loads((PRIVATE/"phase-7e-authorization-b/execution-b1/model-cache-verification.json").read_bytes())
    if (not Path(os.environ["HF_HUB_CACHE"]).resolve() in Path(cache["cache_path"]).resolve().parents
            or any(file_hash(Path(cache["cache_path"])/x["name"]) != x["sha256"] for x in cache["files"])):
        raise Denied("verified local embedding cache differs")
    credential = Settings().openai_api_key
    if not credential or not credential.get_secret_value().strip().startswith("sk-proj-"):
        raise Denied("confirmed project credential unavailable")
    for name in ("openai", "agents", "httpx", "httpcore", "mcp"):
        logging.getLogger(name).setLevel(logging.CRITICAL)
    cfg = Settings(_env_file=None).model_copy(update=dict(
        openai_api_key=None, langfuse_enabled=False, llm_model="gpt-4.1-mini", llm_temperature=None,
        llm_retries=0, llm_max_output_tokens=700, llm_timeout_seconds=20,
        chat_context_tokens=lock["context_bytes"],agent_max_turns=6,agent_max_tool_calls=10,
        agent_timeout_seconds=90,agent_tool_timeout_seconds=12,storage_dir=Path(row["sqlite_path"]).parent,
        qdrant_url=LOCAL_QDRANT,qdrant_collection=row["collection"],experiment_index=row["index"],
        embedding_model=lock["embedding"]["model"],embedding_revision=lock["embedding"]["revision"],
        embedding_dimensions=384,embedding_device="cpu"))
    store = DocumentStore(cfg.storage_dir)
    docs = {item["sha256"]:item for item in store.list()}
    expected = {item["sha256"]:item["uuid"] for item in row["source_uuid_map"].values()}
    if {key:item["id"] for key,item in docs.items()} != expected:
        raise Denied("store source UUID membership changed")
    retrieval = RetrievalService(cfg,store)
    retrieval.vectors.client.close()
    retrieval.vectors.client = httpx.Client(base_url=LOCAL_QDRANT,trust_env=False,follow_redirects=False,timeout=15)
    if retrieval.target != row["index_target"] or not retrieval.vectors.ensure(create=False):
        raise Denied("approved vector collection unavailable")
    egress = SourceEgress.load(retrieval, split_policy, {uuid: sha for sha, uuid in expected.items()})
    return lock, row, dataset, scope, cfg, docs, retrieval, egress, credential


async def main(split, *, agent_validation=False):
    reference, checksum, expires = authorize(split, agent_validation=agent_validation)
    lock, row, dataset, scope, cfg, docs, retrieval, egress, credential = preflight(split, agent_validation=agent_validation)
    if file_hash(VALIDATION_LOCK if agent_validation else LOCK) != checksum:
        raise Denied("benchmark lock changed during preflight")
    questions, attempts, dollars = LIMITS[split]
    # An existing split run directory is never replayed automatically.
    run_name = "phase-7f-development-agent-validation" if agent_validation else f"phase-7f-{split}"
    out = guard_output(PRIVATE_RUNS/run_name)
    out.mkdir(parents=True,exist_ok=False)
    terms = Terms(cfg.llm_model,lock["pricing_sha256"],400000,1600000,True,PRICING_EXPIRY,0,True)
    baseline_cost = lock["validation"]["prior_development_cost_picodollars"] if agent_validation else 0
    allocation = dollars*PICODOLLARS-baseline_cost
    plan = Plan(split,run_name,"phase-7f-aggregate",cfg.llm_model,700,MAXIMUM_REQUEST,
                allocation,allocation,12*PICODOLLARS-lock["smoke_cost_picodollars"]-baseline_cost,
                96 if agent_validation else attempts,6,6,0,10,questions*110,20,(),checksum,digest(asdict(terms)))
    grant = Grant(reference,split,digest(asdict(plan)),expires,True,True)
    journal = Journal(PRIVATE_RUNS/("phase-7f-agent-validation-provider.sqlite" if agent_validation else "phase-7f-provider.sqlite"))
    with httpx.HTTPTransport(retries=0,trust_env=False) as sync, open(out/"partial-rows.jsonl","x",encoding="utf-8") as partial:
        def save_row(result):
            partial.write(json.dumps(result,ensure_ascii=False,default=str)+"\n")
            partial.flush()
            os.fsync(partial.fileno())
        async with httpx.AsyncHTTPTransport(retries=0,trust_env=False) as asynchronous:
            clients = GovernedBenchmark(plan,grant,terms,journal,sync,asynchronous,
                                        credential.get_secret_value().strip(),dataset,scope,cfg,agent_validation=agent_validation)
            try:
                rows = await run_dataset(dataset,docs,clients.services(egress),scope=scope,
                                         experiment_id=plan.run,top_k=5,threshold=.25,concurrency=1,
                                         question_limit=questions,seed=0,governed=clients,save_row=save_row,
                                         agent_only=agent_validation)
                export(out,{**row,"lock_sha256":checksum},rows,existing=True)
                packets, private_key = blind_rows(rows)
                for filename, data in (("blind-review.json",packets),("private-review-key.json",private_key)):
                    with (out/filename).open("x",encoding="utf-8") as stream:
                        json.dump(data,stream,ensure_ascii=False,default=str)
            finally:
                await clients.close()
                retrieval.vectors.client.close()


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("split",choices=LIMITS)
    cli.add_argument("--preflight", action="store_true", help="Verify local prerequisites without dispatch or run creation.")
    cli.add_argument("--agent-validation", action="store_true")
    args = cli.parse_args()
    try:
        if args.preflight:
            *_, retrieval, egress, credential = preflight(args.split, agent_validation=args.agent_validation)
            retrieval.vectors.client.close()
            run_name = "phase-7f-development-agent-validation" if args.agent_validation else f"phase-7f-{args.split}"
            if guard_output(PRIVATE_RUNS / run_name).exists():
                raise Denied("benchmark split run directory already exists")
            print("Local preflight passed; no provider client constructed.")
        else:
            asyncio.run(main(args.split, agent_validation=args.agent_validation))
    except Exception as error:
        print(f"Benchmark stopped ({type(error).__name__}).",file=sys.stderr)
        sys.exit(2)

