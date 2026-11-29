import asyncio
from dataclasses import replace
from uuid import uuid4

import pytest

from evaluation.attempts import AttemptLedger, ProviderTerms
from evaluation.human import HumanRating, RUBRIC_VERSION, record_rating
from evaluation.metrics import retrieval_scores, retrieval_stages
from evaluation.protocol import DISCOVERY, KNOWN, RetrievalScope, guard_output
from evaluation.runner import export, paired_order
from experiments.checkpoint import BudgetExceeded, Checkpoint
from experiments.report import paired, summaries


def test_scope_rejects_foreign_store_and_known_document_condition_is_explicit():
    from types import SimpleNamespace

    ids = {key: {"id": str(uuid4())} for key in ("a", "b")}
    scope = RetrievalScope(DISCOVERY, "development", ("a", "b"), "fixture")
    with pytest.raises(ValueError, match="cross-split"):
        scope.bind({**ids, "c": {"id": str(uuid4())}})
    mapping = scope.bind(ids)
    question = SimpleNamespace(documents=["a"])
    assert scope.sources(question, mapping) == list(mapping.values())
    assert replace(scope, condition=KNOWN).sources(question, mapping) == [mapping["a"]]
    with pytest.raises(ValueError, match="crosses"):
        scope.sources(SimpleNamespace(documents=["foreign"]), mapping)


def test_output_boundary_and_atomic_export(tmp_path, monkeypatch):
    root = tmp_path / "runs"
    dest = root / "trial"
    for unsafe in (tmp_path / "frozen", root / ".." / "frozen", root / "NUL", root / "nested" / "trial"):
        with pytest.raises(ValueError):
            guard_output(unsafe, root=root)

    def interrupted(output, *_):
        (output / "partial").touch()
        raise OSError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr("evaluation.runner._write_results", interrupted)
        with pytest.raises(OSError):
            export(dest, {}, [], root=root)
    assert not dest.exists()
    export(dest, {}, [], root=root)
    with pytest.raises(ValueError):
        export(dest, {}, [], root=root)


def ledger(path, *, resume=False, cap=1, attempt_limit=4, timeout=0.02):
    checkpoint = Checkpoint(path, {"index": "fixture"}, cap, resume=resume)
    terms = ProviderTerms("mock-model", 1000, 1000, "synthetic fixture", "fixture date", 100, 100, False)
    return AttemptLedger(checkpoint, dict.fromkeys(("standard", "agent_initial", "agent_continuation"), terms),
                         max_attempts=attempt_limit, max_agent_turns=2, max_retries=1, concurrency=1,
                         timeout=timeout)


def test_provider_retries_turns_caps_and_missing_usage(tmp_path):
    attempts = ledger(tmp_path / "checkpoint.json")
    bounds = dict(input_bound=10, output_limit=10)
    with pytest.raises(ValueError, match="pricing"):
        attempts.reserve("unpriced", "judge", "judge", **bounds)
    with pytest.raises(ValueError, match="temperature"):
        attempts.reserve("temperature", "op", "standard", temperature=0, **bounds)
    attempts.reserve("first", "op", "agent_initial", **bounds)
    with pytest.raises(ValueError, match="Duplicate"):
        attempts.reserve("first", "op", "agent_initial", **bounds)
    with pytest.raises(ValueError, match="preceding"):
        attempts.reserve("early", "op", "agent_continuation", turn=2, **bounds)
    attempts.finish("first", "known_failed")
    attempts.reserve("retry", "op", "agent_initial", retry=1, **bounds)
    attempts.finish("retry", "completed")
    assert attempts.rows["retry"]["usage"] is None
    attempts.reserve("next", "op", "agent_continuation", turn=2, **bounds)
    attempts.finish("next", "completed", {"input_tokens": 3, "output_tokens": 2})
    with pytest.raises(BudgetExceeded, match="turn"):
        attempts.reserve("loop", "op", "agent_continuation", turn=3, **bounds)
    attempts.reserve("last", "other", "standard", **bounds)
    with pytest.raises(BudgetExceeded, match="attempt limit"):
        attempts.reserve("excess", "extra", "standard", **bounds)
    with pytest.raises(BudgetExceeded, match="spend"):
        ledger(tmp_path / "low.json", cap=0.01).reserve("first", "op", "standard", **bounds)


def test_provider_timeout_blocks_resume_and_subsequent_attempts(tmp_path):
    path = tmp_path / "checkpoint.json"
    attempts = ledger(path)
    bounds = dict(input_bound=10, output_limit=10)
    with pytest.raises(TimeoutError):
        asyncio.run(attempts.invoke(lambda: asyncio.sleep(1), "started", "op", "standard", **bounds))
    assert attempts.rows["started"]["status"] == "uncertain"
    with pytest.raises(ValueError, match="Uncertain"):
        attempts.reserve("other", "next", "standard", **bounds)
    with pytest.raises(ValueError, match="Uncertain"):
        ledger(path, resume=True)
    with pytest.raises(ValueError, match="configuration"):
        ledger(path, resume=True, cap=2)


def test_private_human_rating_keeps_corrections_and_failures_separate(tmp_path):
    run = tmp_path / "trial"
    run.mkdir()
    review_id = uuid4()
    packet = dict(review_id=str(review_id), rubric_version=RUBRIC_VERSION,
                  status="insufficient_evidence", answerable=False)
    rating = HumanRating(event_id=uuid4(), review_id=review_id, outcome="correct_abstention",
                         correctness=2, note="Explains why the sources cannot establish the requested fact.")
    path = record_rating(run, rating, packet, root=tmp_path)
    with pytest.raises(FileExistsError):
        record_rating(run, rating, packet, root=tmp_path)
    revised = rating.model_copy(update={"event_id": uuid4(), "supersedes": rating.event_id,
                                        "abstention_explanation": "adequate"})
    assert record_rating(run, revised, packet, root=tmp_path) != path
    assert HumanRating.model_validate_json(path.read_bytes()) == rating
    with pytest.raises(ValueError, match="contradicts"):
        record_rating(run, rating, {**packet, "status": "failed"}, root=tmp_path)


def test_retrieval_stages_preserve_missing_and_partial_coverage():
    from types import SimpleNamespace

    reference = SimpleNamespace(document="sha", page=1, start=0, end=10)
    first = dict(document_id="doc", page_number=1, char_start=0, char_end=5)
    later = dict(first, char_start=5, char_end=10, citation_id=1)
    events = [dict(tool="search_documents", status="ok", retrieved=[hit]) for hit in (first, later)]
    stages, ranked = retrieval_stages(dict(evidence=[later], citations=[later]), "agent", events,
                                      [reference], {"doc": "sha"}, 5)
    assert ranked["gold_span_coverage_at_k"] == 0
    assert stages["cumulative_search"]["gold_span_coverage"] == 1
    assert stages["cumulative_search"]["all_required_evidence"] is None
    assert stages["offered"]["gold_span_coverage"] == 0
    assert stages["cited"]["gold_physical_page_coverage"] == 1
    missing, _ = retrieval_stages({}, "agent", [], [reference], {}, 5)
    assert all(stage["gold_span_coverage"] is None for stage in missing.values())


def test_failed_and_interrupted_rows_stay_in_reporting_denominators():
    rows = [dict(mode="standard", status=status, annotation={}) for status in
            ("answered", "failed", "interrupted", "cancelled", "budget_blocked", "insufficient_evidence")]
    summary = summaries(rows)["standard:all"]
    assert summary["total"] == 6
    assert summary["error_rate"] == 4 / 6
    assert summary["abstention_rate"] == 1 / 6
    assert summary["metrics"]["gold_span_coverage_at_k"]["missing"] == 6


def test_gold_overlap_excludes_alternative_without_declaring_it_irrelevant():
    from types import SimpleNamespace

    refs = [SimpleNamespace(document="sha", page=2, start=start, end=end)
            for start, end in ((1, 4), (7, 10))]
    alternative = dict(document_id="alternative", page_number=2, char_start=1, char_end=10)
    fragment = dict(document_id="gold", page_number=2, char_start=2, char_end=4)
    hashes = {"gold": "sha", "alternative": "other-sha"}
    assert retrieval_scores([alternative, fragment], refs, hashes, 2) == {
        "gold_overlap_fraction_at_k": 0.5, "gold_span_coverage_at_k": 0,
        "gold_hit_rate_at_k": 1, "first_gold_hit_reciprocal_rank_at_k": 0.5,
    }
    discontiguous = [dict(fragment, char_start=ref.start, char_end=ref.end) for ref in refs]
    assert retrieval_scores(discontiguous, refs, hashes, 2)["gold_span_coverage_at_k"] == 1
    assert set(retrieval_scores([alternative], [], hashes, 2).values()) == {None}
    assert set(retrieval_scores(None, refs, hashes, 2).values()) == {None}


@pytest.mark.parametrize("size", [16, 34])
def test_balanced_paired_plan_is_stable_and_does_not_drop_questions(size):
    ids = [f"fixture-{i:02}" for i in range(size)]
    plan = paired_order(ids, 0)
    assert plan == paired_order(reversed(ids), 0)
    assert plan != paired_order(ids, 1)
    assert {pair["question_id"] for pair in plan} == set(ids)
    assert sum(pair["modes"] == ["standard", "agent"] for pair in plan) == size // 2
    assert sum(pair["modes"] == ["agent", "standard"] for pair in plan) == size // 2


def test_scheduled_missing_pairs_and_unscored_responses_remain_visible():
    rows = [dict(question_id="one", mode="standard", status="answered")]
    schedule = {"one", "two"}
    summary = summaries(rows, schedule)["standard:all"]
    assert (summary["scheduled"], summary["attempted"], summary["unscored_responses"]) == (2, 1, 1)
    assert summary["human_outcomes"]["correct_abstention"] is None
    assert paired(rows, [], scheduled=schedule)["gold_span_coverage_at_k"]["missing_pairs"] == 2


def test_local_tool_events_capture_scope_and_provenance_without_text(monkeypatch):
    from agents.mcp import MCPServerStreamableHttp

    from app.agentic.transport import DocumentConnection, evaluation_events, tool_result
    from app.core.config import Settings

    document_id = uuid4()
    source = dict(source_id="source", document_id=str(document_id), filename="fixture.pdf",
                  page_number=2, chunk_index=0, char_start=0, char_end=6, text="secret", score=0.9)

    async def search(*_):
        return tool_result(dict(sources=[source], top_k=5, retrieval_ms=0.1))

    monkeypatch.setattr(MCPServerStreamableHttp, "call_tool", search)
    connection = DocumentConnection(None, Settings(_env_file=None), frozenset({document_id}))
    events = []
    token = evaluation_events.set(events)
    try:
        assert not asyncio.run(connection.call_tool("search_documents", {"query": "private query"})).isError
        source["document_id"] = str(uuid4())
        assert asyncio.run(connection.call_tool("search_documents", {"query": "private query"})).isError
    finally:
        evaluation_events.reset(token)
    assert [event["status"] for event in events] == ["ok", "failed"]
    assert events[0]["offered"][0]["citation_id"] == 1
    assert events[0]["retrieved"][0]["page_number"] == 2
    assert "secret" not in str(events) and "private query" not in str(events)
