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
