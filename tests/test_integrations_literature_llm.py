from __future__ import annotations

import json

import httpx
import pytest

from server.integrations import literature, llm


class FakeResponse:
    def __init__(self, status_code=200, payload=None, text=None):
        self.status_code = status_code
        self._payload = payload
        self.text = text if text is not None else json.dumps(payload or {})

    def json(self):
        if isinstance(self._payload, BaseException):
            raise self._payload
        return self._payload


def test_literature_keeps_partial_results_and_raw(monkeypatch):
    crossref = FakeResponse(payload={"message": {"items": [{"title": ["A"], "DOI": "10/x", "abstract": "<p>abstract</p>"}]}})
    arxiv = FakeResponse(text="<feed xmlns='http://www.w3.org/2005/Atom'><entry><id>https://arxiv.org/abs/1</id><title>B</title><summary>short</summary></entry></feed>")

    class Client:
        def __init__(self, *args, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def get(self, url, **kwargs):
            if "crossref" in url:
                return crossref
            raise httpx.TimeoutException("read timed out")

    monkeypatch.setattr(literature.httpx, "Client", Client)
    result = literature.search_literature("safe query", limit=5)
    assert len(result["sources"]) == 1
    assert result["sources"][0]["read_scope"] == "abstract"
    assert result["sources"][0]["metadata"]["provider_raw"]
    assert result["errors"][0]["provider"] == "arxiv"
    assert result["errors"][0]["uncertain"] is True


def test_literature_rejects_bad_limit():
    with pytest.raises(ValueError):
        literature.search_literature("x", limit=0)


def test_llm_normalises_text_tools_and_usage(monkeypatch):
    calls = []

    def post(*args, **kwargs):
        calls.append((args, kwargs))
        return FakeResponse(payload={"id": "r1", "status": "completed", "output": [
            {"type": "message", "content": [{"type": "output_text", "text": "one"}]},
            {"type": "function_call", "name": "lookup", "arguments": "{}", "call_id": "c1"},
        ], "usage": {"input_tokens": 2, "output_tokens": 3}})

    monkeypatch.setattr(llm.httpx, "post", post)
    result = llm.responses_request({"api_key": "sk-secret", "model": "m", "api_base": "https://example.test"}, "hi", request_id="req")
    assert result["text"] == "one"
    assert result["tool_calls"] == [{"name": "lookup", "arguments": "{}", "call_id": "c1"}]
    assert result["usage"] == {"input_tokens": 2, "output_tokens": 3}
    assert len(calls) == 1
    assert calls[0][0][0] == "https://example.test/responses"
    assert calls[0][1]["headers"]["Authorization"] == "Bearer sk-secret"


def test_llm_timeout_is_uncertain_and_single_call(monkeypatch):
    calls = []

    def post(*args, **kwargs):
        calls.append(1)
        raise httpx.ReadTimeout("sk-secret timed out")

    monkeypatch.setattr(llm.httpx, "post", post)
    with pytest.raises(llm.ModelRequestError) as caught:
        llm.responses_request({"api_key": "sk-secret", "model": "m"}, "hi")
    assert caught.value.uncertain is True
    assert "sk-secret" not in str(caught.value)
    assert len(calls) == 1


@pytest.mark.parametrize("payload", [{"id": "r", "output": "broken"}, {"id": "r", "output": [], "usage": {"input_tokens": -1, "output_tokens": 2}}])
def test_llm_malformed_or_invalid_usage_remains_uncertain(monkeypatch, payload):
    monkeypatch.setattr(llm.httpx, "post", lambda *a, **k: FakeResponse(payload=payload))
    with pytest.raises(llm.ModelRequestError) as caught:
        llm.responses_request({"api_key": "sk-secret", "model": "m"}, "hi")
    assert caught.value.uncertain is True


def test_llm_refusal_and_truncation(monkeypatch):
    refusal = {"id": "r", "status": "completed", "output": [{"type": "message", "content": [{"type": "refusal", "refusal": "cannot"}]}]}
    monkeypatch.setattr(llm.httpx, "post", lambda *a, **k: FakeResponse(payload=refusal))
    result = llm.responses_request({"api_key": "x", "model": "m"}, "hi")
    assert result["status"] == "refused"
    truncated = {"id": "r", "status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}, "output": []}
    monkeypatch.setattr(llm.httpx, "post", lambda *a, **k: FakeResponse(payload=truncated))
    assert llm.responses_request({"api_key": "x", "model": "m"}, "hi")["status"] == "truncated"

