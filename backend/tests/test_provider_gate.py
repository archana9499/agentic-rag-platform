import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import asdict, replace
import hashlib
import json
import socket
from threading import Event
from time import time

import httpx
import openai
import pytest
from agents import ModelSettings
from agents.models.openai_responses import OpenAIResponsesModel

from app.chat.llm import LLMService
from app.core.config import Settings
from evaluation.provider_gate import (Attempt, Denied, Grant, Journal,
                                      OfflineTransport, Plan, Terms, digest)

URL = "https://api.openai.com/v1/responses"
MODEL = "gpt-4.1-mini"


@pytest.fixture(autouse=True)
def no_sockets(monkeypatch):
    loop = asyncio.new_event_loop()
    def denied(*args, **kwargs):
        raise AssertionError("network prohibited in provider tests")
    monkeypatch.setattr(socket.socket, "connect", denied)
    monkeypatch.setattr(socket.socket, "connect_ex", denied)
    monkeypatch.setattr(socket, "getaddrinfo", denied)
    try:
        yield loop
    finally:
        loop.close()


def request(**extra):
    return httpx.Request("POST", URL, json=dict(model=MODEL, input="Synthetic question",
                           max_output_tokens=700, store=False, truncation="disabled", **extra))


def response(inp=3, out=4, status=200, usage=True):
    payload = dict(id="resp_fixture", object="response", created_at=0, model=MODEL,
                   status="completed" if status == 200 else "failed",
                   output=[dict(id="msg_fixture", type="message", status="completed", role="assistant",
                                content=[dict(type="output_text", text="fixture response", annotations=[])])])
    if usage:
        payload["usage"] = dict(input_tokens=inp, output_tokens=out, total_tokens=inp+out,
                                input_tokens_details={"cached_tokens":0},output_tokens_details={"reasoning_tokens":0})
    return httpx.Response(status, json=payload, headers={"x-request-id":"req_fixture"})


def setup(tmp_path, requests, **overrides):
    terms = Terms(MODEL, "synthetic-prices", 3, 11, True, int(time())+3600, 100, True)
    defaults = dict(scope="synthetic",run="test-run",budget_group="test-group",model=MODEL,max_output=700,
                    request_cost=100000,question_cost=100000,scope_cost=100000,total_cost=100000,
                    max_attempts=8,max_question_mode_attempts=4,max_turns=3,max_retries=1,
                    max_tools=4,max_seconds=60,request_seconds=1,configuration_sha256="synthetic-config",
                    terms_sha256=digest(asdict(terms)),
                    fixture_digests=tuple(hashlib.sha256(r.content).hexdigest() for r in requests))
    plan = Plan(**(defaults | overrides))
    grant = Grant("synthetic-test-grant",plan.scope,digest(asdict(plan)),int(time())+60,True,True)
    return Journal(tmp_path/"journal.sqlite"),plan,grant,terms


@pytest.mark.parametrize("fault", ["missing","scope","expired","safeguard","pricing","model","content","gold","stream","tool_limit"])
def test_denials_never_reach_delegate(tmp_path, fault):
    req = request()
    journal,p,g,t = setup(tmp_path,[req])
    a = Attempt("fixture-1","agent")
    if fault == "missing": g = None
    elif fault == "scope": g = replace(g,scope="development")
    elif fault == "expired": g = replace(g,expires=0)
    elif fault == "safeguard": g = replace(g,independent_safeguard_verified=False)
    elif fault == "pricing": t = replace(t,pricing_verified=False)
    elif fault == "model": t = replace(t,model="unknown")
    elif fault == "content": a = replace(a,question="heldout-01")
    elif fault == "gold": req = request(metadata={"gold":"never send"})
    elif fault == "stream": req = request(stream=True)
    elif fault == "tool_limit": a = replace(a,tool_calls=5)
    sends = []
    transport = OfflineTransport(httpx.MockTransport(lambda r:sends.append(r)),journal,p,g,t,a)
    with pytest.raises(Denied):
        transport.handle_request(req)
    assert sends == []


def test_exact_budget_and_attempt_resume(tmp_path):
    req = request(instructions="system",text={"format":{"type":"json_object"}},
                  tools=[{"type":"function","name":"lookup","parameters":{"type":"object"}}])
    maximum = (len(req.content)+100)*3 + 700*11
    journal,p,g,t = setup(tmp_path,[req],request_cost=maximum,scope_cost=maximum,total_cost=maximum,max_attempts=2)
    sends=[]
    delegate=httpx.MockTransport(lambda r:(sends.append(r),response())[1])
    a=Attempt("fixture-1","agent")
    OfflineTransport(delegate,journal,p,g,t,a).handle_request(req)
    resumed=Journal(journal.path)
    with pytest.raises(Denied,match="budget"):
        OfflineTransport(delegate,resumed,p,g,t,replace(a,turn=2)).handle_request(req)
    with resumed.connect() as db:
        row=db.execute("SELECT reserved,remaining FROM attempts").fetchone()
        event=db.execute("SELECT id FROM attempts").fetchone()[0]
    assert row == (maximum,0) and len(sends)==1
    with pytest.raises(Denied,match="duplicate"):
        resumed.finish(event,"completed",(3,4),53)


@pytest.mark.parametrize("kind",["timeout","missing","overrun","crash"])
def test_unresolved_or_excess_usage_blocks_resume(tmp_path,kind):
    req=request()
    journal,p,g,t=setup(tmp_path,[req])
    sends=[]
    def send(r):
        sends.append(r)
        if kind=="timeout":
            raise httpx.ReadTimeout("mock timeout")
        return response(out=701 if kind=="overrun" else 4,usage=kind!="missing")
    transport=OfflineTransport(httpx.MockTransport(send),journal,p,g,t,Attempt("fixture-1","standard"))
    if kind=="crash":
        transport.begin(req)
    else:
        with pytest.raises((Denied,httpx.ReadTimeout)):
            transport.handle_request(req)
    with pytest.raises(Denied,match="reconciliation"):
        OfflineTransport(httpx.MockTransport(send),Journal(journal.path),p,g,t,
                         Attempt("fixture-2","standard")).handle_request(req)
    assert len(sends)==(0 if kind=="crash" else 1)


def test_concurrent_reservations_are_serialized(tmp_path):
    req=request()
    journal,p,g,t=setup(tmp_path,[req])
    started, release = Event(),Event()
    sends=[]
    def send(r):
        sends.append(r)
        started.set()
        assert release.wait(2)
        return response()
    delegate=httpx.MockTransport(send)
    with ThreadPoolExecutor() as pool:
        first=pool.submit(OfflineTransport(delegate,journal,p,g,t,Attempt("fixture-1","standard")).handle_request,req)
        assert started.wait(2)
        try:
            with pytest.raises(Denied,match="pending"):
                OfflineTransport(delegate,journal,p,g,t,Attempt("fixture-2","standard")).handle_request(req)
        finally:
            release.set()
        assert first.result().is_success
    assert len(sends)==1


def test_agent_continuation_and_retry_each_count(tmp_path):
    first=request()
    next_turn=request(tools=[{"type":"function","name":"lookup","parameters":{"type":"object"}}])
    journal,p,g,t=setup(tmp_path,[first,next_turn],max_attempts=3)
    statuses=iter([200,500,200])
    sent=[]
    def send(r):
        sent.append(r)
        return response(status=next(statuses))
    a=Attempt("fixture-agent","agent")
    delegate=httpx.MockTransport(send)
    for request_, metadata in ((first,a),(next_turn,replace(a,turn=2,tool_calls=1)),
                               (next_turn,replace(a,turn=2,tool_calls=1,retry=1))):
        OfflineTransport(delegate,journal,p,g,t,metadata).handle_request(request_)
    with pytest.raises(Denied,match="limit"):
        OfflineTransport(delegate,journal,p,g,t,replace(a,turn=3,tool_calls=1)).handle_request(first)
    assert len(sent)==3


def test_sdk_serialization_standard_and_agent(no_sockets, tmp_path):
    payloads=[]
    def send(r):
        payloads.append(json.loads(r.content))
        return response()
    delegate=httpx.MockTransport(send)
    settings=Settings(_env_file=None,openai_api_key=None,llm_temperature=None,llm_max_output_tokens=700)
    standard=LLMService(settings)
    with openai.OpenAI(api_key="fixture",max_retries=0,http_client=httpx.Client(
        transport=delegate,trust_env=False,follow_redirects=False),base_url="https://api.openai.com/v1") as sdk:
        standard.client=sdk
        standard.generate(json.dumps({"question":"Synthetic fixture","context":["Synthetic passage"]}))
    async def agent(clients=None):
        from agents import AgentOutputSchema, function_tool
        from app.chat.service import ModelAnswer

        @function_tool
        def lookup(query: str) -> str:
            """Find synthetic material."""
            return "test fixture"

        client = clients.agent if clients else openai.AsyncOpenAI(api_key="fixture",max_retries=0,
            http_client=httpx.AsyncClient(transport=delegate,trust_env=False,follow_redirects=False),
            base_url="https://api.openai.com/v1")
        async with client as sdk:
            model=OpenAIResponsesModel(MODEL,sdk)
            common=ModelSettings(max_tokens=700,temperature=None,store=False,truncation="disabled",
                                 parallel_tool_calls=False)
            with clients.attempt(Attempt("fixture-agent","agent")) if clients else nullcontext():
                await model._fetch_response("Synthetic agent instructions","Synthetic fixture",common,
                                        [lookup],AgentOutputSchema(ModelAnswer),[])
            with clients.attempt(Attempt("fixture-agent","agent",turn=2,tool_calls=1)) if clients else nullcontext():
                await model._fetch_response("Synthetic agent instructions",[
                    {"role":"user","content":"Synthetic fixture"},
                    {"type":"function_call","call_id":"call_fixture","name":"lookup","arguments":"{}"},
                    {"type":"function_call_output","call_id":"call_fixture","output":"Synthetic passage"},
                ],common,[lookup],AgentOutputSchema(ModelAnswer),[])
    no_sockets.run_until_complete(agent())
    assert len(payloads)==3
    assert all(p["model"]==MODEL and p["max_output_tokens"]==700 and p["store"] is False
               and p["truncation"]=="disabled" and "temperature" not in p for p in payloads)
    assert payloads[0]["text"]["format"]["type"]=="json_schema"
    assert payloads[1]["tools"][0]["type"]=="function"
    assert payloads[2]["input"][-1]["output"]=="Synthetic passage"
    assert all("metadata" not in p for p in payloads)
    bodies = [httpx.Request("POST", URL, json=payload) for payload in payloads]
    journal, p, g, t = setup(tmp_path, bodies)
    from evaluation.provider_clients import MockProviderClients
    clients = MockProviderClients(delegate, journal, p, g, t)
    try:
        standard.client = clients.standard
        with clients.attempt(Attempt("fixture-agent", "standard")):
            standard.generate(json.dumps({"question":"Synthetic fixture","context":["Synthetic passage"]}))
        no_sockets.run_until_complete(agent(clients))
    finally:
        no_sockets.run_until_complete(clients.close())
    assert len(payloads)==6


def test_sdk_automatic_retry_cannot_bypass_transport(tmp_path):
    wire = request()
    journal,p,g,t=setup(tmp_path,[wire])
    sent=[]
    delegate=httpx.MockTransport(lambda req:(sent.append(req),response(status=500))[1])
    gate=OfflineTransport(delegate,journal,p,g,t,Attempt("fixture-retry","standard"))
    with openai.OpenAI(api_key="fixture",max_retries=1,base_url="https://api.openai.com/v1",
                       http_client=httpx.Client(transport=gate,follow_redirects=False,trust_env=False)) as sdk:
        with pytest.raises(Denied, match="attempt or sequence limit"):
            sdk.responses.create(**json.loads(wire.content))
    assert len(sent)==1


def test_pinned_grant_and_exclusive_sdk_clients(tmp_path, no_sockets):
    from evaluation.provider_clients import MockProviderClients, load_mock_grant

    initial = request()
    journal, plan, grant, terms = setup(tmp_path, [initial])
    path = tmp_path / "grant.json"
    path.write_text(json.dumps({"kind":"OFFLINE_TEST_GRANT","grant":asdict(grant)}), encoding="utf-8")
    checksum = hashlib.sha256(path.read_bytes()).hexdigest()
    trusted = load_mock_grant(path, checksum, plan)
    with pytest.raises(Denied, match="checksum"):
        load_mock_grant(path, "a"*64, plan)
    with pytest.raises(Denied, match="plan"):
        load_mock_grant(path, checksum, replace(plan,scope="held-out"))
    sends = []
    clients = MockProviderClients(httpx.MockTransport(lambda req:(sends.append(req),response())[1]),
                                  journal,plan,trusted,terms)
    with pytest.raises(Denied, match="matching"):
        clients.standard.responses.create(**json.loads(initial.content))
    with clients.attempt(Attempt("fixture-1","standard")):
        clients.standard.responses.create(**json.loads(initial.content))

    async def agent():
        try:
            with clients.attempt(Attempt("fixture-1","standard")):
                with pytest.raises(Denied, match="matching"):
                    await clients.agent.responses.create(**json.loads(initial.content))
            for turn in (1, 2):
                with clients.attempt(Attempt("fixture-1","agent",turn=turn,tool_calls=turn-1)):
                    await clients.agent.responses.create(**json.loads(initial.content))
        finally:
            await clients.close()

    no_sockets.run_until_complete(agent())
    assert len(sends)==3


@pytest.fixture
def mock_smoke_config():
    from evaluation.synthetic_smoke import PLACEHOLDER

    question = "What is the synthetic Lumen beacon color?"
    base = dict(model=MODEL, max_output_tokens=700, store=False, truncation="disabled")
    tool = dict(type="function", name="get_fixture", parameters={
        "type": "object", "properties": {}, "additionalProperties": False,
    })
    return {
        "pricing_sha256": hashlib.sha256(b"mock pricing fixture").hexdigest(),
        "requests": {
            "standard": {**base, "input": question},
            "agent_initial": {**base, "input": question, "tools": [tool]},
            "agent_continuation": {**base, "input": [
                {"role": "user", "content": question},
                {"type": "function_call", "name": "get_fixture", "call_id": PLACEHOLDER, "arguments": "{}"},
                {"type": "function_call_output", "call_id": PLACEHOLDER,
                 "output": "S1: The synthetic Lumen beacon color is teal."},
            ]},
        },
    }


def test_locked_smoke_dispatch_and_usage(tmp_path, no_sockets, mock_smoke_config):
    from evaluation import synthetic_smoke as smoke

    config = mock_smoke_config
    plan, terms = smoke.make_plan(config)
    grant = Grant("mock", "synthetic", digest(asdict(plan)), int(time()) + 60, True, True)
    journal = Journal(tmp_path / "smoke.sqlite")
    sent = []

    def send(req):
        sent.append(req.content)
        base = response().json()
        base["model"] = "gpt-4.1-mini-2025-04-14"
        if len(sent) == 2:
            base["output"] = [{"type": "function_call", "name": "get_fixture",
                               "call_id": "call_mock", "arguments": "{}"}]
        else:
            base["output"][0]["content"][0]["text"] = '{"answer":"Teal [1]."}'
        return httpx.Response(200, json=base)

    no_sockets.run_until_complete(smoke.run_fixture(
        config, httpx.MockTransport(send), journal, grant, plan, terms, "mock"
    ))
    assert sent == [smoke.wire(config["requests"]["standard"]),
                    smoke.wire(config["requests"]["agent_initial"]),
                    smoke.wire(smoke.continuation_payload(config["requests"]["agent_continuation"], "call_mock"))]
    with journal.connect() as db:
        assert db.execute("SELECT COUNT(*),SUM(reserved) FROM attempts").fetchone() == (3, 1260451200000)
        assert db.execute("SELECT COUNT(*) FROM completions WHERE status='completed'").fetchone()[0] == 3
    with pytest.raises(Denied, match="limit"):
        no_sockets.run_until_complete(smoke.run_fixture(
            config, httpx.MockTransport(send), journal, grant, plan, terms, "mock"
        ))
    assert len(sent) == 3


def test_locked_smoke_refuses_real_transport_before_approval(tmp_path, no_sockets, monkeypatch, mock_smoke_config):
    from evaluation import synthetic_smoke as smoke

    monkeypatch.setattr(smoke, "APPROVED_EVENT_SHA256", None)
    with pytest.raises(Denied, match="approval"):
        no_sockets.run_until_complete(smoke.main())
    config = mock_smoke_config
    plan, terms = smoke.make_plan(config)
    grant = Grant("forged", "synthetic", digest(asdict(plan)), int(time()) + 60, True, True)
    with pytest.raises(Denied, match="approval"):
        no_sockets.run_until_complete(smoke.run_fixture(
            config, object(), Journal(tmp_path / "smoke.sqlite"), grant, plan, terms, "mock"
        ))
    with pytest.raises(Denied, match="correlation"):
        smoke.continuation_payload(config["requests"]["agent_continuation"], "invalid value")


@pytest.mark.parametrize("text,valid", [
    ('{"answer":"Teal [1]."}', True),
    ('{"answer":"TEAL. [1]"}', True),
    ('{"answer":"The synthetic Lumen beacon color is teal [1]."}', True),
    ('{"answer":"The colour of the Lumen beacon is teal [1]"}', True),
    ('{"answer":"It is teal [1]."}', True),
    ('{"answer":"The beacon is green [1]."}', False),
    ('{"answer":"Teal."}', False),
    ('{"answer":"Teal [2]."}', False),
    ('{"answer":"Teal [1]. It flashes hourly."}', False),
    ('{"answer":"Teal [1].", "answer":"Teal [1]."}', False),
    ('{"answer":', False),
])
def test_smoke_answer_variations_and_diagnostics(text, valid):
    from evaluation.synthetic_smoke import answer

    payload = {"output":[{"type":"message","content":[{"type":"output_text","text":text}]}]}
    capture = []
    if valid:
        assert answer(payload, diagnostic=capture.append) == json.loads(text)["answer"]
    else:
        with pytest.raises(Denied):
            answer(payload, diagnostic=capture.append)
    row, = capture
    assert row["response"] == payload and row["validation"] == ("accepted" if valid else "rejected")
    if text in ('{"answer":', '{"answer":"Teal [1].", "answer":"Teal [1]."}'):
        assert row["parsed_answer"] is None
    else:
        assert row["parsed_answer"] == json.loads(text)["answer"]


def test_smoke_unexpected_output_shape_is_retained():
    from evaluation.synthetic_smoke import answer

    response = {"output":[{"type":"reasoning"},{"type":"message","content":[]}]}
    capture = []
    with pytest.raises(Denied, match="structured answer"):
        answer(response, diagnostic=capture.append)
    assert capture == [{"response":response,"parsed_answer":None,"validation":"rejected"}]


def test_validation_reserves_sixth_agent_send_for_structured_answer(no_sockets):
    from agents import AgentOutputSchema, function_tool
    from agents.models.interface import ModelTracing
    from app.chat.service import ModelAnswer
    from evaluation.benchmark import _ValidationModel, AGENT_GUIDANCE, FINAL_GUIDANCE

    @function_tool
    def lookup(query: str) -> str:
        """Return synthetic context."""
        return "synthetic evidence"

    captured = []
    def send(req):
        captured.append(json.loads(req.content))
        return response()

    async def run():
        cfg = Settings(_env_file=None, agent_max_turns=6, llm_retries=0)
        async with openai.AsyncOpenAI(api_key="fixture", max_retries=0, base_url=URL.rsplit("/",1)[0],
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(send), trust_env=False)) as sdk:
            model = _ValidationModel(sdk,cfg)
            settings = ModelSettings(max_tokens=700,store=False,truncation="disabled",parallel_tool_calls=False)
            for _ in range(6):
                await model.get_response("Unchanged base instructions", "Synthetic question", settings, [lookup],
                                         AgentOutputSchema(ModelAnswer), [], ModelTracing.DISABLED)
    no_sockets.run_until_complete(run())
    assert len(captured) == 6
    assert all(AGENT_GUIDANCE in row["instructions"] for row in captured)
    assert all(row.get("tool_choice") != "none" and FINAL_GUIDANCE not in row["instructions"] for row in captured[:5])
    assert captured[5]["tool_choice"] == "none" and FINAL_GUIDANCE in captured[5]["instructions"]
    assert captured[5]["text"]["format"]["strict"] is True


def test_validation_citations_keep_strict_provenance():
    from uuid import uuid4
    from app.agentic.tools import make_source
    from app.agentic.transport import DocumentConnection
    from app.chat.llm import ChatError
    from app.chat.service import citation_ids

    uid = uuid4()
    connection = DocumentConnection(None, Settings(_env_file=None), frozenset({uid}))
    row = dict(document_id=uid, filename="fixture.pdf", page_number=37, chunk_index=4,
               char_start=20,char_end=24,text="teal")
    first = connection.register(make_source(row))
    repeated = connection.register(make_source(row))
    assert first["citation_id"] == repeated["citation_id"] == 1
    assert citation_ids("Teal [1].",len(connection.evidence)) == [1]
    for invalid in ("Teal [37].","Teal [4].","Teal [1, 2].","Teal."):
        with pytest.raises(ChatError,match="cite|citation"):
            citation_ids(invalid,len(connection.evidence))

