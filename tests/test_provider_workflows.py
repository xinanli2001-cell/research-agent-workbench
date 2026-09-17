"""Exercise the real scheduler and adapter together, with HTTP fixtures only."""
from __future__ import annotations

import json
import time

import pytest
from fastapi.testclient import TestClient

from server.app import create_app
from server.integrations import llm
from server.integrations.providers import infer_provider_id, resolve_protocol


def test_protocol_selection_preserves_legacy_and_explicit_overrides():
    assert resolve_protocol({"api_base": "https://example.test/v1"}) == "responses"
    assert resolve_protocol({"api_base": "https://api.deepseek.com", "api_protocol": "chat_completions"}) == "chat_completions"
    assert resolve_protocol({"api_base": "https://generativelanguage.googleapis.com/v1beta/openai"}) == "chat_completions"
    assert resolve_protocol({"api_base": "https://project.openai.azure.com/openai/v1"}) == "responses"
    assert infer_provider_id("https://api.deepseek.com.attacker.test") == "custom"
    assert infer_provider_id("https://attacker.test/path/api.deepseek.com") == "custom"
    with pytest.raises(ValueError):
        resolve_protocol({"api_protocol": "not-a-protocol"})


@pytest.mark.parametrize("protocol,provider,base", [
    ("responses", "deepseek", "https://api.deepseek.com"),
    ("chat_completions", "kimi", "https://api.moonshot.cn/v1"),
    ("anthropic", "anthropic", "https://api.anthropic.com/v1"),
    ("gemini", "gemini", "https://generativelanguage.googleapis.com/v1beta"),
])
def test_real_adapter_tool_loop_records_unpriced_usage_without_budget(tmp_path, monkeypatch, protocol, provider, base):
    app = create_app(tmp_path)
    wf = app.state.workflow
    wf.runner.stage_skills = lambda run, stage: (tmp_path, {"skills": [], "warnings": [], "instructions": "fixture guidance"})
    wf.capabilities = lambda: {"model": {"available": True}, "skills": []}
    calls = []
    source_id = None
    final_text = "已核验来源后形成的问题"
    private_marker = "internal-fixture-marker"

    def post(url, **kwargs):
        # No external HTTP request can be issued by this fixture.
        calls.append((url, kwargs))
        assert len(calls) <= 2, "unexpected retry or extra model call"
        args = {"source_id": source_id, "offset": 0, "limit": 100}
        first = len(calls) == 1
        if not first:
            wire = json.dumps(kwargs["json"], ensure_ascii=False)
            assert "source-read-roundtrip-marker" in wire
            assert private_marker in wire, "native reasoning history was lost"
        if protocol == "responses":
            output = [{"type": "reasoning", "content": [{"type": "reasoning_text", "text": private_marker}]}]
            output += ([{"type": "function_call", "name": "read_source", "call_id": "call-1", "arguments": json.dumps(args)}]
                       if first else [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": final_text}]}])
            raw = {"id": f"r-{len(calls)}", "model": "provider-reported-model", "status": "completed", "output": output,
                   "usage": {"input_tokens": 100, "output_tokens": 50, "input_tokens_details": {"cached_tokens": 20}, "output_tokens_details": {"reasoning_tokens": 30}}}
        elif protocol == "chat_completions":
            message = {"role": "assistant", "content": None if first else final_text, "reasoning_content": private_marker}
            if first:
                message["tool_calls"] = [{"id": "call-1", "type": "function", "function": {"name": "read_source", "arguments": json.dumps(args)}}]
            raw = {"id": f"r-{len(calls)}", "model": "provider-reported-model", "choices": [{"message": message, "finish_reason": "tool_calls" if first else "stop"}],
                   "usage": {"prompt_tokens": 100, "completion_tokens": 50, "prompt_tokens_details": {"cached_tokens": 20}, "completion_tokens_details": {"reasoning_tokens": 30}}}
        elif protocol == "anthropic":
            content = [{"type": "thinking", "thinking": private_marker, "signature": "fixture-signature"}]
            content += ([{"type": "tool_use", "id": "call-1", "name": "read_source", "input": args}]
                        if first else [{"type": "text", "text": final_text}])
            raw = {"id": f"r-{len(calls)}", "model": "provider-reported-model", "type": "message", "role": "assistant", "content": content,
                   "stop_reason": "tool_use" if first else "end_turn", "usage": {"input_tokens": 70, "cache_read_input_tokens": 20, "cache_creation_input_tokens": 10, "output_tokens": 50}}
        else:
            parts = [{"text": private_marker, "thought": True}]
            parts += ([{"functionCall": {"name": "read_source", "args": args}, "thoughtSignature": "fixture-signature"}]
                      if first else [{"text": final_text}])
            raw = {"responseId": f"r-{len(calls)}", "modelVersion": "provider-reported-model", "candidates": [{"content": {"role": "model", "parts": parts}, "finishReason": "STOP"}],
                   "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 30, "thoughtsTokenCount": 20, "cachedContentTokenCount": 20, "totalTokenCount": 150}}

        class Response:
            status_code = 200

            def json(self):
                return raw

        return Response()

    monkeypatch.setattr(llm.httpx, "post", post)
    with TestClient(app) as client:
        client.headers["X-CSRF-Token"] = client.get("/api/bootstrap").json()["csrf_token"]
        patched = client.patch("/api/settings", json={"api_base": base, "provider_id": provider, "api_protocol": protocol,
                                                       "model": "fixture-model", "api_key": "fixture-only-key", "paid_calls_enabled": True,
                                                       "budget_mode": "monitor", "budget_limit_usd": 0,
                                                       "input_price_per_million": 0, "output_price_per_million": 0})
        assert patched.status_code == 200, patched.text
        project = client.post("/api/projects", json={"title": "协议闭环验收", "goal": "核对指定来源", "mode": "live", "budget_usd": 0}).json()
        source = client.post(f"/api/projects/{project['id']}/sources/text", json={"title": "fixture source", "content": "source-read-roundtrip-marker"}).json()
        source_id = source["id"]
        run = client.post(f"/api/projects/{project['id']}/runs", json={"command_id": "fixture-run", "plan_version": 1, "max_steps": 1})
        assert run.status_code == 200, run.text
        deadline = time.monotonic() + 6
        snapshot = {}
        while time.monotonic() < deadline:
            snapshot = client.get(f"/api/projects/{project['id']}").json()
            if snapshot["runs"][0]["status"] not in {"queued", "running"}:
                break
            time.sleep(0.02)
        assert snapshot["runs"][0]["status"] == "paused", snapshot["runs"][0].get("error")
        assert len(calls) == 2
        assert any(artifact["content"] == final_text for artifact in snapshot["artifacts"])
        assert all(private_marker not in artifact["content"] for artifact in snapshot["artifacts"])
        report = client.get("/api/usage", params={"project_id": project["id"]}).json()
        assert report["summary"]["total_calls"] == 2
        assert report["summary"]["input_tokens"] == 200
        assert report["summary"]["output_tokens"] == 100
        assert report["summary"]["cached_input_tokens"] == 40
        assert report["summary"]["estimated_cost_usd"] is None
        assert report["summary"]["unpriced_calls"] == 2
        assert report["summary"]["uncertain_calls"] == 0
        assert snapshot["runs"][0]["cost_usd"] is None
        assert "fixture-only-key" not in json.dumps(report)
