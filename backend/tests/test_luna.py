import json

import httpx2
import openai
import pytest
from agents import Agent, ModelSettings, RunConfig, Runner, function_tool

from app.agentic.service import LunaResponsesModel
from app.chat.llm import ChatError, LLMService
from app.core.config import Settings
from app.core.luna import Allowance, AsyncGate, ENDPOINT, GateDenied, INPUT_CAP, MODEL, SyncGate, active_allowance, reservation


def response(content, count=90):
    return httpx2.Response(200, json={
        "id": "resp_fixture", "object": "response", "created_at": 0, "model": MODEL,
        "status": "completed", "service_tier": "default", "output": content,
        "usage": {"input_tokens": count, "output_tokens": 12, "total_tokens": count + 12,
                  "input_tokens_details": {"cached_tokens": 20, "cache_write_tokens": 15,
                                           "cache_write_tokens_details": {"ttl_30m_tokens": 5, "ttl_12h_tokens": 10}},
                  "output_tokens_details": {"reasoning_tokens": 0}},
    })


def message(text):
    return [{"type": "message", "id": "msg_fixture", "role": "assistant", "status": "completed",
             "content": [{"type": "output_text", "annotations": [], "text": text}]}]


def counter(value=90):
    return httpx2.Response(200, json={"object": "response.input_tokens", "input_tokens": value})


def test_luna_sync_rewrite_and_standard_count_identical_input():
    payloads = []

    def delegate(request):
        assert str(request.url) in {ENDPOINT, ENDPOINT + "/input_tokens"}
        body = json.loads(request.content)
        payloads.append(body)
        if request.url.path.endswith("input_tokens"):
            return counter()
        previous = payloads[-2]
        assert previous == {key: body[key] for key in previous} and previous["reasoning"] == {"effort": "none"}
        return response(message('{"query":"When is the garden open?"}' if body["max_output_tokens"] == 220
                                else '{"status":"answered","answer":"At 7 a.m. [1]"}'))

    service = LLMService(Settings(_env_file=None, llm_model=MODEL, llm_retries=0))
    service.client = openai.OpenAI(api_key="fixture", max_retries=0,
                                  http_client=httpx2.Client(transport=SyncGate(httpx2.MockTransport(delegate))))
    allowance = Allowance(1, 1)
    token = active_allowance.set(allowance)
    try:
        assert service.rewrite('{"history":["fixture"],"question":"When is it open?"}').model == MODEL
        assert service.generate('{"evidence":["open at 7"]}').model == MODEL
        assert [payload.get("max_output_tokens") for payload in payloads] == [None, 220, None, 700]
        assert allowance.cost == 32616
    finally:
        active_allowance.reset(token)
        service.close()


@pytest.mark.parametrize("value", [INPUT_CAP + 1, None, "12288", 0])
def test_invalid_exact_count_denies_inference(value):
    paths = []
    def delegate(request):
        paths.append(request.url.path)
        return counter(value)

    service = LLMService(Settings(_env_file=None, llm_model=MODEL, llm_retries=0))
    service.client = openai.OpenAI(api_key="fixture", max_retries=0,
                                  http_client=httpx2.Client(transport=SyncGate(httpx2.MockTransport(delegate))))
    allowance = Allowance(1, 0)
    token = active_allowance.set(allowance)
    try:
        with pytest.raises(ChatError) as exc:
            service.generate("Example")
        assert exc.value.code == "llm_gate"
        assert paths == ["/v1/responses/input_tokens"] and allowance.cost == 0
    finally:
        active_allowance.reset(token)
        service.close()


@pytest.mark.parametrize(("status", "output"), [
    ("completed", []),
    ("incomplete", message('{"query":"When are the valves inspected?"}')),
])
def test_rewrite_rejects_missing_or_token_limited_output_without_retry(status, output):
    paths = []

    def delegate(request):
        paths.append(request.url.path)
        if request.url.path.endswith("input_tokens"):
            return counter()
        data = response(output).json()
        data["status"] = status
        if status == "incomplete":
            data["incomplete_details"] = {"reason": "max_output_tokens"}
            data["usage"].update(output_tokens=220, total_tokens=310)
        return httpx2.Response(200, json=data)

    service = LLMService(Settings(_env_file=None, llm_model=MODEL, llm_retries=0))
    service.client = openai.OpenAI(api_key="fixture", max_retries=0,
                                  http_client=httpx2.Client(transport=SyncGate(httpx2.MockTransport(delegate))))
    token = active_allowance.set(Allowance(1, 1))
    try:
        with pytest.raises(ChatError) as exc:
            service.rewrite('{"question":"When are they inspected?"}')
        assert exc.value.code == "llm_invalid_response"
        assert paths == ["/v1/responses/input_tokens", "/v1/responses"]
    finally:
        active_allowance.reset(token)
        service.close()


@pytest.mark.anyio
async def test_actual_agents_sdk_counts_continuation_and_disables_tools_on_final_send():
    from app.chat.service import ModelAnswer
    generated = []
    counts = []

    @function_tool
    def search_documents(query: str) -> str:
        """Return synthetic evidence for the fixture query."""
        return "The garden has twelve beds."

    def delegate(request):
        body = json.loads(request.content)
        if request.url.path.endswith("input_tokens"):
            counts.append(body)
            return counter()
        generated.append(body)
        assert counts[-1] == {key: body[key] for key in counts[-1]}
        if len(generated) == 1:
            assert body["tool_choice"] == "required" and body["parallel_tool_calls"] is False
            return response([{"type":"function_call", "name":"search_documents", "id":"fc_fixture",
                              "call_id":"call_fixture","arguments":'{"query":"garden beds"}'}])
        assert body["tool_choice"] == "none"
        assert any(item.get("type") == "function_call_output" for item in body["input"])
        return response(message('{"status":"answered","answer":"The garden has twelve beds [1]."}'))

    client = openai.AsyncOpenAI(api_key="fixture", max_retries=0,
                              http_client=httpx2.AsyncClient(transport=AsyncGate(httpx2.MockTransport(delegate))))
    model = LunaResponsesModel(client, Settings(_env_file=None, llm_model=MODEL, agent_max_turns=2, llm_retries=0))
    token = active_allowance.set(Allowance(2, 0))
    try:
        agent = Agent(name="Fixture", instructions="Use scoped evidence.", model=model, tools=[search_documents],
                      output_type=ModelAnswer, model_settings=ModelSettings(max_tokens=700, store=False, truncation="disabled"))
        result = await Runner.run(agent, "How many?", max_turns=2, run_config=RunConfig(tracing_disabled=True))
        assert result.final_output.status == "answered"
        assert len(counts) == len(generated) == 2
        assert not active_allowance.get().uncertain
    finally:
        active_allowance.reset(token)
        await client.close()


def test_documented_seven_send_reservation():
    assert reservation(6, 1) == 26_085_400


def test_no_admission_no_dispatch_and_uncertain_usage_stops_the_next_send():
    paths = []

    def delegate(request):
        paths.append(request.url.path)
        return counter() if request.url.path.endswith("input_tokens") else httpx2.Response(200, json={"model": MODEL})

    gate = SyncGate(httpx2.MockTransport(delegate))
    body = {
        "model": MODEL, "store": False, "truncation": "disabled", "reasoning": {"effort":"none"},
        "max_output_tokens": 700, "input": "Fixture", "text": {"format": {"name": "final_output", "type":"json_schema"}},
    }
    request = httpx2.Request("POST", ENDPOINT, json=body)
    with pytest.raises(GateDenied):
        gate.handle_request(request)
    token = active_allowance.set(Allowance(2, 0))
    try:
        with pytest.raises(GateDenied):
            gate.handle_request(httpx2.Request("POST", "https://example.test/v1/responses", json=body))
        gate.handle_request(request).close()
        assert active_allowance.get().cost is None
        with pytest.raises(GateDenied):
            gate.handle_request(request)
        assert paths == ["/v1/responses/input_tokens", "/v1/responses"]
    finally:
        active_allowance.reset(token)
        gate.close()

