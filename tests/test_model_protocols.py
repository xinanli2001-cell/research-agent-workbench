from __future__ import annotations

import json

import httpx
import pytest

from server.integrations import llm


class Response:
    def __init__(self, payload, status_code=200):
        self.payload = payload
        self.status_code = status_code

    def json(self):
        return self.payload


TOOL = [{
    "type": "function",
    "name": "lookup",
    "description": "look up a value",
    "parameters": {"type": "object", "properties": {"q": {"type": "string"}}, "required": ["q"]},
}]


def _settings(protocol, model="model", **extra):
    return {"api_key": "sk-test", "model": model, "api_base": "https://provider.test/v1", "api_protocol": protocol, "max_output_tokens": 128, **extra}


def test_responses_preserves_reasoning_and_extracts_only_message(monkeypatch):
    seen = []

    def post(url, **kwargs):
        seen.append((url, kwargs))
        return Response({"id": "r1", "status": "completed", "output": [
            {"type": "reasoning", "encrypted_content": "opaque"},
            {"type": "message", "content": [{"type": "output_text", "text": "answer"}]},
            {"type": "function_call", "name": "lookup", "arguments": '{"q":"x"}', "call_id": "c1"},
            {"type": "function_call", "name": "lookup", "arguments": '{"q":"y"}', "call_id": "c2"},
        ], "usage": {"input_tokens": 4, "output_tokens": 6, "output_tokens_details": {"reasoning_tokens": 2}}})

    monkeypatch.setattr(llm.httpx, "post", post)
    result = llm.responses_request(_settings("responses", provider_id="openai"), "hello", tools=TOOL, request_id="req-1")
    assert result["text"] == "answer"
    assert result["provider_model"] == "model"
    assert "opaque" not in result["text"]
    assert [c["call_id"] for c in result["tool_calls"]] == ["c1", "c2"]
    assert result["usage"] == {"input_tokens": 4, "output_tokens": 6, "reasoning_tokens": 2}
    assert seen[0][0] == "https://provider.test/v1/responses"
    assert seen[0][1]["json"]["include"] == ["reasoning.encrypted_content"]


def test_chat_two_rounds_keep_native_reasoning_and_tool_ids(monkeypatch):
    requests = []
    responses = iter([
        {"id": "c1", "choices": [{"finish_reason": "tool_calls", "message": {"role": "assistant", "content": None, "reasoning_content": "hidden", "reasoning_details": [{"id": "r"}], "tool_calls": [
            {"id": "a", "type": "function", "function": {"name": "lookup", "arguments": '{"q":"a"}'}},
            {"id": "b", "type": "function", "function": {"name": "lookup", "arguments": '{"q":"b"}'}},
        ]}}], "usage": {"prompt_tokens": 3, "completion_tokens": 5}},
        {"id": "c2", "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "done"}}], "usage": {"prompt_tokens": 8, "completion_tokens": 2}},
    ])

    def post(url, **kwargs):
        requests.append(kwargs["json"])
        return Response(next(responses))

    monkeypatch.setattr(llm.httpx, "post", post)
    first = llm.responses_request(_settings("chat_completions"), "hello", tools=TOOL)
    assert first["text"] == ""
    assert [x["call_id"] for x in first["tool_calls"]] == ["a", "b"]
    assert first["output"][0]["message"]["reasoning_content"] == "hidden"
    history = [*first["output"], {"type": "function_call_output", "call_id": "a", "output": "A"}, {"type": "function_call_output", "call_id": "b", "output": "B"}]
    second = llm.responses_request(_settings("chat_completions"), history, tools=TOOL)
    assert second["text"] == "done"
    assert requests[1]["messages"][0]["reasoning_content"] == "hidden"
    assert [m["tool_call_id"] for m in requests[1]["messages"][1:]] == ["a", "b"]


def test_anthropic_thinking_signature_and_usage(monkeypatch):
    seen = []

    def post(url, **kwargs):
        seen.append((url, kwargs))
        return Response({"id": "a1", "role": "assistant", "stop_reason": "tool_use", "content": [
            {"type": "thinking", "thinking": "secret", "signature": "sig"},
            {"type": "tool_use", "id": "tool-1", "name": "lookup", "input": {"q": "x"}},
        ], "usage": {"input_tokens": 3, "cache_read_input_tokens": 2, "cache_creation_input_tokens": 1, "output_tokens": 4}})

    monkeypatch.setattr(llm.httpx, "post", post)
    result = llm.responses_request(_settings("anthropic", model="claude-sonnet-4", provider_id="anthropic"), "hello", instructions="system", tools=TOOL)
    assert result["text"] == ""
    assert result["tool_calls"] == [{"name": "lookup", "arguments": '{"q":"x"}', "call_id": "tool-1"}]
    assert result["output"][0]["message"]["content"][0]["signature"] == "sig"
    assert result["usage"] == {"input_tokens": 6, "output_tokens": 4, "cached_input_tokens": 2, "cache_creation_input_tokens": 1}
    assert seen[0][1]["headers"]["x-api-key"] == "sk-test"
    assert "sk-test" not in seen[0][0]


@pytest.mark.parametrize("effort", ["low", "medium", "high", "max"])
def test_claude_46_maps_each_effort_to_adaptive_output_config(monkeypatch, effort):
    seen = []

    def post(url, **kwargs):
        seen.append(kwargs["json"])
        return Response({"id": "a", "model": "claude-sonnet-4-6", "role": "assistant", "stop_reason": "end_turn", "content": [{"type": "text", "text": "ok"}], "usage": {"input_tokens": 1, "output_tokens": 1}})

    monkeypatch.setattr(llm.httpx, "post", post)
    result = llm.responses_request(_settings("anthropic", model="claude-sonnet-4-6", provider_id="anthropic", reasoning_effort=effort, max_output_tokens=2048), "hi")
    assert result["text"] == "ok"
    assert seen[0]["thinking"] == {"type": "adaptive"}
    assert seen[0]["output_config"] == {"effort": effort}


def test_claude_unsupported_effort_and_small_legacy_budget_fail_locally(monkeypatch):
    calls = []
    monkeypatch.setattr(llm.httpx, "post", lambda *a, **k: calls.append(1))
    with pytest.raises(llm.ModelRequestError) as caught:
        llm.responses_request(_settings("anthropic", model="claude-sonnet-4-5", provider_id="anthropic", reasoning_effort="max"), "hi")
    assert caught.value.uncertain is False and caught.value.code == "unsupported_reasoning_effort"
    with pytest.raises(llm.ModelRequestError) as caught:
        llm.responses_request(_settings("anthropic", model="claude-opus-4-5", provider_id="anthropic", reasoning_effort="low", max_output_tokens=1024), "hi")
    assert caught.value.uncertain is False and caught.value.code == "unsupported_reasoning_effort"
    assert calls == []


def test_anthropic_cache_without_plain_input_stays_unknown(monkeypatch):
    monkeypatch.setattr(llm.httpx, "post", lambda *a, **k: Response({"id": "a", "role": "assistant", "stop_reason": "end_turn", "content": [{"type": "text", "text": "ok"}], "usage": {"cache_read_input_tokens": 5, "cache_creation_input_tokens": 2, "output_tokens": 1}}))
    result = llm.responses_request(_settings("anthropic", provider_id="anthropic"), "hi")
    assert result["usage"]["input_tokens"] is None
    assert result["usage"]["cached_input_tokens"] == 5
    assert result["usage"]["cache_creation_input_tokens"] == 2


def test_gemini_counts_thoughts_once_and_preserves_signature(monkeypatch):
    seen = []

    def post(url, **kwargs):
        seen.append((url, kwargs))
        return Response({"candidates": [{"finishReason": "STOP", "content": {"role": "model", "parts": [
            {"thought": True, "text": "secret thought", "thoughtSignature": "sig"},
            {"functionCall": {"name": "lookup", "args": {"q": "x"}}, "thoughtSignature": "call-sig"},
            {"text": "answer"},
        ]}}], "usageMetadata": {"promptTokenCount": 4, "candidatesTokenCount": 3, "thoughtsTokenCount": 5, "cachedContentTokenCount": 1}})

    monkeypatch.setattr(llm.httpx, "post", post)
    result = llm.responses_request(_settings("gemini", model="gemini-2.5-flash", provider_id="gemini"), "hello", tools=TOOL)
    assert result["text"] == "answer"
    assert "secret thought" not in result["text"]
    assert result["usage"] == {"input_tokens": 4, "output_tokens": 8, "cached_input_tokens": 1, "reasoning_tokens": 5}
    assert result["output"][0]["message"]["parts"][1]["thoughtSignature"] == "call-sig"
    assert seen[0][0].endswith("/models/gemini-2.5-flash:generateContent")
    assert "key=" not in seen[0][0]
    declaration = seen[0][1]["json"]["tools"][0]["functionDeclarations"][0]
    assert "parametersJsonSchema" in declaration
    assert declaration["parametersJsonSchema"]["required"] == ["q"]


def test_gemini_three_round_parallel_same_name_keeps_stable_ids(monkeypatch):
    requests = []
    responses = iter([
        {"candidates": [{"finishReason": "STOP", "content": {"role": "model", "parts": [
            {"functionCall": {"name": "lookup", "args": {"q": "a"}}, "thoughtSignature": "s1"},
            {"functionCall": {"name": "lookup", "args": {"q": "b"}}, "thoughtSignature": "s2"},
        ]}}]},
        {"candidates": [{"finishReason": "STOP", "content": {"role": "model", "parts": [
            {"functionCall": {"name": "lookup", "args": {"q": "c"}}, "thoughtSignature": "s3"},
            {"functionCall": {"name": "other", "args": {"q": "d"}}, "thoughtSignature": "s4"},
        ]}}]},
        {"responseId": "r3", "candidates": [{"finishReason": "STOP", "content": {"role": "model", "parts": [{"text": "done"}]}}]},
    ])

    def post(url, **kwargs):
        requests.append(kwargs["json"])
        return Response(next(responses))

    monkeypatch.setattr(llm.httpx, "post", post)
    settings = _settings("gemini", model="gemini-2.5-flash", provider_id="gemini")
    first = llm.responses_request(settings, "start", tools=TOOL)
    ids1 = [call["call_id"] for call in first["tool_calls"]]
    assert ids1[0].startswith("gemini:") and ids1[1].startswith("gemini:") and ids1[0] != ids1[1]
    history = [*first["output"], {"type": "function_call_output", "call_id": ids1[0], "output": "A"}, {"type": "function_call_output", "call_id": ids1[1], "output": "B"}]
    second = llm.responses_request(settings, history, tools=TOOL)
    ids2 = [call["call_id"] for call in second["tool_calls"]]
    assert ids2[0].startswith("gemini:") and ids2[1].startswith("gemini:") and set(ids1).isdisjoint(ids2)
    history.extend([*second["output"], {"type": "function_call_output", "call_id": ids2[0], "output": "C"}, {"type": "function_call_output", "call_id": ids2[1], "output": "D"}])
    third = llm.responses_request(settings, history, tools=TOOL)
    assert third["text"] == "done"
    second_contents = requests[1]["contents"]
    assert len(second_contents[-1]["parts"]) == 2
    assert [part["functionResponse"]["name"] for part in second_contents[-1]["parts"]] == ["lookup", "lookup"]
    third_contents = requests[2]["contents"]
    assert len(third_contents[-1]["parts"]) == 2
    assert [part["functionResponse"]["name"] for part in third_contents[-1]["parts"]] == ["lookup", "other"]
    assert all("id" not in part["functionResponse"] for part in second_contents[-1]["parts"] + third_contents[-1]["parts"])


def test_4xx_is_explicit_failure_and_transport_is_uncertain(monkeypatch):
    monkeypatch.setattr(llm.httpx, "post", lambda *a, **k: Response({"error": {"message": "bad request"}}, 400))
    with pytest.raises(llm.ModelRequestError) as caught:
        llm.responses_request(_settings("responses"), "hello")
    assert caught.value.uncertain is False
    calls = []

    def timeout(*a, **k):
        calls.append(1)
        raise httpx.ReadTimeout("sk-test timed out")

    monkeypatch.setattr(llm.httpx, "post", timeout)
    with pytest.raises(llm.ModelRequestError) as caught:
        llm.responses_request(_settings("responses"), "hello")
    assert caught.value.uncertain is True and len(calls) == 1
    assert "sk-test" not in str(caught.value)


def test_unknown_finish_and_gemini_block_are_not_success(monkeypatch):
    monkeypatch.setattr(llm.httpx, "post", lambda *a, **k: Response({"id": "x", "choices": [{"finish_reason": "new_reason", "message": {"role": "assistant", "content": ""}}], "usage": {}}))
    result = llm.responses_request(_settings("chat_completions"), "hello")
    assert result["status"] == "failed"
    monkeypatch.setattr(llm.httpx, "post", lambda *a, **k: Response({"promptFeedback": {"blockReason": "SAFETY"}, "candidates": [], "usageMetadata": {"promptTokenCount": 2}}))
    result = llm.responses_request(_settings("gemini", model="gemini-2.5-flash", provider_id="gemini"), "hello")
    assert result["status"] == "refused"
    assert result["usage"]["input_tokens"] == 2


@pytest.mark.parametrize("protocol,model,payload", [
    ("chat_completions", "model", {"choices": [{"message": {"role": "assistant", "content": "ok"}}]}),
    ("anthropic", "claude-sonnet-4-6", {"role": "assistant", "content": [{"type": "text", "text": "ok"}]}),
    ("gemini", "gemini-2.5-flash", {"candidates": [{"content": {"role": "model", "parts": [{"text": "ok"}]}}]}),
])
def test_missing_finish_state_cannot_complete(protocol, model, payload, monkeypatch):
    monkeypatch.setattr(llm.httpx, "post", lambda *a, **k: Response(payload))
    result = llm.responses_request(_settings(protocol, model=model, provider_id={"anthropic": "anthropic", "gemini": "gemini"}.get(protocol, "custom")), "hi")
    assert result["status"] == "failed"


def test_gemini_block_without_candidates_and_unsafe_model_path(monkeypatch):
    seen = []

    def post(url, **kwargs):
        seen.append(url)
        return Response({"promptFeedback": {"blockReason": "SAFETY"}})

    monkeypatch.setattr(llm.httpx, "post", post)
    result = llm.responses_request(_settings("gemini", model="models/gemini/x?bad#fragment", provider_id="gemini"), "hi")
    assert result["status"] == "refused"
    assert seen[0].endswith("/models/gemini%2Fx%3Fbad%23fragment:generateContent")


def test_gemini_safety_finish_without_content_is_refused(monkeypatch):
    monkeypatch.setattr(llm.httpx, "post", lambda *a, **k: Response({"candidates": [{"finishReason": "SAFETY"}]}))
    result = llm.responses_request(_settings("gemini", model="gemini-2.5-flash", provider_id="gemini"), "hi")
    assert result["status"] == "refused"


def test_vendor_headers_and_endpoint_normalisation(monkeypatch):
    seen = []

    def post(url, **kwargs):
        seen.append((url, kwargs))
        return Response({"id": "m", "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "ok"}}], "usage": {"prompt_tokens": 1, "completion_tokens": 1}})

    monkeypatch.setattr(llm.httpx, "post", post)
    result = llm.responses_request(_settings("chat_completions", provider_id="minimax", api_base="https://api.minimaxi.com/v1/chat/completions"), "hi")
    assert result["text"] == "ok"
    assert seen[0][0] == "https://api.minimaxi.com/v1/chat/completions"
    assert seen[0][1]["json"]["reasoning_split"] is True
