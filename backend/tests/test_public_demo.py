import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from time import sleep
from unittest.mock import AsyncMock
from uuid import UUID

import httpx
import httpx2
import openai
import pymupdf
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.chat.llm import ChatError
from app.core.config import Settings
from app.core.luna import AsyncGate, MODEL, SyncGate
from app.main import create_app
from test_retrieval import FakeModel, FakeQdrant
from test_chat import claim_draft, span_id
from test_luna import counter, message, response as provider_response

ORIGIN = "http://localhost:25180"


@pytest.fixture
def public(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, storage_dir=tmp_path, public_demo=True, demo_origin=ORIGIN, llm_model=MODEL)
    app = create_app(settings)
    vectors = FakeQdrant()
    backend = app.state.retrieval
    # Reuse the vector fixture with the same public-only collection rename as production.
    def transport(request):
        path = request.url.path.replace("/aurora_public_demo_v1", "/knowledge_chunks")
        return vectors(httpx.Request(request.method, request.url.copy_with(path=path), content=request.content))

    backend.vectors.client.close()
    backend.vectors.client = httpx.Client(base_url=settings.qdrant_url, transport=httpx.MockTransport(transport))
    monkeypatch.setattr(backend.embeddings, "_load", FakeModel)
    with TestClient(app) as first:
        yield app, first, vectors


def pdf(pages=1):
    with pymupdf.open() as doc:
        for _ in range(pages):
            doc.new_page().insert_text((50, 50), "The cats are local to this workspace.")
        return doc.tobytes()


def upload(client, data):
    return client.post("/documents", files={"file": ("fixture.pdf", data, "application/pdf")}, headers={"Origin": ORIGIN})


def test_public_scope_upload_protection_and_cleanup(public):
    app, first, points = public
    second = TestClient(app)
    index = first.get("/documents")
    assert "HttpOnly" in index.headers["set-cookie"] and "SameSite=strict" in index.headers["set-cookie"]
    sample, = index.json()
    assert sample["read_only"]
    assert first.get("/openapi.json").status_code == 404
    assert first.get("/docs").status_code == 404
    assert first.get("/private/results.json").status_code == 404
    content = pdf()
    assert first.post("/documents", files={"file": ("a.pdf",content,"application/pdf")}).status_code == 403
    assert upload(first, b"invalid").status_code == 415
    assert upload(first, pdf(21)).status_code == 422
    own = upload(first, content).json()["id"]
    assert upload(first, content).status_code == 409
    assert upload(second, content).status_code == 201
    assert first.post(f"/documents/{own}/index", headers={"Origin": ORIGIN}).status_code == 200
    assert first.get(f"/documents/{own}/index/verification").json()["verified"]
    assert second.get(f"/documents/{own}").status_code == 404
    assert second.get(f"/documents/{own}/pages/1").status_code == 404
    assert second.get(f"/documents/{own}/index/verification").status_code == 404
    assert second.delete(f"/documents/{own}", headers={"Origin": ORIGIN}).status_code == 404
    for path in (f"/documents/{own}/index", f'/documents/{sample["id"]}/index'):
        assert second.post(path, headers={"Origin": ORIGIN}).status_code == 404
    assert first.delete(f'/documents/{sample["id"]}', headers={"Origin": ORIGIN}).status_code == 404
    for client, expected in ((first, [own]), (second, [])):
        response = client.post("/api/search", json={"query":"cats","document_ids":[own]}, headers={"Origin": ORIGIN})
        assert [item["document_id"] for item in response.json()["results"]] == expected

    for route in ("/api/v1/chat", "/api/v1/agent/chat"):
        response = first.post(route, json={"question":"What do we know?"}, headers={"Origin": ORIGIN})
        assert response.status_code == 503 and response.json()["code"] == "demo_ai_disabled"
    demo = app.state.demo
    owner, _ = demo.begin(first.cookies["aurora_workspace"])
    with demo.store.connect() as db:
        db.execute("UPDATE demo_sessions SET expires=0 WHERE id=?", (owner,))
    demo.cleanup()
    assert demo.store.detail(UUID(own),0,1)
    demo.end(owner)
    demo.cleanup()
    assert demo.store.detail(UUID(own),0,1) is None
    assert not any(row["payload"]["document_id"] == own for row in points.points.values())
    assert first.get("/documents").json() == [sample]


def test_budget_reservation_is_atomic_and_persistent(public):
    app, _, _ = public
    demo = app.state.demo
    demo.settings = demo.settings.model_copy(update={"demo_daily_budget_usd": 0.005})

    def reserve(_):
        try:
            return demo.reserve("owner", "peer", 1)
        except ChatError as exc:
            assert exc.code == "demo_usage_pending"

    with ThreadPoolExecutor(max_workers=5) as pool:
        admitted = [ticket for ticket in pool.map(reserve, range(5)) if ticket]
    assert len(admitted) == 1
    replacement = type(demo)(demo.settings, demo.documents, demo.retrieval)
    assert replacement.store.database == demo.store.database
    with pytest.raises(ChatError, match="earlier usage") as pending:
        replacement.reserve("different", "peer", 1)
    assert pending.value.code == "demo_usage_pending"
    replacement.reconcile(admitted[0], 0.002)
    with pytest.raises(ChatError, match="shared AI budget") as budget:
        replacement.reserve("different", "peer", 1)
    assert budget.value.code == "demo_daily_budget"

    with replacement.store.connect() as db:
        assert db.execute("SELECT actual FROM demo_usage").fetchone()[0] == 2_000_000


def test_demo_ai_scopes_both_modes_and_reports_exhaustion(public, monkeypatch):
    app, client, _ = public
    sample, = client.get("/documents").json()
    guest = TestClient(app)
    other = upload(guest, pdf()).json()["id"]
    demo = app.state.demo
    demo.settings = demo.settings.model_copy(update={"demo_live_ai": True, "demo_daily_budget_usd": 0.90})
    fake = AsyncMock(return_value=({
        "api_version": "1", "conversation_id": None, "status": "insufficient_evidence",
        "answer": "Fixture abstention.", "model": "fixture", "citations": [], "evidence": [],
        "configuration": {}, "generation_configuration": {}, "retrieval_ms": 0,
        "generation_ms": 0, "total_ms": 0, "request_id": "fixture", "prompt_version": "fixture",
        "tools": [], "tool_call_count": 0, "error": None,
        "provider_used": True, "estimated_cost_usd": 0.001,
    }, 200))
    monkeypatch.setattr("app.core.demo.execute_application", fake)
    for route in ("/api/v1/chat", "/api/v1/agent/chat"):
        response = client.post(route, json={"question": "What evidence is available?", "document_ids": [other, sample["id"]]},
                               headers={"Origin": ORIGIN})
        assert response.status_code == 200, response.text
        assert fake.await_args.args[2].document_ids == [UUID(sample["id"])]
    demo.settings = demo.settings.model_copy(update={"demo_daily_budget_usd": 0.001})
    blocked = client.post("/api/v1/agent/chat", json={"question": "What evidence is available?"}, headers={"Origin": ORIGIN})
    assert blocked.status_code == 429 and blocked.json()["code"] == "demo_daily_budget"
    assert "shared AI budget" in blocked.json()["detail"] and "midnight UTC" in blocked.json()["detail"]
    assert fake.await_count == 2


def test_compare_reserves_both_legs_and_stops_when_accounting_is_uncertain(public, monkeypatch):
    from app.core.luna import active_allowance, reservation

    app, client, _ = public
    demo = app.state.demo
    demo.settings = demo.settings.model_copy(update={"demo_live_ai": True, "demo_daily_budget_usd": 0.010})
    headers = {"Origin": ORIGIN}
    body = {"question": "How many beds?"}
    route = "/api/v1/agent/compare"
    seen = []

    async def execute(mode, state, scoped):
        seen.append(mode)
        allowance = active_allowance.get()
        if mode == "agent":
            allowance.uncertain = True
            raise ChatError(503, "fixture", "Simulated uncertain usage")
        allowance.actual = 200
        return {
            "api_version": "1", "conversation_id": None, "status": "answered",
            "answer": "Fixture [1].", "model": "fixture", "citations": [], "evidence": [],
            "configuration": {}, "generation_configuration": {}, "retrieval_ms": 0,
            "generation_ms": 0, "total_ms": 0, "request_id": "fixture",
        }, 200

    monkeypatch.setattr("app.core.demo.execute_application", execute)
    rejected = client.post(route, json=body, headers=headers)
    assert rejected.status_code == 429 and rejected.json()["code"] == "demo_daily_budget"
    assert seen == []
    demo.settings = demo.settings.model_copy(update={"demo_daily_budget_usd": 0.50})
    result = client.post(route, json=body, headers=headers)
    assert result.status_code == 200
    assert result.json()["standard"]["answer"]["status"] == "answered"
    assert result.json()["agent"]["error"]
    assert seen == ["standard", "agent"]
    with demo.store.connect() as db:
        row, = db.execute("SELECT reserved,actual,workflows FROM demo_usage")
        assert tuple(row) == (reservation(3), None, 2)
    rejected = client.post(route, json=body, headers=headers)
    assert rejected.status_code == 429 and rejected.json()["code"] == "demo_usage_pending"
    assert seen == ["standard", "agent"]


def test_public_agent_scoped_search_and_failed_answers_reconcile_known_usage(public, caplog):
    app, client, _ = public
    demo = app.state.demo
    demo.settings = demo.settings.model_copy(update={"demo_live_ai": True})
    sample, = client.get("/documents").json()
    guest = TestClient(app)
    other = upload(guest, pdf()).json()["id"]
    assert guest.post(f"/documents/{other}/index", headers={"Origin": ORIGIN}).status_code == 200
    standard = iter([False, True])
    agent = iter([False, True])
    agent_choices = []
    continuations = []

    def sync_wire(request):
        if request.url.path.endswith("/input_tokens"):
            return counter()
        return provider_response(message(json.dumps(garden_selection(json.loads(request.content), next(standard)))))

    def async_wire(request):
        if request.url.path.endswith("/input_tokens"):
            return counter()
        body = json.loads(request.content)
        choice = body["tool_choice"]
        agent_choices.append(choice)
        if choice != "none":
            assert choice == {"type": "function", "name": "search_documents"}
            tool, = body["tools"]
            assert set(tool["parameters"]["properties"]) == {"query"}
            return provider_response([{"type": "function_call", "name": "search_documents",
                                       "id": "fc_fixture", "call_id": "call_fixture",
                                       "arguments": '{"query":"garden beds"}'}])
        continuations.append(body["input"])
        return provider_response(message(json.dumps(garden_selection(body, next(agent)))))

    app.state.chat.llm.client = openai.OpenAI(api_key="fixture", max_retries=0, http_client=httpx2.Client(
        transport=SyncGate(httpx2.MockTransport(sync_wire))))
    app.state.agent.client = openai.AsyncOpenAI(api_key="fixture", max_retries=0, http_client=httpx2.AsyncClient(
        transport=AsyncGate(httpx2.MockTransport(async_wire))))
    body = {"question": "How many beds are in the garden?", "document_ids": [sample["id"], other]}
    for route in ("/api/v1/chat", "/api/v1/agent/chat"):
        rejected = client.post(route, json=body, headers={"Origin": ORIGIN})
        assert rejected.status_code == 200
        assert rejected.json()["status"] == "insufficient_evidence" and rejected.json()["citations"] == []
        result = client.post(route, json=body, headers={"Origin": ORIGIN})
        assert result.status_code == 200, result.json()
        assert result.json()["citations"][0]["document_id"] == sample["id"]
    assert len(agent_choices) == 4
    for items in continuations:
        output, = [item for item in items if item.get("type") == "function_call_output"]
        wire_output = json.dumps(output["output"])
        assert sample["id"] in wire_output and other not in wire_output
    with demo.store.connect() as db:
        assert [row[0] for row in db.execute("SELECT actual FROM demo_usage ORDER BY rowid")] == [
            16308, 16308, 32616, 32616,
        ]
    assert "grounding_failure reason=unknown_span_id citation_count=0 mode=standard" in caplog.text
    assert "grounding_failure reason=unknown_span_id citation_count=0 mode=agent" in caplog.text


@pytest.mark.parametrize(("failure", "expected_log"), [
    ("no_sources", "grounding_failure reason=no_selectable_spans"),
    ("tool_error", "agent_failure_agent_evidence_unavailable stage=evidence_validation"),
    ("incomplete", "agent_failure_agent_invalid_response stage=runner exception=ModelBehaviorError"),
])
def test_public_agent_failure_diagnostics_and_ledger(public, monkeypatch, caplog, failure, expected_log):
    from app.retrieval.vectors import VectorError

    app, client, _ = public
    demo = app.state.demo
    demo.settings = demo.settings.model_copy(update={"demo_live_ai": True})
    sensitive = "private-test-source-that-must-not-appear-in-logs"
    if failure == "no_sources":
        monkeypatch.setattr(app.state.retrieval, "search",
                            lambda *args: {"results": [], "retrieval_ms": 0})
    elif failure == "tool_error":
        def unavailable(*args):
            raise VectorError(sensitive)
        monkeypatch.setattr(app.state.retrieval, "search", unavailable)

    sends = []

    def wire(request):
        if request.url.path.endswith("/input_tokens"):
            return counter()
        sends.append(json.loads(request.content))
        if len(sends) == 1:
            return provider_response([{"type": "function_call", "name": "search_documents",
                                       "id": "fc_fixture", "call_id": "call_fixture",
                                       "arguments": '{"query":"garden beds"}'}])
        data = provider_response(message(json.dumps(claim_draft("99:0:3")))).json()
        if failure == "incomplete":
            data.update(status="incomplete", incomplete_details={"reason": "max_output_tokens"})
        return httpx2.Response(200, json=data)

    app.state.agent.client = openai.AsyncOpenAI(api_key="fixture", max_retries=0, http_client=httpx2.AsyncClient(
        transport=AsyncGate(httpx2.MockTransport(wire))))
    result = client.post("/api/v1/agent/chat", json={"question": sensitive}, headers={"Origin": ORIGIN})
    assert result.status_code == (200 if failure == "no_sources" else 503) and sensitive not in result.text
    assert len(sends) == 2 and sends[1]["tool_choice"] == "none"
    assert expected_log in caplog.text and sensitive not in caplog.text
    if failure == "tool_error":
        assert "agent_search_failed exception=VectorError" in caplog.text
    if failure == "incomplete":
        assert "agent_provider_response status=incomplete reason=max_output_tokens" in caplog.text
    with demo.store.connect() as db:
        assert db.execute("SELECT actual FROM demo_usage").fetchone()[0] == 32616


def wire_spans(value):
    if isinstance(value, str):
        try:
            return wire_spans(json.loads(value))
        except ValueError:
            return []
    if isinstance(value, list):
        return [span for item in value for span in wire_spans(item)]
    if isinstance(value, dict):
        if isinstance(value.get("spans"), list):
            return value["spans"]
        return [span for item in value.values() for span in wire_spans(item)]
    return []


def garden_selection(body, valid=True):
    if not valid:
        return claim_draft("99:0:12")
    return claim_draft(next(span["id"] for span in wire_spans(body["input"])
                            if "The trial garden has twelve raised beds." in span["text"]))


@pytest.mark.parametrize("mode", ["standard", "agent"])
@pytest.mark.parametrize(("question", "choices", "expected"), [
    ("What is OCD?", ["Obsessions are unwanted experiences"], "answered"),
    ("What are the symptoms?", ["They can be distressing.", "Examples include cleaning"], "answered"),
    ("What are the types of OCD?", ["Contamination concerns", "Symmetry concerns"], "answered"),
    ("What are the types and who first named them?", ["Contamination concerns"], "partial"),
    ("Who first named this topic?", [], "genuine"),
    ("What is OCD?", ["unissued"], "unknown_span_id"),
    ("What is OCD?", ["Compulsions are repeated actions.", "unissued"], "retained"),
    ("What is OCD?", None, "malformed"),
])
def test_public_workbook_structured_grounding(public, caplog, mode, question, choices, expected):
    from app.chat.application import GROUNDING_ABSTENTION
    from app.chat.claims import GAP, UNVERIFIED_GAP

    caplog.set_level("INFO", logger="uvicorn.error.aurora.grounding")
    app, client, _ = public
    app.state.demo.settings = app.state.demo.settings.model_copy(update={"demo_live_ai": True})
    with pymupdf.open() as document:
        document.new_page().insert_textbox(pymupdf.Rect(50, 50, 540, 450),
            "Obsessions are unwanted experiences (e.g. intrusive thoughts). They can be distressing. "
            "Compulsions are repeated actions. They can include checking.")
        document.new_page().insert_textbox(pymupdf.Rect(50, 50, 540, 450),
            "Compulsions are repeated actions. Examples include cleaning and checking.")
        document.new_page().insert_textbox(pymupdf.Rect(50, 50, 540, 450),
            "Types of OCD\n- Contamination concerns\n- Symmetry concerns\n\nAnother section starts here.")
        workbook = document.tobytes()
    doc = upload(client, workbook).json()["id"]
    assert client.post(f"/documents/{doc}/index", headers={"Origin": ORIGIN}).status_code == 200

    sends = []

    def wire(request):
        if request.url.path.endswith("/input_tokens"):
            return counter()
        sends.append(json.loads(request.content))
        if mode == "agent" and len(sends) == 1:
            return provider_response([{"type": "function_call", "name": "search_documents",
                                       "id": "fc_fixture", "call_id": "call_fixture",
                                       "arguments": '{"query":"obsessions and compulsions"}'}])
        spans = wire_spans(sends[-1]["input"])
        if choices is None:
            draft = {"status": "answered", "span_ids": [1]}
        else:
            selected = [next((span["id"] for span in spans if choice in span["text"]), "99:0:5")
                        for choice in choices]
            assert len([value for value in selected if value != "99:0:5"]) == len(
                [choice for choice in choices if choice != "unissued"])
            status = "insufficient_evidence" if not choices else "partial" if expected == "partial" else "answered"
            draft = claim_draft(*selected, status=status)
        return provider_response(message(json.dumps(draft)))

    if mode == "agent":
        app.state.agent.client = openai.AsyncOpenAI(api_key="fixture", max_retries=0, http_client=httpx2.AsyncClient(
            transport=AsyncGate(httpx2.MockTransport(wire))))
    else:
        app.state.chat.llm.client = openai.OpenAI(api_key="fixture", max_retries=0, http_client=httpx2.Client(
            transport=SyncGate(httpx2.MockTransport(wire))))
    route = "/api/v1/agent/chat" if mode == "agent" else "/api/v1/chat"
    result = client.post(route, json={"question": question, "document_ids": [doc]},
                         headers={"Origin": ORIGIN})
    expected_sends = 2 if mode == "agent" else 1
    assert len(sends) == expected_sends
    fmt = sends[-1]["text"]["format"]
    assert fmt["strict"] and fmt["schema"]["properties"]["span_ids"]["type"] == "array"
    assert "server-issued IDs" in sends[-1]["instructions"]
    if mode == "agent" and expected == "malformed":
        assert result.status_code == 503 and "Old unstructured answer" not in result.text
    else:
        assert result.status_code == 200, result.json()
        data = result.json()
        if expected in {"answered", "partial"}:
            assert data["status"] == "answered" and data["citations"][0]["document_id"] == doc
            assert len(data["citations"]) == len(choices)
            for choice, citation in zip(choices, data["citations"], strict=True):
                assert choice in citation["excerpt"]
                assert citation["char_end"] - citation["char_start"] == len(citation["excerpt"])
            assert (GAP in data["answer"]) is (expected == "partial")
            assert not data["grounding_rejected"]
        elif expected == "retained":
            assert data["status"] == "answered" and UNVERIFIED_GAP in data["answer"]
            assert len(data["citations"]) == 1 and "unissued" not in data["answer"]
        else:
            assert data["status"] == "insufficient_evidence" and data["citations"] == []
            assert data["grounding_rejected"] is (expected != "genuine")
            if expected != "genuine":
                assert data["answer"] == GROUNDING_ABSTENTION
                reason = "malformed_claim_response" if expected == "malformed" else expected
                assert f"grounding_failure reason={reason}" in caplog.text
            assert "Compulsions cure OCD" not in result.text
    with app.state.demo.store.connect() as db:
        assert db.execute("SELECT actual FROM demo_usage").fetchone()[0] == expected_sends * 16308


def test_public_agent_allows_slow_qdrant_query_within_its_http_timeout(public, monkeypatch, caplog):
    app, client, _ = public
    demo = app.state.demo
    demo.settings = demo.settings.model_copy(update={"demo_live_ai": True})
    assert app.state.agent.settings.agent_tool_timeout_seconds == 16
    query = app.state.retrieval.vectors.search

    def slow_query(*args):
        sleep(12.25)  # Past the old MCP deadline, below the Qdrant client's 15 seconds.
        return query(*args)

    monkeypatch.setattr(app.state.retrieval.vectors, "search", slow_query)
    sends = []

    def wire(request):
        if request.url.path.endswith("/input_tokens"):
            return counter()
        payload = json.loads(request.content)
        sends.append(payload["tool_choice"])
        if len(sends) == 1:
            return provider_response([{"type": "function_call", "name": "search_documents",
                                       "id": "fc_fixture", "call_id": "call_fixture",
                                       "arguments": '{"query":"garden beds"}'}])
        return provider_response(message(json.dumps(garden_selection(payload))))

    app.state.agent.client = openai.AsyncOpenAI(api_key="fixture", max_retries=0, http_client=httpx2.AsyncClient(
        transport=AsyncGate(httpx2.MockTransport(wire))))
    result = client.post("/api/v1/agent/chat", json={"question": "How many beds are in the garden?"},
                         headers={"Origin": ORIGIN})
    assert result.status_code == 200 and result.json()["status"] == "answered"
    assert result.json()["citations"][0]["page_number"] == 1
    tool, = result.json()["tools"]
    assert tool["name"] == "search_documents" and tool["status"] == "ok" and tool["latency_ms"] > 12_000
    assert sends == [{"type": "function", "name": "search_documents"}, "none"]
    assert "public_search_slow phase=qdrant_query" in caplog.text


def test_public_standard_retrieval_failure_releases_unused_provider_reservation(public, monkeypatch):
    from app.retrieval.vectors import VectorError

    app, client, _ = public
    demo = app.state.demo
    demo.settings = demo.settings.model_copy(update={"demo_live_ai": True})
    def unavailable(*args):
        raise VectorError("Synthetic Qdrant outage")

    monkeypatch.setattr(app.state.retrieval, "search", unavailable)
    for _ in range(2):
        failure = client.post("/api/v1/chat", json={"question": "When does the gate close?"},
                              headers={"Origin": ORIGIN})
        assert failure.status_code == 503
    with demo.store.connect() as db:
        assert [tuple(row) for row in db.execute("SELECT actual,workflows FROM demo_usage")] == [(0, 1), (0, 1)]


def test_visitor_limit_environment_validation(monkeypatch):
    monkeypatch.setenv("APP_DEMO_SESSION_AI_LIMIT", "20")
    assert Settings(_env_file=None).demo_session_ai_limit == 20
    for invalid in ("0", "21"):
        monkeypatch.setenv("APP_DEMO_SESSION_AI_LIMIT", invalid)
        with pytest.raises(ValidationError, match="demo_session_ai_limit"):
            Settings(_env_file=None)


def test_raised_visitor_limit_counts_existing_usage_and_both_comparison_legs(public):
    app, _, _ = public
    demo = app.state.demo
    demo.settings = demo.settings.model_copy(update={"demo_session_ai_limit": 6, "demo_ip_ai_limit": 30})
    for _ in range(6):
        demo.reconcile(demo.reserve("owner", "peer", 1), 0)
    with pytest.raises(ChatError) as old_limit:
        demo.reserve("owner", "peer", 1)
    assert old_limit.value.code == "demo_visitor_limit"

    demo.settings = demo.settings.model_copy(update={"demo_session_ai_limit": 20})
    for _ in range(6):
        demo.reconcile(demo.reserve("owner", "peer", 3, workflows=2), 0)
    demo.reconcile(demo.reserve("owner", "peer", 1), 0)
    with pytest.raises(ChatError, match="midnight UTC") as comparison:
        demo.reserve("owner", "peer", 3, workflows=2)
    assert comparison.value.code == "demo_visitor_limit"
    demo.reconcile(demo.reserve("owner", "peer", 1), 0)
    with pytest.raises(ChatError, match="20 workflows") as visitor:
        demo.reserve("owner", "peer", 1)
    assert visitor.value.code == "demo_visitor_limit"
    demo.reconcile(demo.reserve("other-owner", "peer", 1), 0)
    with demo.store.connect() as db:
        assert db.execute("SELECT SUM(workflows) FROM demo_usage WHERE owner = 'owner'").fetchone()[0] == 20


def test_network_quota_remains_shared_across_visitors(public):
    app, _, _ = public
    demo = app.state.demo
    demo.settings = demo.settings.model_copy(update={"demo_session_ai_limit": 20, "demo_ip_ai_limit": 16})
    for number in range(16):
        demo.reconcile(demo.reserve(f"visitor-{number}", "shared-peer", 1), 0)
    with pytest.raises(ChatError, match="network allowance renews at midnight UTC") as network:
        demo.reserve("new-visitor", "shared-peer", 1)
    assert network.value.code == "demo_network_limit"
    demo.reconcile(demo.reserve("new-visitor", "another-peer", 1), 0)


def test_mcp_console_probe_is_read_only_and_uses_workspace_scope(public):
    from scripts.diagnose_public_mcp import ReadOnlyStore, document_scope

    app, client, _ = public
    sample, = client.get("/documents").json()
    private = upload(client, pdf()).json()["id"]
    other = upload(TestClient(app), pdf()).json()["id"]
    store = ReadOnlyStore(app.state.settings.storage_dir, demo=True)
    assert document_scope(store) == {UUID(sample["id"])}
    scope = document_scope(store, client.cookies["aurora_workspace"])
    assert scope == {UUID(sample["id"]), UUID(private)} and UUID(other) not in scope
    with pytest.raises(ValueError, match="Workspace session is unavailable"):
        document_scope(store, "x" * 43)
    with store.connect() as db, pytest.raises(sqlite3.OperationalError, match="readonly"):
        db.execute("UPDATE demo_usage SET actual = 0")


def test_restored_public_sample_warms_embedding_before_readiness_without_reindexing(public):
    app, _, vectors = public
    embeddings = app.state.retrieval.embeddings
    writes = vectors.writes
    point_ids = set(vectors.points)
    embeddings.model = None  # The persistent index survives a fresh application process.
    app.state.demo.seed()
    assert embeddings.model is not None
    assert vectors.writes == writes and set(vectors.points) == point_ids

