import asyncio
import json
import os
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core.config import Settings
from app.core.observability import Observability
from app.retrieval.vectors import CollectionConflict, QdrantStore
from evaluation.dataset import load, resolve
from evaluation.runner import paired_order, run_dataset
from evaluation.protocol import DISCOVERY, RetrievalScope
from experiments.checkpoint import BudgetExceeded, Checkpoint, estimate, lock_run
from experiments.corpus import import_manifest, validate
from experiments.prepare import index_settings, prepare
from experiments.report import generate, paired
from experiments.review import approved_dataset, proposals

FIXTURES = Path(__file__).resolve().parents[2] / "evaluation" / "fixtures"


@pytest.fixture
def corpus():
    return import_manifest("test-corpus", [
        {"id": path.stem, "filename": path.name, "source": "synthetic fixture",
         "license": "test fixture", "privacy": "public"}
        for path in sorted(FIXTURES.glob("*.pdf"))
    ], FIXTURES)


def test_corpus_integrity_and_config_isolation(corpus, tmp_path, monkeypatch):
    import shutil

    validate(corpus, FIXTURES)
    for item in corpus.documents:
        shutil.copy(FIXTURES / item.filename, tmp_path / item.filename)
    item = corpus.documents[0]
    path = tmp_path / item.filename
    path.write_bytes(path.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="differs"):
        validate(corpus, tmp_path)
    monkeypatch.setattr("experiments.prepare.WORK", tmp_path / "isolated")
    base = Settings(_env_file=None, storage_dir=tmp_path / "user-data")
    first = index_settings(base, corpus, 300, 50)
    second = index_settings(base, corpus, 500, 100)
    assert first.storage_dir != second.storage_dir
    assert first.qdrant_collection != second.qdrant_collection
    assert not base.storage_dir.exists()
    store = QdrantStore(first, first.experiment_index["embedding"])
    with store.client:
        monkeypatch.setattr(store, "_request", lambda *args, **kwargs: {
            "config": {"params": {"vectors": store.vector_config}, "metadata": {
                "embedding": store.embedding, "experiment": second.experiment_index,
            }}
        })
        with pytest.raises(CollectionConflict):
            store.ensure(create=False)


def test_review_approval_and_evidence(corpus, tmp_path, monkeypatch):
    from app.documents.store import DocumentStore

    monkeypatch.setattr("experiments.prepare.WORK", tmp_path / "isolated")
    settings = prepare(Settings(_env_file=None), corpus, FIXTURES, 18, 4)
    store = DocumentStore(settings.storage_dir)
    drafts = proposals(corpus, FIXTURES, "questions-v1")
    assert all(row["review_status"] == "draft" for row in drafts)
    row = drafts[0]
    row.update(review_status="human_reviewed", expected_answer="Forty.", review_note="Checked source page.")
    review = {"version": "questions-v1", "corpus_version": corpus.version, "questions": drafts}
    with pytest.raises(ValueError, match="incomplete approval"):
        approved_dataset(review, corpus, store)
    row["evidence"][0]["verification_status"] = "verified"
    drafts[-1]["review_status"] = "rejected"
    approved = approved_dataset(review, corpus, store)
    assert len(approved.questions) == 1 and approved.questions[0].evidence[0].id.endswith(":1:0:40")
    with pytest.raises(ValueError, match="distribution"):
        approved_dataset(review, corpus, store, official=True)
    row["evidence"][0]["text"] = "x" * row["evidence"][0]["end"]
    with pytest.raises(ValueError, match="does not match"):
        approved_dataset(review, corpus, store)


def test_resume_and_budget(tmp_path):
    snapshot = {"model": "test"}
    path = tmp_path / "run"
    with lock_run(path, resume=False):
        journal = Checkpoint(path / "checkpoint.json", snapshot, 1)
        journal.reserve("first", 0.4, max_requests=2)
        journal.complete("first", {"status": "answered"})
        journal.reserve("interrupted", 0.4, max_requests=2)
    with lock_run(path, resume=True):
        resumed = Checkpoint(path / "checkpoint.json", snapshot, 1, resume=True)
        assert resumed.data["rows"]["first"]["status"] == "answered"
        with pytest.raises(BudgetExceeded, match="request"):
            resumed.reserve("interrupted", 0.1, max_requests=2)
        with pytest.raises(BudgetExceeded, match="spend"):
            resumed.reserve("judge", 0.3, judge=True)
        with pytest.raises(ValueError, match="configuration"):
            Checkpoint(path / "checkpoint.json", {"model": "changed"}, 2, resume=True)
    assert estimate(1_000_000, 0, 2, 0) == 2
    with pytest.raises(ValueError):
        estimate(1, 1, float("nan"), 0)


def test_reports_keep_missing_and_failed_rows(tmp_path):
    rows = [
        {"question_id": "q1", "mode": "standard", "status": "answered", "retrieval": {"gold_span_coverage_at_k": 0.5}},
        {"question_id": "q1", "mode": "agent", "status": "failed"},
        {"question_id": "q2", "mode": "agent", "status": "insufficient_evidence",
         "annotation": {"answerable": False}},
    ]
    source = tmp_path / "results.json"
    source.write_text(json.dumps({"configuration": {"top_k": 5}, "results": rows}), encoding="utf-8")
    target = tmp_path / "report"
    generate([source], target, root=tmp_path)
    report = json.loads((target / "summary.json").read_text(encoding="utf-8"))
    assert report["runs"]["run_1"]["summary"]["agent:all"]["error_rate"] == 0.5
    assert report["runs"]["run_1"]["summary"]["agent:all"]["metrics"]["gold_span_coverage_at_k"]["missing"] == 2
    assert paired(rows[:1], rows[1:])["gold_span_coverage_at_k"]["paired_n"] == 0
    assert (target / "summary.csv").is_file()


def test_resume_skips_completed_modes(corpus, tmp_path, monkeypatch):
    monkeypatch.setattr("experiments.prepare.WORK", tmp_path / "isolated")
    from app.documents.store import DocumentStore

    settings = prepare(Settings(_env_file=None), corpus, FIXTURES, 300, 50)
    dataset = load(FIXTURES / "dataset.json")
    dataset.questions = dataset.questions[:1]
    documents = resolve(dataset, DocumentStore(settings.storage_dir), require_indexed=False)
    calls = []

    def standard(*args):
        calls.append("standard")
        return {"status": "answered", "answer": "Synthetic fixture"}

    async def agent(*args):
        calls.append("agent")
        return {"status": "insufficient_evidence", "evidence": []}, 200

    state = SimpleNamespace(settings=settings, observability=Observability(settings),
                            chat=SimpleNamespace(ask=standard), agent=SimpleNamespace(ask=agent))
    path = tmp_path / "checkpoint.json"
    scope = RetrievalScope(DISCOVERY, "development", tuple(documents), "a" * 64)
    snapshot = {"retrieval_scope": dict(condition=scope.condition, split=scope.split,
                                        hashes=list(scope.hashes), dataset_hash=scope.dataset_hash),
                "paired_order": paired_order([dataset.questions[0].id], 1)}
    journal = Checkpoint(path, snapshot, 2)
    key = f"{dataset.questions[0].id}:standard"
    journal.reserve(key, 0.5)
    journal.complete(key, {"question_id": dataset.questions[0].id, "mode": "standard", "status": "answered", "judged": {}})
    resumed = Checkpoint(path, snapshot, 2, resume=True)
    rows = asyncio.run(run_dataset(dataset, documents, state, scope=scope, experiment_id="resume", top_k=3,
                                   threshold=0.3, concurrency=2, question_limit=1, seed=1,
                                   checkpoint=resumed, costs={"standard": 0.5, "agent": 1}, max_requests=2))
    assert calls == ["agent"] and len(rows) == 2
    assert resumed.data["reserved_usd"] == 1.5
    with pytest.raises(ValueError, match="scope differs"):
        asyncio.run(run_dataset(dataset, documents, state, scope=replace(scope, split="held-out"),
                                experiment_id="resume", top_k=3, threshold=0.3, concurrency=1,
                                question_limit=1, seed=1, checkpoint=resumed))
    with pytest.raises(ValueError, match="paired order differs"):
        asyncio.run(run_dataset(dataset, documents, state, scope=scope, experiment_id="resume", top_k=3,
                                threshold=0.3, concurrency=2, question_limit=0, seed=1, checkpoint=resumed))


def test_chart_generation_uses_provided_result_file(tmp_path):
    pytest.importorskip("matplotlib")
    path = tmp_path / "temporary-test-results.json"
    rows = [{
        "question_id": "test", "mode": "standard", "status": "answered",
        "retrieval": {"gold_span_coverage_at_k": 0.5, "gold_overlap_fraction_at_k": 0.5},
        "judged": {"faithfulness": {"score": 0.5, "status": "ok"}},
        "result": {"retrieval_ms": 2, "generation_ms": 4, "total_ms": 8},
    }]
    path.write_text(json.dumps({"configuration": {"top_k": 3}, "results": rows}), encoding="utf-8")
    output = tmp_path / "temporary-test-plots"
    generate([path], output, charts=True, root=tmp_path)
    assert len(list(output.glob("*.png"))) == 5
    assert (output / "report.md").exists()


@pytest.mark.skipif(not os.getenv("QDRANT_TEST_URL"), reason="Set QDRANT_TEST_URL for live Qdrant")
def test_live_experiment_metadata_isolation(corpus):
    from uuid import uuid4

    corpus.version = f"test-{uuid4().hex}"
    base = Settings(_env_file=None, qdrant_url=os.environ["QDRANT_TEST_URL"])
    config = index_settings(base, corpus, 300, 50)
    vectors = QdrantStore(config, config.experiment_index["embedding"])
    with vectors.client:
        try:
            assert vectors.ensure()
            unscoped = QdrantStore(base.model_copy(update={"qdrant_collection": config.qdrant_collection}),
                                   vectors.embedding)
            with unscoped.client, pytest.raises(CollectionConflict):
                unscoped.ensure(create=False)
        finally:
            vectors.client.delete(vectors.path).raise_for_status()
