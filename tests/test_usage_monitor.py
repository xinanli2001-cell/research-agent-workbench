from __future__ import annotations

import time
import sqlite3

from fastapi.testclient import TestClient

from server.app import create_app
from server.archive import create_archive, restore_archive
from server.db import Database, dumps, new_id, utcnow
from server.usage import normalize_usage, usage_report
from server.integrations import llm


def _wait(client, project_id, statuses, timeout=4):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        snapshot = client.get(f"/api/projects/{project_id}").json()
        if snapshot["runs"] and snapshot["runs"][0]["status"] in statuses:
            return snapshot
        time.sleep(0.02)
    return snapshot


def _client(tmp_path, monkeypatch, model):
    app = create_app(tmp_path)
    wf = app.state.workflow
    wf.runner.stage_skills = lambda run, stage: (tmp_path, {"skills": [{"name": "mock", "sha256": "x"}], "warnings": [], "instructions": "mock"})
    wf.capabilities = lambda: {"model": {"available": True}, "executor": {"available": True}, "skills": [], "search": {"available": True}, "documents": {"available": True}}
    monkeypatch.setattr(llm, "responses_request", model)
    return app


def test_monitor_runs_without_price_or_budget_and_reports_tokens(tmp_path, monkeypatch):
    def model(settings, input_items, *, instructions="", tools=None, request_id=None):
        return {"id": request_id, "status": "completed", "text": "ok", "output": [], "tool_calls": [],
                "usage": {"input_tokens": 3, "output_tokens": 2}, "raw": {}}

    app = _client(tmp_path, monkeypatch, model)
    with TestClient(app) as client:
        token = client.get("/api/bootstrap").json()["csrf_token"]
        client.headers.update({"X-CSRF-Token": token})
        assert client.patch("/api/settings", json={"api_key": "test", "model": "m", "paid_calls_enabled": True, "budget_mode": "monitor"}).status_code == 200
        project = client.post("/api/projects", json={"title": "x", "goal": "g", "mode": "live"}).json()
        client.post(f"/api/projects/{project['id']}/runs", json={"command_id": "run", "plan_version": 1, "max_steps": 1})
        snapshot = _wait(client, project["id"], {"paused", "completed"})
        assert snapshot["runs"][0]["status"] in {"paused", "completed"}
        report = client.get("/api/usage").json()
        assert report["summary"]["total_calls"] == 1
        assert report["summary"]["input_tokens"] == 3
        assert report["summary"]["output_tokens"] == 2
        assert report["summary"]["estimated_cost_usd"] is None
        assert report["summary"]["unpriced_calls"] == 1


def test_legacy_limits_remain_enforced_without_budget_mode(tmp_path, monkeypatch):
    calls = []
    app = _client(tmp_path, monkeypatch, lambda *args, **kwargs: calls.append(True))
    with TestClient(app) as client:
        token = client.get("/api/bootstrap").json()["csrf_token"]
        client.headers.update({"X-CSRF-Token": token})
        client.patch("/api/settings", json={"api_key": "test", "model": "m", "paid_calls_enabled": True, "budget_limit_usd": 1, "input_price_per_million": 1, "output_price_per_million": 1})
        project = client.post("/api/projects", json={"title": "x", "goal": "g", "mode": "live", "budget_usd": 0}).json()
        run = client.post(f"/api/projects/{project['id']}/runs", json={"command_id": "run", "plan_version": 1, "max_steps": 1}).json()
        assert run["status"] == "waiting_resource"
        assert calls == []
        assert client.get("/api/settings").json()["budget_mode"] == "enforced"


def test_usage_rejects_unknown_project_and_api_base_secrets(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app) as client:
        assert client.get("/api/usage?project_id=missing").status_code == 404
        token = client.get("/api/bootstrap").json()["csrf_token"]
        client.headers.update({"X-CSRF-Token": token})
        assert client.patch("/api/settings", json={"api_base": "http://localhost:9999/v1?api_key=secret"}).status_code == 422


def test_api_scheme_change_clears_key_and_paid_enablement(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app) as client:
        token = client.get("/api/bootstrap").json()["csrf_token"]
        client.headers.update({"X-CSRF-Token": token})
        assert client.patch("/api/settings", json={"api_base": "https://same.example/v1", "api_key": "fixture", "model": "m", "paid_calls_enabled": True}).status_code == 200
        changed = client.patch("/api/settings", json={"api_base": "http://same.example/v1"})
        assert changed.status_code == 200
        body = changed.json()
        assert body["has_api_key"] is False
        assert body["paid_calls_enabled"] is False


def test_legacy_microdollar_migration_backfills_once_and_preserves_settled_zero(tmp_path):
    path = tmp_path / "research_agent.sqlite3"
    conn = sqlite3.connect(path)
    conn.executescript("""
      CREATE TABLE projects(id TEXT PRIMARY KEY,title TEXT,goal TEXT,mode TEXT,language TEXT,status TEXT,stage TEXT,plan_version INTEGER,budget_usd REAL,created_at TEXT,updated_at TEXT);
      CREATE TABLE budget_reservations(id TEXT PRIMARY KEY,project_id TEXT,operation_id TEXT,amount_usd REAL,status TEXT,created_at TEXT,settled_usd REAL);
    """)
    conn.execute("INSERT INTO projects VALUES(?,?,?,?,?,?,?,?,?,?,?)", ("p", "t", "g", "live", "zh", "idle", "S1", 1, 0.0000015, "x", "x"))
    conn.execute("INSERT INTO budget_reservations VALUES(?,?,?,?,?,?,?)", ("r", "p", "o", 0.5, "settled", "x", 0))
    conn.commit(); conn.close()
    db = Database(tmp_path)
    assert db.one("SELECT budget_micros FROM projects WHERE id='p'")["budget_micros"] == 2
    assert db.one("SELECT amount_micros FROM budget_reservations WHERE id='r'")["amount_micros"] == 0
    db.close()


def test_failed_explicit_zero_cost_is_known_zero_across_all_usage_views(tmp_path):
    app = create_app(tmp_path)
    wf = app.state.workflow
    project = wf.create_project("x", "g", "live")
    run_id = new_id("run_")
    wf.db.execute("INSERT INTO runs(id,project_id,mode,status,current_stage,plan_version,cost_usd,steps,command_id) VALUES(?,?,?,?,?,?,?,?,?)",
                  (run_id, project["id"], "live", "paused", "S1", 1, 0, "[]", "archive-run"))
    op = wf.record_external_operation(project["id"], "responses", "fp", run_id=run_id, request_id="req", amount=0,
                                       settings={"provider_id": "custom", "model": "m", "api_protocol": "responses", "budget_mode": "monitor"})
    wf.db.execute("UPDATE external_operations SET status='failed',cost_usd=0 WHERE id=?", (op["id"],))
    report = usage_report(wf.db, project["id"])
    assert report["summary"]["estimated_cost_usd"] == 0
    assert report["summary"]["usage_missing_calls"] == 0
    assert report["daily"][0]["estimated_cost_usd"] == 0
    assert report["by_model"][0]["estimated_cost_usd"] == 0
    assert report["recent"][0]["estimated_cost_usd"] == 0
    assert len(report["daily"]) == 30
    assert sum(day["calls"] for day in report["daily"]) == 1
    assert sum(day["calls"] == 0 for day in report["daily"]) == 29


def test_usage_rejects_cache_creation_exceeding_input_without_cached_count():
    assert normalize_usage({"input_tokens": 5, "output_tokens": 1, "cache_creation_input_tokens": 6}) is None


def test_restored_operations_are_imported_and_not_counted_twice(tmp_path):
    app = create_app(tmp_path)
    wf = app.state.workflow
    project = wf.create_project("x", "g", "live")
    run_id = new_id("run_")
    wf.db.execute("INSERT INTO runs(id,project_id,mode,status,current_stage,plan_version,cost_usd,steps,command_id) VALUES(?,?,?,?,?,?,?,?,?)",
                  (run_id, project["id"], "live", "paused", "S1", 1, 0, "[]", "archive-run"))
    op = wf.record_external_operation(project["id"], "responses", "fp", run_id=run_id, request_id="req", amount=0,
                                       settings={"provider_id": "custom", "model": "m", "api_protocol": "responses", "budget_mode": "monitor"})
    wf.db.execute("UPDATE external_operations SET status='known',cost_usd=0.25,price_configured=1 WHERE id=?", (op["id"],))
    restored = restore_archive(create_archive(project["id"], wf), wf)
    copied = wf.db.one("SELECT imported FROM external_operations WHERE project_id=?", (restored["id"],))
    assert copied["imported"] == 1
    assert usage_report(wf.db)["summary"]["total_calls"] == 1


def test_precise_dag_staleness_preserves_unrelated_artifacts(tmp_path):
    app = create_app(tmp_path)
    wf = app.state.workflow
    with TestClient(app) as client:
        token = client.get("/api/bootstrap").json()["csrf_token"]
        client.headers.update({"X-CSRF-Token": token})
        p = client.post("/api/projects", json={"title": "DAG", "goal": "g", "mode": "live"}).json()
        pid = p["id"]
        src_a = wf.add_text_source(pid, "Source A", "v1 content", "text", "full")
        src_b = wf.add_text_source(pid, "Source B", "independent content", "text", "full")
        art_a1 = wf._create_artifact(pid, "S2", "stage_output", "A synthesis", "from A", dependencies=[src_a["id"]])
        art_a2 = wf._create_artifact(pid, "S6", "manuscript", "Draft A", "cites A1", dependencies=[art_a1["id"]])
        art_b1 = wf._create_artifact(pid, "S5", "stage_output", "B note", "only B", dependencies=[src_b["id"]])

        # Preview impact before changing Source A
        dag = client.get(f"/api/projects/{pid}/dag?preview_change={src_a['id']}").json()
        assert set(dag["impacted_artifact_ids"]) == {art_a1["id"], art_a2["id"]}
        assert art_b1["id"] in dag["unaffected_artifact_ids"]

        # Updating Source A (version 2) marks A1 and A2 stale, while B1 stays fresh
        src_a_v2 = wf.add_text_source(pid, "Source A", "v2 updated content", "text", "full")
        assert src_a_v2["version"] == 2
        snap = client.get(f"/api/projects/{pid}").json()
        by_id = {a["id"]: a for a in snap["artifacts"]}
        assert by_id[art_a1["id"]]["stale"] is True
        assert by_id[art_a2["id"]]["stale"] is True
        assert by_id[art_b1["id"]]["stale"] is False, "unrelated artifact must NOT be marked stale"

        # Creating manuscript v2 marks old S7 review depending on v1 stale while keeping v1 intact
        rev_v1 = wf._create_artifact(pid, "S7", "review_report", "Review of v1", "report", dependencies=[art_a2["id"]])
        ms_v2 = wf.create_manuscript(pid, "revised content", "Draft A v2", art_a2["id"])
        snap2 = client.get(f"/api/projects/{pid}").json()
        by_id2 = {a["id"]: a for a in snap2["artifacts"]}
        assert by_id2[rev_v1["id"]]["stale"] is True
        assert by_id2[ms_v2["id"]]["stale"] is False


def test_reconcile_unknown_operation_settles_budget_unlocks_and_resumes_run(tmp_path, monkeypatch):
    calls = []

    def model(settings, input_items, *, instructions="", tools=None, request_id=None):
        calls.append(request_id)
        # First call returns missing usage -> triggers reconciliation; second call (after reconcile + resume) succeeds
        if len(calls) == 1:
            return {"id": request_id, "status": "completed", "text": "lost", "output": [], "tool_calls": [], "usage": None, "raw": {}}
        return {"id": request_id, "status": "completed", "text": "recovered-stage-output", "output": [], "tool_calls": [],
                "usage": {"input_tokens": 10, "output_tokens": 10}, "raw": {}}

    app = _client(tmp_path, monkeypatch, model)
    with TestClient(app) as client:
        token = client.get("/api/bootstrap").json()["csrf_token"]
        client.headers.update({"X-CSRF-Token": token})
        assert client.patch("/api/settings", json={
            "api_key": "k", "model": "m", "paid_calls_enabled": True, "budget_mode": "enforced",
            "budget_limit_usd": 1.0, "input_price_per_million": 1.0, "output_price_per_million": 1.0,
        }).status_code == 200
        project = client.post("/api/projects", json={"title": "Rec", "goal": "g", "mode": "live", "budget_usd": 1.0}).json()
        pid = project["id"]
        run = client.post(f"/api/projects/{pid}/runs", json={"command_id": "rec-run", "plan_version": 1, "max_steps": 1}).json()
        snap = _wait(client, pid, {"reconciliation"})
        assert snap["runs"][0]["status"] == "reconciliation"

        pending = client.get(f"/api/operations/reconciliation?project_id={pid}").json()["operations"]
        assert len(pending) == 1
        op_id = pending[0]["id"]
        usage_before = client.get(f"/api/usage?project_id={pid}").json()
        assert usage_before["summary"]["uncertain_calls"] == 1
        assert usage_before["budget"]["remaining_usd"] is None

        # Reconcile as billed ($0.0025, 50 in / 20 out) with mandatory user note
        rec = client.post(f"/api/operations/{op_id}/reconcile", json={
            "resolution": "billed", "cost_usd": 0.0025, "input_tokens": 50, "output_tokens": 20,
            "note": "Checked provider billing dashboard: billed $0.0025",
        })
        assert rec.status_code == 200 and rec.json()["run_unlocked"] is True

        usage_after = client.get(f"/api/usage?project_id={pid}").json()
        assert usage_after["summary"]["uncertain_calls"] == 0
        assert usage_after["summary"]["estimated_cost_usd"] == 0.0025
        assert usage_after["budget"]["remaining_usd"] == round(1.0 - 0.0025, 8)

        # Resume the unlocked run; it must issue a fresh request_id and complete S1 cleanly
        resumed = client.post(f"/api/runs/{run['id']}/command", json={"action": "resume", "command_id": "resume-after-rec"})
        assert resumed.status_code == 200
        final = _wait(client, pid, {"paused", "completed"})
        assert any(a["content"] == "recovered-stage-output" for a in final["artifacts"])
        assert len(calls) == 2 and calls[0] != calls[1]
