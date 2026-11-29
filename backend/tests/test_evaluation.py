import asyncio
import csv
import json
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.chat.llm import ChatError
from app.core.config import Settings
from app.core.observability import Observability
from app.documents.service import DocumentService
from evaluation.dataset import Dataset, load, resolve
from evaluation.metrics import judge_metrics, retrieval_scores
from evaluation.runner import export, run_dataset
from evaluation.protocol import DISCOVERY, RetrievalScope

FIXTURES = Path(__file__).resolve().parents[2] / "evaluation" / "fixtures"


@pytest.fixture
def corpus(tmp_path):
    service = DocumentService(Settings(_env_file=None, storage_dir=tmp_path, chunk_size=18, chunk_overlap=4))
    service.store.initialize()
    for path in FIXTURES.glob("*.pdf"):
        with path.open("rb") as stream:
            service.upload(stream, path.name, path.stat().st_size)
    return service.store, load(FIXTURES / "dataset.json")


def test_fixture_validates_across_ingestion_chunk_boundaries(corpus):
    store, dataset = corpus
    assert len(resolve(dataset, store, require_indexed=False)) == 2
    with pytest.raises(ValueError, match="not indexed"):
        resolve(dataset, store)
    broken = dataset.model_copy(deep=True)
    broken.questions[0].evidence[0].text = "x" * broken.questions[0].evidence[0].end
    with pytest.raises(ValueError, match="evidence does not match"):
        resolve(broken, store, require_indexed=False)


def test_dataset_rejects_duplicate_ids_and_unreviewed_records(corpus):
    store, dataset = corpus
    raw = dataset.model_dump()
    raw["questions"].append(raw["questions"][0])
    with pytest.raises(ValidationError, match="unique"):
        Dataset.model_validate(raw)
    dataset.questions[0].review_status = "draft"
    with pytest.raises(ValueError, match="review required"):
        resolve(dataset, store, require_indexed=False)


def test_rank_metrics_use_spans_and_distinguish_undefined(corpus):
    _, dataset = corpus
    reference = dataset.questions[0].evidence[0]
    document = str(uuid4())
    hits = [
        {"document_id": document, "page_number": 2, "char_start": 0, "char_end": reference.end},
        {"document_id": document, "page_number": 1, "char_start": 0, "char_end": 20},
        {"document_id": document, "page_number": 1, "char_start": 19, "char_end": reference.end},
    ]
    hashes = {document: reference.document}
    assert retrieval_scores(hits, [reference], hashes, 2) == {
        "gold_overlap_fraction_at_k": 0.5, "gold_span_coverage_at_k": 0.0, "gold_hit_rate_at_k": 1.0, "first_gold_hit_reciprocal_rank_at_k": 0.5,
    }
    assert retrieval_scores(hits, [reference], hashes, 3)["gold_span_coverage_at_k"] == 1.0
    assert set(retrieval_scores(hits, [], hashes, 3).values()) == {None}


def test_both_modes_exports_and_failures(corpus, tmp_path):
    store, dataset = corpus
    documents = resolve(dataset, store, require_indexed=False)
    first = dataset.questions[0]
    dataset.questions[0] = first.model_copy(update={"documents": [first.evidence[0].document]})
    calls = []

    def standard(question, top_k, ids, threshold, conversation):
        calls.append(("standard", question, ids))
        if question == dataset.questions[0].question:
            raise ChatError(504, "llm_timeout", "Not for export")
        return {"status": "insufficient_evidence", "answer": "No evidence", "evidence": []}

    async def agent(question, ids, top_k, threshold, conversation):
        calls.append(("agent", question, ids))
        return {"status": "answered", "answer": "fixture", "evidence": [], "tools": []}, 200

    settings = Settings(_env_file=None)
    observability = Observability(settings)
    request = observability.request

    @contextmanager
    def synthetic_trace(mode, **kwargs):
        with request(mode, **kwargs) as (request_id, _, observation):
            yield request_id, f"synthetic-{request_id}" if mode == "agent" else None, observation

    observability.request = synthetic_trace
    state = SimpleNamespace(settings=settings, observability=observability,
                            chat=SimpleNamespace(ask=standard), agent=SimpleNamespace(ask=agent))
    scope = RetrievalScope(DISCOVERY, "development", tuple(documents), "a" * 64)
    rows = asyncio.run(run_dataset(dataset, documents, state, scope=scope, experiment_id="test",
                                   top_k=3, threshold=0.3, concurrency=2, question_limit=4, seed=5))
    assert len(rows) == 8
    assert len({(mode, question) for mode, question, _ in calls}) == 8
    assert all(len(scope) == 2 for _, _, scope in calls)
    assert any(len(question.documents) == 1 for question in dataset.questions)
    assert all(set(ids) == set(scope.bind(documents).values()) for _, _, ids in calls)
    assert {question for _, question, _ in calls} == {question.question for question in dataset.questions}
    for row in rows:
        correlation = row["correlation"]
        assert correlation["request_id"]
        if row["mode"] == "agent":
            assert row["trace_status"] == "linked"
            assert correlation["trace_id"] == f"synthetic-{correlation['request_id']}"
        else:
            assert row["trace_status"] == "unavailable" and correlation["trace_id"] is None
    failure, = [row for row in rows if row["status"] == "failed"]
    assert failure["error"] == "llm_timeout" and failure["request_id"]
    output = tmp_path / "results"
    export(output, {"experiment_id": "test"}, rows, root=tmp_path)
    payload = json.loads((output / "results.json").read_text(encoding="utf8"))
    assert payload["configuration"]["experiment_id"] == "test"
    assert len(payload["results"]) == 8
    with (output / "results.csv").open(encoding="utf8", newline="") as file:
        exported = list(csv.DictReader(file))
    assert len(exported) == 8
    assert all(json.loads(row["raw_json"])["question_id"] == row["question_id"] for row in exported)
    assert "Not for export" not in str(payload)


def test_deepeval_metric_contract_and_retry(corpus, monkeypatch):
    monkeypatch.setenv("DEEPEVAL_TELEMETRY_OPT_OUT", "YES")
    metrics = pytest.importorskip("deepeval.metrics")
    from evaluation.judge import TransientJudgeError

    original = {
        key: getattr(metrics, key) for key in (
            "FaithfulnessMetric", "AnswerRelevancyMetric", "ContextualPrecisionMetric",
            "ContextualRecallMetric", "ContextualRelevancyMetric",
        )
    }
    calls = []

    class Metric:
        def __init__(self, **options):
            assert not options["async_mode"]

        def measure(self, case, **options):
            assert case.expected_output == "Twelve."
            assert case.retrieval_context == ["known evidence"]
            calls.append(case)
            if len(calls) == 1:
                raise TransientJudgeError()
            return 0.75

    for name in original:
        monkeypatch.setattr(metrics, name, Metric)
    result = judge_metrics(corpus[1].questions[0], "Twelve.", ["known evidence"], object())
    assert len(result) == 5 and result["faithfulness"]["attempts"] == 2
    assert all(value["status"] == "ok" for value in result.values())


def test_actual_deepeval_metrics_with_mocked_provider(corpus, monkeypatch):
    monkeypatch.setenv("DEEPEVAL_TELEMETRY_OPT_OUT", "YES")
    pytest.importorskip("deepeval.metrics")
    from evaluation.judge import build_judge, capture_usage, summarize_usage

    calls = []

    def parse(**options):
        schema = options["text_format"]
        values = {}
        for field in schema.model_fields:
            if field == "verdicts":
                verdict_type = schema.model_fields[field].annotation.__args__[0]
                values[field] = [{key: {"verdict": "yes", "reason": "fixture", "statement": "Twelve."}[key]
                                  for key in verdict_type.model_fields}]
            elif field in {"truths", "claims", "statements"}:
                values[field] = ["Twelve raised beds."]
            elif field == "reason":
                values[field] = "fixture"
        calls.append(options)
        usage = SimpleNamespace(input_tokens=10, output_tokens=2) if len(calls) == 1 else None
        return SimpleNamespace(output_parsed=schema.model_validate(values), usage=usage)

    monkeypatch.setattr("evaluation.judge.openai.OpenAI",
                        lambda **_: SimpleNamespace(responses=SimpleNamespace(parse=parse)))
    question = corpus[1].questions[0]
    judge = build_judge("test-only", "test-model", 30, 128, 5)
    with capture_usage() as measured:
        result = judge_metrics(question, "Twelve.", [question.evidence[0].text], judge)
    assert all(item["status"] == "ok" for item in result.values()), result
    assert len(result) == 5 and len(calls) == judge.calls
    assert summarize_usage(measured) == {
        "calls": judge.calls, "calls_with_usage": 1, "reported_tokens": {"input_tokens": 10, "output_tokens": 2},
    }
    assert summarize_usage([None])["reported_tokens"] is None
    assert all(call["store"] is False for call in calls)
    limited = build_judge("test-only", "test-model", 1, 128, 5)
    result = judge_metrics(question, "Twelve.", [question.evidence[0].text], limited)
    assert limited.calls == 1
    assert any(item.get("error") == "JudgeBudgetExceeded" and item["score"] is None
               for item in result.values())
