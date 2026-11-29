import argparse
import asyncio
import csv
import hashlib
import json
import random
from collections import Counter
from importlib.metadata import version
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean
from time import perf_counter
from uuid import uuid4

from app.agentic.service import INSTRUCTIONS as AGENT_PROMPT, PROMPT_VERSION
from app.api.chat import ChatRequest
from app.chat.execution import execute
from app.chat.prompts import INSTRUCTIONS, OUTPUT_FORMAT, VERSION
from app.core.config import Settings
from app.agentic.tools import make_server
from app.agentic.transport import evaluation_events
from evaluation.human import RUBRIC_VERSION
from evaluation.metrics import METRIC_VERSION, RANKED_METRICS, retrieval_stages
from evaluation.provider_gate import Denied
from evaluation.protocol import DISCOVERY, KNOWN, PRIVATE_RUNS, admit, file_hash, guard_output, publication, source_digest
from experiments.checkpoint import BudgetExceeded, estimate
from experiments.freeze_development import canonical
from experiments.prepare import index_settings

PROTOCOL_VERSION = "phase-7e-discovery-v2"


def paired_order(question_ids, seed, limit=None):
    ids = sorted(question_ids)
    random.Random(seed).shuffle(ids)
    return [{"question_id": question_id, "modes": ["standard", "agent"] if index % 2 == 0
             else ["agent", "standard"]} for index, question_id in enumerate(ids[:limit])]


async def run_dataset(dataset, documents, state, *, scope, experiment_id, top_k, threshold,
                      concurrency, question_limit, seed, checkpoint=None, costs=None,
                      prices=None, max_requests=None, governed=None, save_row=None, agent_only=False):
    """Run offline synthetic fixtures against mock services. Live admission is disabled."""
    if getattr(state.observability, "client", None) is not None:
        raise ValueError("External evaluation telemetry is disabled.")
    if governed is not None:
        governed.verify_run(dataset, state, scope, concurrency)
    elif (not dataset.synthetic or hasattr(state.chat, "llm") or hasattr(state.agent, "client")):
        raise ValueError("External processing and real benchmark execution are disabled in Phase 7E.2.")
    if agent_only and (governed is None or not governed.agent_validation):
        raise Denied("Agent-only evaluation requires the validation configuration")
    if not 1 <= top_k <= 8 or not -1 <= threshold <= 1 or not 1 <= concurrency <= 8:
        raise ValueError("Explicit supported top-k, threshold and concurrency are required.")
    scope_snapshot = {**asdict(scope), "hashes": list(scope.hashes)}
    if checkpoint and checkpoint.data["snapshot"].get("retrieval_scope") != scope_snapshot:
        raise ValueError("Checkpoint retrieval scope differs from the declared scope.")
    mapping = scope.bind(documents)
    for question in dataset.questions:
        scope.sources(question, mapping)
    questions = {question.id: question for question in dataset.questions}
    order = paired_order(questions, seed, question_limit)
    if checkpoint:
        stored_order = checkpoint.data["snapshot"].get("paired_order")
        if stored_order != order:
            raise ValueError("Checkpoint paired order differs from the declared plan.")
        order = stored_order
    semaphore = asyncio.Semaphore(concurrency)
    hashes = {str(item["id"]): key for key, item in documents.items()}

    async def evaluate(question, mode):
        key = f"{question.id}:{mode}"
        previous = checkpoint.data["rows"].get(key) if checkpoint else None
        if previous:
            return previous
        if checkpoint and key in checkpoint.data["attempts"]:
            raise ValueError("An unfinished attempt cannot be replayed implicitly.")
        async with semaphore:
            attempt_id = uuid4().hex
            correlation = dict(run_id=experiment_id, question_id=question.id, split=scope.split,
                               dataset_version=dataset.version, dataset_sha256=scope.dataset_hash,
                               mode=mode, attempt_id=attempt_id, request_id=None, trace_id=None)
            if checkpoint:
                try:
                    checkpoint.reserve(key, costs[mode], max_requests=max_requests)
                except BudgetExceeded:
                    return {
                        "question_id": question.id, "mode": mode, "status": "budget_blocked",
                        "annotation": question.model_dump(mode="json"), "judged": {},
                        "correlation": correlation, "split": scope.split, "scope": scope.condition,
                    }
                print(f"Running {key}", flush=True)
            row = await evaluate_reserved(question, mode, correlation)
            if prices and (row.get("result", {}).get("token_usage")):
                usage = row["result"]["token_usage"]
                row["observed_generation_estimate_usd"] = estimate(
                    usage["input_tokens"], usage["output_tokens"], prices[0], prices[1],
                )
            if checkpoint:
                checkpoint.complete(key, row)
            return row

    async def evaluate_reserved(question, mode, correlation):
        started = perf_counter()
        body = ChatRequest(question=question.question, top_k=top_k, score_threshold=threshold,
                           document_ids=scope.sources(question, mapping))
        row = {"question_id": question.id, "mode": mode, "split": scope.split, "scope": scope.condition,
               "correlation": correlation, "annotation": question.model_dump(mode="json"), "judged": {}}
        events = []
        token = evaluation_events.set(events)
        try:
            from contextlib import nullcontext
            with governed.mode(question.id, mode, events) if governed else nullcontext():
                result, http_status = await execute(
                    mode, state.settings, state.observability, state.chat, state.agent, body,
                )
            row.update(result=result, status=result["status"], http_status=http_status)
            correlation.update(request_id=result.get("request_id"), trace_id=result.get("trace_id"))
            if result["status"] not in {"answered", "insufficient_evidence", "failed"}:
                row.update(status="failed", error="unexpected_outcome")
            elif not correlation["request_id"]:
                row.update(status="failed", error="missing_request_correlation")
            elif result.get("error"):
                row["error"] = result["error"]["code"]
            elif result["status"] == "answered" and not (result.get("answer") or "").strip():
                row.update(status="failed", error="incomplete_answer")
        except Denied:
            if save_row:
                save_row({**row, "status": "budget_or_provider_blocked", "total_ms": (perf_counter()-started)*1000})
            raise
        except asyncio.CancelledError:
            row.update(status="cancelled", error="cancelled", total_ms=(perf_counter() - started) * 1000)
            if checkpoint:
                checkpoint.complete(f"{question.id}:{mode}", row)
            raise
        except Exception as exc:
            row.update(status="failed", error=getattr(exc, "code", type(exc).__name__))
            correlation.update(request_id=getattr(exc, "request_id", None), trace_id=getattr(exc, "trace_id", None))
        finally:
            evaluation_events.reset(token)
        row["total_ms"] = (perf_counter() - started) * 1000
        row["request_id"] = correlation["request_id"]
        row["trace_status"] = "linked" if correlation["trace_id"] else "unavailable"
        if mode == "agent":
            row["agent_execution_ms"] = row["total_ms"]
            cited = {source["citation_id"] for source in row.get("result", {}).get("citations", [])}
            row["tool_events"] = [
                {**event, "attempt_id": correlation["attempt_id"],
                 "usable_evidence": bool(event.get("offered")),
                 "cited_ids": [source["citation_id"] for source in event.get("offered", [])
                               if source["citation_id"] in cited]}
                for event in events
            ]
            row["tool_ms"] = sum(event["duration_ms"] for event in events) if events else None
            row["retrieval_call_count"] = (sum(event["tool"] == "search_documents" for event in events)
                                           if events else None)
        elif "result" in row:
            row["retrieval_call_count"] = 1
        if row["status"] != "failed":
            scoring = perf_counter()
            row["retrieval_stages"], row["retrieval"] = retrieval_stages(
                result, mode, events, question.evidence, hashes, top_k,
            )
            row["offline_scoring_ms"] = (perf_counter() - scoring) * 1000
        return row

    async def evaluate_pair(pair):
        return [await evaluate(questions[pair["question_id"]], mode) for mode in pair["modes"]]

    if governed:
        rows = []
        for pair in order:
            for mode in pair["modes"]:
                if agent_only and mode != "agent":
                    continue
                row = await evaluate(questions[pair["question_id"]], mode)
                rows.append(row)
                if save_row:
                    save_row(row)
        return rows
    groups = await asyncio.gather(*(evaluate_pair(pair) for pair in order))
    return [row for group in groups for row in group]


def export(output: Path, snapshot, rows, *, existing=False, root=PRIVATE_RUNS):
    scopes = {(row["scope"], row["split"]) for row in rows}
    if len(scopes) > 1:
        raise ValueError("A result publication must contain only one scope and split.")
    if scopes:
        condition, split = next(iter(scopes))
        expected = snapshot.get("retrieval_scope", {"condition": condition, "split": split})
        if (expected.get("condition"), expected.get("split")) != (condition, split):
            raise ValueError("Result rows disagree with the declared scope and split.")
        snapshot = {**snapshot, "retrieval_scope": expected}
    with publication(output, existing=existing, root=root) as staged:
        _write_results(staged, snapshot, rows)


def _write_results(output, snapshot, rows):
    summary = {}
    for mode in ("standard", "agent"):
        matching = [row for row in rows if row["mode"] == mode]
        values = {}
        for row in matching:
            metrics = {**row.get("retrieval", {}), **{key: value["score"] for key, value in row["judged"].items()}}
            for key, value in metrics.items():
                values.setdefault(key, [])
                if value is not None:
                    values[key].append(value)
        summary[mode] = {
            "status_counts": dict(Counter(row["status"] for row in matching)),
            "judge_status_counts": dict(Counter(
                item["status"] for row in matching for item in row["judged"].values()
            )),
            "metrics": {key: {"mean": mean(items) if items else None, "n": len(items)}
                        for key, items in values.items()},
        }
    with (output / "results.json").open("w", encoding="utf-8") as file:
        json.dump({"configuration": snapshot, "summary": summary, "results": rows}, file,
                  indent=2, ensure_ascii=False, default=str)
    with (output / "results.csv").open("w", encoding="utf-8", newline="") as file:
        metrics = [
            *RANKED_METRICS,
            "faithfulness", "answer_relevancy", "contextual_precision", "contextual_recall", "contextual_relevancy",
        ]
        fields = ["question_id", "mode", "split", "scope", "status", "http_status", "trace_id", "retrieval_ms",
                  "generation_ms", "total_ms", "input_tokens", "output_tokens", "tool_call_count",
                  "observed_generation_estimate_usd",
                  "reported_judge_estimate_usd", "judge_calls_with_usage",
                  *metrics, "raw_json"]
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            result = row.get("result", {})
            writer.writerow({
                **{key: row.get(key) for key in (
                    "question_id", "mode", "split", "scope", "status", "http_status", "observed_generation_estimate_usd",
                    "reported_judge_estimate_usd",
                )},
                "judge_calls_with_usage": row.get("judge_usage", {}).get("calls_with_usage"),
                **{key: result.get(key, row.get(key)) for key in (
                    "trace_id", "retrieval_ms", "generation_ms", "total_ms", "tool_call_count",
                )},
                **(result.get("token_usage") or {}),
                **row.get("retrieval", {}),
                **{key: item["score"] for key, item in row["judged"].items()},
                "raw_json": json.dumps(row, ensure_ascii=False, default=str),
            })


def bounded(lo, hi):
    def read(value):
        number = int(value)
        if not lo <= number <= hi:
            raise argparse.ArgumentTypeError(f"Expected {lo} through {hi}.")
        return number
    return read


async def main(args):
    if args.live or args.judge or args.seed_fixtures:
        raise ValueError("Live, judge and fixture-seeding execution are disabled pending authorization.")
    if args.output:
        guard_output(args.output)
    if not -1 <= args.threshold <= 1:
        raise ValueError("Threshold must be between -1 and 1.")
    dataset, corpus, scope = admit(args.dataset, args.combined, args.corpus_manifest,
                                    args.development_ids, args.scope, args.dataset_split)
    settings = index_settings(Settings(_env_file=None, **({"llm_model": args.model} if args.model else {})),
                              corpus, args.chunk_size, args.chunk_overlap)
    tools = await make_server(None, None, None, args.top_k, args.threshold).list_tools()
    schemas = [{"name": t.name, "input": t.inputSchema, "output": t.outputSchema,
                "description": t.description} for t in tools]
    return dict(
        status="offline_plan", protocol_version=PROTOCOL_VERSION,
        dataset_version=dataset.version, retrieval_scope=asdict(scope),
        combined_sha256=file_hash(args.combined), corpus_manifest_sha256=file_hash(args.corpus_manifest),
        index=settings.experiment_index, collection=settings.qdrant_collection,
        source_sha256=source_digest(Path(__file__).resolve().parents[1]),
        model=settings.llm_model, judge_model=args.judge_model, top_k=args.top_k, threshold=args.threshold,
        dependency_versions={p:version(p) for p in (
            "openai","openai-agents","mcp","langfuse","deepeval","sentence-transformers","torch",
            "fastapi","pydantic","pymupdf","httpx")},
        prompt_sha256={VERSION:hashlib.sha256((INSTRUCTIONS+json.dumps(OUTPUT_FORMAT, sort_keys=True)).encode()).hexdigest(),
                       PROMPT_VERSION:hashlib.sha256(AGENT_PROMPT.encode()).hexdigest()},
        tool_schema_sha256=hashlib.sha256(canonical(schemas)).hexdigest(),
        model_limits={key:getattr(settings,key) for key in (
            "llm_temperature","llm_max_output_tokens","llm_timeout_seconds","llm_retries",
            "chat_context_tokens","agent_max_turns","agent_max_tool_calls","agent_tool_timeout_seconds","agent_timeout_seconds")},
        metric_version=METRIC_VERSION, rubric_version=RUBRIC_VERSION,
        concurrency=args.concurrency, seed=args.seed, paired_order=paired_order((q.id for q in dataset.questions), args.seed),
        run_started_utc=None, plan_created_utc=datetime.now(timezone.utc).isoformat(),
        budget_status="unapproved; pricing, provider attempt integration and independent ceiling required",
        privacy_policy="offline-only; external processing and Cloud tracing disabled",
    )


def cli():
    parser = argparse.ArgumentParser(description="Validate and describe a frozen split offline without starting services.")
    parser.add_argument("dataset", type=Path)
    for name in ("combined", "corpus-manifest", "development-ids"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--scope", choices=(DISCOVERY, KNOWN), required=True)
    parser.add_argument("--dataset-split", choices=("development", "held-out"), required=True)
    parser.add_argument("--top-k", type=bounded(1, 8), required=True)
    parser.add_argument("--threshold", type=float, required=True)
    parser.add_argument("--chunk-size", type=bounded(1, 200000), required=True)
    parser.add_argument("--chunk-overlap", type=bounded(0, 200000), required=True)
    parser.add_argument("--concurrency", type=bounded(1, 8), default=1)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--model")
    parser.add_argument("--judge-model", default="gpt-4.1-mini")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--dry-run", action="store_true", help="Offline planning is always used.")
    for flag in ("live", "judge", "seed-fixtures"):
        parser.add_argument(f"--{flag}", action="store_true", help="Disabled pending authorization.")
    try:
        print(json.dumps(asyncio.run(main(parser.parse_args())), indent=2, ensure_ascii=False))
    except (ValueError, OSError, KeyError) as exc:
        parser.exit(2, f"{exc}\n")


if __name__ == "__main__":
    cli()
