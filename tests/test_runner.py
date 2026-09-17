from __future__ import annotations

import json
import threading
import time
from contextlib import contextmanager
from decimal import Decimal, ROUND_CEILING

import pytest
from fastapi.testclient import TestClient

from server.app import create_app
from server.db import dumps, new_id, utcnow
from server.integrations import executor, literature, llm


def wait_run(client, project_id, predicate, timeout=8):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        snapshot = client.get(f"/api/projects/{project_id}").json()
        last = snapshot["runs"][0] if snapshot["runs"] else None
        if last and predicate(last, snapshot):
            return snapshot
        time.sleep(0.02)
    raise AssertionError(f"run did not reach expected state; last={last}")


@contextmanager
def live_app(tmp_path, monkeypatch, *, model, search=None, execute=None):
    app = create_app(tmp_path)
    wf = app.state.workflow
    # A fixed test guidance object makes no claim about installed real skills.
    wf.runner.stage_skills = lambda run, stage: (tmp_path, {"skills": [{"name": "mock-skill", "sha256": "test"}], "warnings": [], "instructions": "test guidance only"})
    wf.capabilities = lambda: {"model": {"available": True, "reason": "mock"}, "executor": {"available": True, "reason": "mock"}, "skills": [], "search": {"available": True, "reason": "mock"}, "documents": {"available": True, "reason": "mock"}}
    monkeypatch.setattr(llm, "responses_request", model)
    monkeypatch.setattr(literature, "search_literature", search or (lambda query, limit=5: {"sources": [], "errors": []}))
    monkeypatch.setattr(executor, "run_analysis", execute or (lambda *args, **kwargs: {"status": "waiting_resource", "stderr": "mock executor not configured"}))
    with TestClient(app) as client:
        token = client.get("/api/bootstrap").json()["csrf_token"]
        client.headers.update({"X-CSRF-Token": token})
        settings = {"api_key": "test-key", "model": "test-model", "paid_calls_enabled": True, "input_price_per_million": 1, "output_price_per_million": 1, "budget_limit_usd": 1}
        assert client.patch("/api/settings", json=settings).status_code == 200
        yield client, wf


def create_live_project(client, *, budget=1):
    return client.post("/api/projects", json={"title": "runner test", "goal": "test research goal", "mode": "live", "budget_usd": budget}).json()


def test_csv_pipeline_reaches_s7_with_real_summary_and_upstream_text(tmp_path, monkeypatch):
    calls = []

    def model(settings, input_items, *, instructions="", tools=None, request_id=None):
        calls.append((instructions, input_items))
        n = len(calls)
        if n == 4:
            assert "execution-summary-token" in json.dumps(input_items, ensure_ascii=False)
        if n == 5:
            assert "analysis-output-token" in json.dumps(input_items, ensure_ascii=False)
        texts = {1: "question-output-token", 2: "literature-output-token", 3: "design-output-token", 4: "analysis-output-token", 5: "manuscript-output-token", 6: "review-A", 7: "review-B", 8: "synthesis"}
        return {"id": request_id, "status": "completed", "text": texts[n], "output": [], "tool_calls": [], "usage": {"input_tokens": 10, "output_tokens": 10}, "raw": {}}

    def execute(path, output_dir, **kwargs):
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / "summary.json").write_text(json.dumps({"summary": "execution-summary-token"}))
        (output_dir / "stats.csv").write_text("column,count\nx,1\n")
        return {"status": "completed", "summary": {"summary": "execution-summary-token"}, "files": ["summary.json", "stats.csv"], "stdout": "", "stderr": "", "exit_code": 0, "environment": {"recipe": "mock"}, "container_id": "mock-container"}

    with live_app(tmp_path, monkeypatch, model=model, execute=execute) as (client, wf):
        project = create_live_project(client)
        source = client.post(f"/api/projects/{project['id']}/sources/text", json={"title": "data.csv", "content": "x\n1\n", "kind": "csv", "read_scope": "full"}).json()
        run = client.post(f"/api/projects/{project['id']}/runs", json={"command_id": "run-1", "plan_version": 1, "max_steps": 7}).json()
        first = wait_run(client, project["id"], lambda r, _: r["status"] == "waiting_user")
        inbox = next(item for item in first["inbox"] if item["kind"] == "method_confirmation")
        assert client.post(f"/api/inbox/{inbox['id']}/answer", json={"value": "confirm", "plan_version": 1, "command_id": "answer-1"}).status_code == 200
        final = wait_run(client, project["id"], lambda r, _: r["status"] == "completed")
        artifacts = final["artifacts"]
        assert any(a["kind"] == "execution_record" and "execution-summary-token" in a["content"] for a in artifacts)
        assert any(a["kind"] == "manuscript" and "manuscript-output-token" in a["content"] for a in artifacts)
        assert len([a for a in artifacts if a["kind"] == "review_report"]) == 2
        assert any(a["kind"] == "review_synthesis" for a in artifacts)
        assert len(calls) == 8


def test_read_source_tool_round_trip_preserves_call_id(tmp_path, monkeypatch):
    seen = []
    source_id = {"value": None}

    def model(settings, input_items, *, instructions="", tools=None, request_id=None):
        seen.append(input_items)
        if len(seen) == 1:
            return {"id": request_id, "status": "completed", "text": "", "output": [{"type": "function_call", "name": "read_source", "call_id": "call-1", "arguments": json.dumps({"source_id": source_id["value"], "offset": 0, "limit": 100})}], "tool_calls": [{"name": "read_source", "call_id": "call-1", "arguments": json.dumps({"source_id": source_id["value"], "offset": 0, "limit": 100})}], "usage": {"input_tokens": 10, "output_tokens": 10}, "raw": {}}
        assert any(item.get("type") == "function_call_output" and item.get("call_id") == "call-1" for item in input_items)
        return {"id": request_id, "status": "completed", "text": "final-after-source", "output": [], "tool_calls": [], "usage": {"input_tokens": 10, "output_tokens": 10}, "raw": {}}

    with live_app(tmp_path, monkeypatch, model=model) as (client, wf):
        project = create_live_project(client)
        source = client.post(f"/api/projects/{project['id']}/sources/text", json={"title": "source", "content": "source text", "kind": "text", "read_scope": "full"}).json()
        source_id["value"] = source["id"]
        client.post(f"/api/projects/{project['id']}/runs", json={"command_id": "tool-1", "plan_version": 1, "max_steps": 1})
        final = wait_run(client, project["id"], lambda r, _: r["status"] == "paused")
        assert any(a["content"] == "final-after-source" for a in final["artifacts"])
        assert len(seen) == 2


def test_missing_usage_enters_reconciliation_without_retry(tmp_path, monkeypatch):
    calls = []

    def model(*args, request_id=None, **kwargs):
        calls.append(request_id)
        return {"id": request_id, "status": "completed", "text": "text", "output": [], "tool_calls": [], "usage": None, "raw": {}}

    with live_app(tmp_path, monkeypatch, model=model) as (client, wf):
        project = create_live_project(client)
        client.post(f"/api/projects/{project['id']}/runs", json={"command_id": "usage-1", "plan_version": 1, "max_steps": 1})
        snapshot = wait_run(client, project["id"], lambda r, _: r["status"] == "reconciliation")
        assert len(calls) == 1
        operation = wf.db.one("SELECT status FROM external_operations WHERE run_id=?", (snapshot["runs"][0]["id"],))
        assert operation["status"] == "unknown"
        assert snapshot['runs'][0]['cost_usd'] is None
        assert snapshot['runs'][0]['cost_status'] == 'unknown'
        assert snapshot['metrics']['cost_usd'] is None


def test_pause_during_response_does_not_commit_and_resume_uses_known_operation(tmp_path, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    calls = []

    def model(settings, input_items, *, instructions="", tools=None, request_id=None):
        calls.append(request_id)
        entered.set(); release.wait(5)
        return {"id": request_id, "status": "completed", "text": "after-pause", "output": [], "tool_calls": [], "usage": {"input_tokens": 10, "output_tokens": 10}, "raw": {}}

    with live_app(tmp_path, monkeypatch, model=model) as (client, wf):
        project = create_live_project(client)
        run = client.post(f"/api/projects/{project['id']}/runs", json={"command_id": "pause-1", "plan_version": 1, "max_steps": 1}).json()
        assert entered.wait(3)
        paused = client.post(f"/api/runs/{run['id']}/command", json={"action": "pause", "command_id": "pause-cmd"}).json()
        assert paused["status"] == "paused"
        release.set()
        wait_run(client, project["id"], lambda r, _: r["status"] == "paused")
        assert client.get(f"/api/projects/{project['id']}").json()["artifacts"] == []
        resumed = client.post(f"/api/runs/{run['id']}/command", json={"action": "resume", "command_id": "resume-cmd"})
        assert resumed.status_code == 200
        final = wait_run(client, project["id"], lambda r, _: r["status"] == "paused" and r["steps"][0]["status"] == "completed")
        assert any(a["content"] == "after-pause" for a in final["artifacts"])
        assert len(calls) == 1


def test_zero_project_budget_never_calls_model(tmp_path, monkeypatch):
    calls = []
    with live_app(tmp_path, monkeypatch, model=lambda *args, **kwargs: calls.append(1)) as (client, wf):
        project = create_live_project(client, budget=0)
        run = client.post(f"/api/projects/{project['id']}/runs", json={"command_id": "budget-0", "plan_version": 1, "max_steps": 1}).json()
        assert run["status"] == "waiting_resource"
        assert calls == []


def test_method_change_cancels_run_without_csv_execution(tmp_path, monkeypatch):
    calls = []
    executed = []

    def model(settings, input_items, *, instructions="", tools=None, request_id=None):
        calls.append(request_id)
        return {"id": request_id, "status": "completed", "text": f"stage-{len(calls)}", "output": [], "tool_calls": [], "usage": {"input_tokens": 10, "output_tokens": 10}, "raw": {}}

    def execute(*args, **kwargs):
        executed.append(True)
        raise AssertionError("S4 must not execute after method change")

    with live_app(tmp_path, monkeypatch, model=model, execute=execute) as (client, wf):
        project = create_live_project(client)
        client.post(f"/api/projects/{project['id']}/sources/text", json={"title": "data.csv", "content": "x\n1\n", "kind": "csv", "read_scope": "full"})
        client.post(f"/api/projects/{project['id']}/runs", json={"command_id": "change-1", "plan_version": 1, "max_steps": 7})
        snapshot = wait_run(client, project["id"], lambda r, _: r["status"] == "waiting_user")
        inbox = next(item for item in snapshot["inbox"] if item["kind"] == "method_confirmation")
        response = client.post(f"/api/inbox/{inbox['id']}/answer", json={"value": "change", "reason": "use a different method", "plan_version": 1, "command_id": "change-answer"})
        assert response.status_code == 200
        final = client.get(f"/api/projects/{project['id']}").json()
        assert final["project"]["plan_version"] == 2
        assert final["runs"][0]["status"] == "cancelled"
        assert executed == []


def test_plan_change_blocks_old_response_commit(tmp_path, monkeypatch):
    entered, release = threading.Event(), threading.Event()

    def model(settings, input_items, *, instructions="", tools=None, request_id=None):
        entered.set(); release.wait(5)
        return {"id": request_id, "status": "completed", "text": "stale-result", "output": [], "tool_calls": [], "usage": {"input_tokens": 10, "output_tokens": 10}, "raw": {}}

    with live_app(tmp_path, monkeypatch, model=model) as (client, wf):
        project = create_live_project(client)
        client.post(f"/api/projects/{project['id']}/runs", json={"command_id": "plan-change", "plan_version": 1, "max_steps": 1})
        assert entered.wait(3)
        assert client.patch(f"/api/projects/{project['id']}", json={"goal": "new goal", "plan_version": 1}).status_code == 200
        release.set()
        snapshot = wait_run(client, project["id"], lambda r, _: r["status"] in {"paused", "failed"})
        assert not any(a["content"] == "stale-result" for a in snapshot["artifacts"])


def test_source_hash_change_blocks_old_response_commit(tmp_path, monkeypatch):
    entered, release = threading.Event(), threading.Event()

    def model(settings, input_items, *, instructions="", tools=None, request_id=None):
        entered.set(); release.wait(5)
        return {"id": request_id, "status": "completed", "text": "stale-source-result", "output": [], "tool_calls": [], "usage": {"input_tokens": 10, "output_tokens": 10}, "raw": {}}

    with live_app(tmp_path, monkeypatch, model=model) as (client, wf):
        project = create_live_project(client)
        source = client.post(f"/api/projects/{project['id']}/sources/text", json={"title": "source", "content": "original", "kind": "text", "read_scope": "full"}).json()
        client.post(f"/api/projects/{project['id']}/runs", json={"command_id": "source-change", "plan_version": 1, "max_steps": 1})
        assert entered.wait(3)
        wf.db.execute("UPDATE sources SET content=?,sha256=? WHERE id=?", ("changed", "changed-hash", source["id"]))
        release.set()
        snapshot = wait_run(client, project["id"], lambda r, _: r["status"] in {"paused", "failed", "reconciliation"})
        assert not any(a["content"] == "stale-source-result" for a in snapshot["artifacts"])


def test_cancel_during_blocked_model_finishes_cancelled_and_keeps_settled_cost(tmp_path, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    calls = []

    def model(settings, input_items, *, instructions="", tools=None, request_id=None):
        calls.append(request_id)
        entered.set()
        assert release.wait(5), "test model was not released"
        return {"id": request_id, "status": "completed", "text": "late-response", "output": [], "tool_calls": [], "usage": {"input_tokens": 10, "output_tokens": 10}, "raw": {}}

    with live_app(tmp_path, monkeypatch, model=model) as (client, wf):
        project = create_live_project(client)
        run = client.post(f"/api/projects/{project['id']}/runs", json={"command_id": "cancel-blocked", "plan_version": 1, "max_steps": 1}).json()
        assert entered.wait(3)
        stopping = client.post(f"/api/runs/{run['id']}/command", json={"action": "cancel", "command_id": "cancel-blocked-command"})
        assert stopping.status_code == 200
        assert stopping.json()["status"] in {"stopping", "cancelled"}
        release.set()
        final = wait_run(client, project["id"], lambda r, _: r["status"] == "cancelled")
        assert final["runs"][0]["status"] == "cancelled"
        assert not any(a["metadata"].get("run_id") == run["id"] for a in final["artifacts"])
        assert len(calls) == 1
        operation = wf.db.one("SELECT status,cost_usd FROM external_operations WHERE run_id=?", (run["id"],))
        usage = wf.db.one("SELECT input_tokens,output_tokens,cost_usd FROM usage_records WHERE operation_id=(SELECT id FROM external_operations WHERE run_id=?)", (run["id"],))
        assert operation["status"] == "known"
        assert operation["cost_usd"] > 0
        assert usage["input_tokens"] == 10
        assert usage["cost_usd"] == operation["cost_usd"]


def test_recover_sending_operation_requires_reconciliation_and_dispatcher_lease_is_exclusive(tmp_path):
    app1 = create_app(tmp_path)
    app2 = create_app(tmp_path)
    wf1, wf2 = app1.state.workflow, app2.state.workflow
    try:
        wf1.acquire_dispatcher()
        with pytest.raises(ValueError, match="scheduler lease"):
            wf2.acquire_dispatcher()

        project = wf1.create_project("recover", "recover test", "live", budget_usd=1)
        run_id = new_id("run_")
        now = utcnow()
        steps = [{"id": f"{run_id}_S1", "stage": "S1", "status": "pending", "artifact_ids": [], "error": None}]
        with wf1.db.transaction() as conn:
            conn.execute(
                "INSERT INTO runs(id,project_id,mode,status,current_stage,plan_version,started_at,finished_at,error,cost_usd,steps,command_id,generation) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (run_id, project["id"], "live", "running", "S1", 1, now, None, None, 0.0, dumps(steps), "recover-command", 0),
            )
        operation = wf1.record_external_operation(project["id"], "responses", "fingerprint", run_id=run_id, request_id="request-recover", amount=0)
        wf1.runner.recover()

        run = wf1.db.one("SELECT status FROM runs WHERE id=?", (run_id,))
        recovered_operation = wf1.db.one("SELECT status,error FROM external_operations WHERE id=?", (operation["id"],))
        assert run["status"] == "reconciliation"
        assert recovered_operation["status"] == "unknown"
        assert "禁止自动重发" in recovered_operation["error"]
        assert run_id not in wf1.runner.threads
    finally:
        wf1.close()
        wf2.close()


def test_actual_usage_replaces_reserve_and_settled_amount_blocks_followup_budget(tmp_path, monkeypatch):
    calls = []

    def model(settings, input_items, *, instructions="", tools=None, request_id=None):
        calls.append(request_id)
        # The request reserve is based on the serialized byte bound; this reported
        # usage is deliberately larger and must be settled as the actual amount.
        return {"id": request_id, "status": "completed", "text": "over-reserve", "output": [], "tool_calls": [], "usage": {"input_tokens": 10000, "output_tokens": 0}, "raw": {}}

    with live_app(tmp_path, monkeypatch, model=model) as (client, wf):
        settings = {"input_price_per_million": 0.01, "output_price_per_million": 0.01, "max_output_tokens": 1, "budget_limit_usd": 0.0001}
        assert client.patch("/api/settings", json=settings).status_code == 200
        project = create_live_project(client, budget=0.0001)
        run = client.post(f"/api/projects/{project['id']}/runs", json={"command_id": "over-reserve", "plan_version": 1, "max_steps": 1}).json()
        snapshot = wait_run(client, project["id"], lambda r, _: r["status"] == "reconciliation")
        assert snapshot["runs"][0]["id"] == run["id"]
        assert len(calls) == 1

        reservation = wf.db.one("SELECT amount_micros,settled_usd,status FROM budget_reservations WHERE project_id=?", (project["id"],))
        operation = wf.db.one("SELECT cost_usd FROM external_operations WHERE run_id=?", (run["id"],))
        assert reservation["status"] == "settled"
        assert reservation["settled_usd"] == operation["cost_usd"]
        expected_micros = int((Decimal(str(reservation["settled_usd"])) * 1_000_000).to_integral_value(rounding=ROUND_CEILING))
        assert reservation["amount_micros"] == expected_micros
        assert expected_micros == 100
        with pytest.raises(ValueError, match="budget"):
            wf.record_external_operation(project["id"], "responses", "second-request", run_id=None, request_id="second", amount=0.000001)
