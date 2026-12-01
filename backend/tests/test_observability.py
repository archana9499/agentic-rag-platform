from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient

from app.chat.llm import ChatError, Generation
from app.core.config import Settings
from app.core.observability import Observability, active, span
from app.main import create_app


class Recorder:
    def __init__(self):
        self.spans = []
        self.scores = []

    @contextmanager
    def start_as_current_observation(self, name, metadata):
        entry = {"name": name, **metadata}
        self.spans.append(entry)
        yield SimpleNamespace(trace_id="1" * 32, update=lambda metadata: entry.update(metadata))

    def create_score(self, **score):
        self.scores.append(score)

    def flush(self):
        pass


def test_metadata_only_correlation_and_score_attachment(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, storage_dir=tmp_path)
    app = create_app(settings)
    recorder = Recorder()
    app.state.observability = Observability(settings, recorder)

    def search(*args):
        with span("query.embedding"):
            return {"results": [{
                "text": "PRIVATE EXCERPT.", "document_id": uuid4(), "filename": "PRIVATE FILENAME",
                "page_number": 1, "chunk_index": 0, "char_start": 0, "char_end": 16,
                "sha256": "a" * 64, "chunk_size": 100, "chunk_overlap": 10, "score": 0.9,
            }], "configuration": {}, "retrieval_ms": 1}

    monkeypatch.setattr(app.state.retrieval, "search", search)
    monkeypatch.setattr(app.state.chat.llm, "generate", lambda _: Generation(
        '{"status":"answered","claims":[{"text":"PRIVATE EXCERPT.","evidence_ids":[1],"supporting_quotes":["PRIVATE EXCERPT."]}]}', "test",
        {"input_tokens": 10, "output_tokens": 4},
    ))
    with TestClient(app) as client:
        response = client.post("/api/v1/chat", json={"question": "PRIVATE QUESTION"})
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["trace_id"] == "1" * 32 and result["request_id"] == recorder.spans[0]["request_id"]
        assert {"chat.request", "query.embedding", "context.assembly"} <= {item["name"] for item in recorder.spans}
        assert "PRIVATE" not in str(recorder.spans)
        assert recorder.spans[0]["input_tokens"] == 10 and recorder.spans[0]["citation_count"] == 1

        def fail(*args):
            raise ChatError(503, "llm_unavailable", "safe message")

        monkeypatch.setattr(app.state.chat.llm, "generate", fail)
        failure = client.post("/api/v1/chat", json={"question": "PRIVATE QUESTION"})
        assert failure.status_code == 503
        assert failure.json()["trace_id"] == result["trace_id"]
        assert recorder.spans[-3]["error_code"] == "llm_unavailable"
    assert active.get() is None
    for value in (None, 0.0):
        app.state.observability.score(result["trace_id"], "faithfulness", value,
                                      experiment_id="run", dataset_version="v1", judge_model="test")
    assert len(recorder.scores) == 1 and recorder.scores[0]["value"] == 0.0


def test_no_credentials_and_langfuse_outage(tmp_path, monkeypatch):
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    settings = Settings(_env_file=None, storage_dir=tmp_path, langfuse_enabled=True)
    assert Observability(settings).client is None
    app = create_app(settings)
    outage = SimpleNamespace(start_as_current_observation=lambda **_: (_ for _ in ()).throw(OSError("offline")))
    app.state.observability = Observability(settings, outage)
    with TestClient(app) as client:
        response = client.post("/api/v1/chat", json={"question": "A question"})
    assert response.status_code == 200 and response.json()["trace_id"] is None
    assert response.json()["status"] == "insufficient_evidence"


def test_real_langfuse_sdk_parentage_with_memory_exporter():
    from langfuse import Langfuse
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    client = Langfuse(public_key="pk-lf-test", secret_key="sk-lf-test", tracer_provider=TracerProvider(),
                      span_exporter=exporter)
    tracing = Observability(Settings(_env_file=None), client)
    try:
        with tracing.request("agent", model="test", prompt_version="v1", top_k=3, threshold=0.2) as (_, trace_id, _):
            with span("agent.execution"):
                with span("mcp.tool", tool="search_documents"):
                    pass
        tracing.flush()
        spans = {item.name: item for item in exporter.get_finished_spans()}
        assert spans["mcp.tool"].parent.span_id == spans["agent.execution"].context.span_id
        assert spans["agent.execution"].parent.span_id == spans["chat.request"].context.span_id
        assert f"{spans['mcp.tool'].context.trace_id:032x}" == trace_id
    finally:
        client.shutdown()
