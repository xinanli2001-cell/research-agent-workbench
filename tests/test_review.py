from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from server.db import Database
from server.security import Security
from server.workflow import Workflow
from server.review import install_review_routes, review_gate


def setup_review(tmp_path):
    db = Database(tmp_path)
    wf = Workflow(db, tmp_path, Security(tmp_path))
    app = FastAPI()
    app.add_exception_handler(KeyError, lambda _, exc: JSONResponse({"detail": str(exc)}, status_code=404))
    app.add_exception_handler(ValueError, lambda _, exc: JSONResponse({"detail": str(exc)}, status_code=422))
    install_review_routes(app, wf, lambda: None)
    return TestClient(app), wf


def project_artifact(wf, title="P"):
    project = wf.create_project(title, "goal", "live", budget_usd=1)
    artifact = wf.create_manuscript(project["id"], "The primary claim is supported.", "draft", None)
    return project, artifact


def claim_payload(artifact, **extra):
    value = {"artifact_id": artifact["id"], "text": "The primary claim is supported.", "locator": "abstract:1", "importance": "primary", "references": []}
    value.update(extra)
    return value


def test_claim_must_be_literal_manuscript_text(tmp_path):
    c, wf = setup_review(tmp_path)
    p, artifact = project_artifact(wf)
    response = c.post(f"/api/projects/{p['id']}/claims", json={**claim_payload(artifact), "text": "A stronger claim than the draft."})
    assert response.status_code == 422


def test_claim_references_cannot_cross_projects(tmp_path):
    c, wf = setup_review(tmp_path)
    p1, a1 = project_artifact(wf, "P1")
    p2, _ = project_artifact(wf, "P2")
    source = wf.add_text_source(p2["id"], "other", "other project source", "text", "full")
    response = c.post(f"/api/projects/{p1['id']}/claims", json=claim_payload(a1, references=[source["id"]]))
    assert response.status_code == 404


def test_limited_source_cannot_be_marked_supported(tmp_path):
    c, wf = setup_review(tmp_path)
    p, artifact = project_artifact(wf)
    source = wf.add_text_source(p["id"], "abstract", "The primary claim is supported.", "literature", "abstract")
    claim = c.post(f"/api/projects/{p['id']}/claims", json=claim_payload(artifact, references=[source["id"]])).json()
    response = c.post(f"/api/claims/{claim['id']}/checks", json={"result": "supported", "method": "manual", "scope": "full claim", "expected_plan_version": 1})
    assert response.status_code == 422


def test_coverage_becomes_incomplete_after_new_claim(tmp_path):
    c, wf = setup_review(tmp_path)
    p, artifact = project_artifact(wf)
    first = c.post(f"/api/projects/{p['id']}/claims", json=claim_payload(artifact)).json()
    coverage = c.post(f"/api/projects/{p['id']}/coverage", json={"artifact_id": artifact["id"], "conclusion": "complete", "notes": "checked", "expected_plan_version": 1})
    assert coverage.status_code == 200
    second = c.post(f"/api/projects/{p['id']}/claims", json=claim_payload(artifact, locator="discussion:2")).json()
    assert first["id"] != second["id"]
    assert review_gate(wf, p["id"], artifact["id"])[0] is False


def test_goal_version_change_invalidates_review_gate(tmp_path):
    c, wf = setup_review(tmp_path)
    p, artifact = project_artifact(wf)
    source = wf.add_text_source(p["id"], "source", "The primary claim is supported.", "text", "full")
    claim = c.post(f"/api/projects/{p['id']}/claims", json=claim_payload(artifact, references=[source["id"]])).json()
    assert c.post(f"/api/claims/{claim['id']}/checks", json={"result": "supported", "method": "manual", "scope": "full", "expected_plan_version": 1}).status_code == 200
    assert c.post(f"/api/projects/{p['id']}/coverage", json={"artifact_id": artifact["id"], "conclusion": "complete", "notes": "checked", "expected_plan_version": 1}).status_code == 200
    assert review_gate(wf, p["id"], artifact["id"])[0] is True
    assert wf.patch_project(p["id"], {"goal": "changed", "plan_version": 1})["plan_version"] == 2
    assert review_gate(wf, p["id"], artifact["id"])[0] is False


def test_issue_closure_requires_repair_verification_and_keeps_history(tmp_path):
    c, wf = setup_review(tmp_path)
    p, artifact = project_artifact(wf)
    issue = c.post(f"/api/projects/{p['id']}/review-issues", json={"artifact_id": artifact["id"], "title": "Missing check", "locator": "results:1", "basis": "No support check", "severity": "major"}).json()
    bad = c.post(f"/api/review-issues/{issue['id']}/checks", json={"disposition": "closed", "reason": "done", "repair": "", "verification": "", "expected_revision": 1})
    assert bad.status_code == 422
    good = c.post(f"/api/review-issues/{issue['id']}/checks", json={"disposition": "closed", "reason": "fixed", "repair": "Added evidence", "verification": "Rechecked source", "expected_revision": 1})
    assert good.status_code == 200
    ledger = c.get(f"/api/projects/{p['id']}/review").json()
    assert ledger["issues"][0]["checks"][0]["repair"] == "Added evidence"


def test_complete_chain_is_still_user_attested(tmp_path):
    c, wf = setup_review(tmp_path)
    p, artifact = project_artifact(wf)
    source = wf.add_text_source(p["id"], "source", "The primary claim is supported.", "text", "full")
    claim = c.post(f"/api/projects/{p['id']}/claims", json=claim_payload(artifact, references=[source["id"]])).json()
    check = c.post(f"/api/claims/{claim['id']}/checks", json={"result": "supported", "method": "manual source check", "scope": "full source", "expected_plan_version": 1})
    assert check.status_code == 200
    coverage = c.post(f"/api/projects/{p['id']}/coverage", json={"artifact_id": artifact["id"], "conclusion": "complete", "notes": "all claims checked", "expected_plan_version": 1})
    assert coverage.status_code == 200
    assert review_gate(wf, p["id"], artifact["id"])[0] is True
    ledger = c.get(f"/api/projects/{p['id']}/review").json()
    assert ledger["assessment"] == "human_attested"
    assert ledger["scientific_validity"] == "not_automatically_established"
    assert ledger["claims"][0]["checks"][0]["source"] == "user_attested"


def test_extract_claims_and_issues_and_semantic_precheck_never_satisfies_export_gate(tmp_path, monkeypatch):
    import json
    from server.app import create_app
    from server.integrations import llm

    def fake_llm(settings, input_items, *, instructions="", tools=None, request_id=None):
        assert "独立语义核验员" in instructions
        return {
            "id": request_id, "status": "completed",
            "text": "```json semantic_support\n" + json.dumps({
                "verdict": "entailed", "cross_lingual": True,
                "quote_anchor": "Aerobic exercise improved sleep quality",
                "rationale": "英文摘要与中文主张在方向上一致",
            }, ensure_ascii=False) + "\n```",
            "output": [], "tool_calls": [], "usage": {"input_tokens": 12, "output_tokens": 8}, "raw": {},
        }

    monkeypatch.setattr(llm, "responses_request", fake_llm)
    app = create_app(tmp_path)
    wf = app.state.workflow
    with TestClient(app) as c:
        token = c.get("/api/bootstrap").json()["csrf_token"]
        c.headers.update({"X-CSRF-Token": token})
        c.patch("/api/settings", json={"api_key": "k", "model": "gpt-test", "paid_calls_enabled": True, "budget_mode": "monitor"})
        p = c.post("/api/projects", json={"title": "Sem", "goal": "g", "mode": "live"}).json()
        pid = p["id"]
        src = wf.add_text_source(pid, "English abstract", "Aerobic exercise improved sleep quality in older adults.", "literature", "abstract")
        exec_art = wf._create_artifact(pid, "S4", "execution_record", "执行结果", json.dumps({"hypotheses": {"H1": {"statistic": 0.642}}}))
        ms_text = f"# 结果\n\n已有研究表明有氧运动能够改善老年人睡眠质量 [{src['id']}]。\n\nH1 的相关系数结果表明统计量为 0.642，发现显著关联 [src_missing0000]。"
        ms = wf.create_manuscript(pid, ms_text, "稿件", None)
        wf._create_artifact(pid, "S7", "kill_argument", "致命反驳检查", json.dumps({
            "severity": "major_resolvable_by_revision",
            "kill_arguments": [{"title": "潜在混杂", "attack": "未控制年龄变量", "survives_defense": True, "remedy": "reframe_and_downgrade_claim"}],
        }))

        # 1. Extract literal candidate claims
        extracted = c.post(f"/api/projects/{pid}/claims/extract", json={"artifact_id": ms["id"], "auto_register": True})
        assert extracted.status_code == 200
        reg_claims = extracted.json()["registered"]
        assert len(reg_claims) == 2
        assert src["id"] in json.loads(reg_claims[0]["dependencies"])
        assert exec_art["id"] in json.loads(reg_claims[1]["dependencies"])
        # Re-running skips duplicates
        again = c.post(f"/api/projects/{pid}/claims/extract", json={"artifact_id": ms["id"], "auto_register": True}).json()
        assert again["registered"] == [] and again["skipped_duplicates"] == 2

        # 2. Run optional cross-lingual semantic precheck on abstract-backed claim
        sem = c.post(f"/api/claims/{reg_claims[0]['id']}/semantic-check")
        assert sem.status_code == 200
        sem_body = sem.json()
        assert sem_body["verdict"] == "entailed"
        assert sem_body["effective_verdict"] == "limited_by_scope", "abstract-only source must cap semantic verdict"
        assert sem_body["satisfies_export_gate"] is False
        assert review_gate(wf, pid, ms["id"])[0] is False, "AI semantic precheck must NEVER satisfy human review gate"

        # 3. Extract issues from kill_argument and evaluation signals
        issues_res = c.post(f"/api/projects/{pid}/review-issues/extract", json={"artifact_id": ms["id"], "auto_register": True})
        assert issues_res.status_code == 200
        assert len(issues_res.json()["registered"]) >= 2
        ledger = c.get(f"/api/projects/{pid}/review").json()
        assert ledger["claims"][0]["latest_semantic_precheck"]["effective_verdict"] == "limited_by_scope"

        # 4. Archive & restore preserves semantic_prechecks cleanly
        zip_bytes = c.get(f"/api/projects/{pid}/export?format=zip").content
        restored = c.post("/api/projects/restore", files={"file": ("sem.zip", zip_bytes, "application/zip")})
        assert restored.status_code == 200
        restored_ledger = c.get(f"/api/projects/{restored.json()['id']}/review").json()
        assert restored_ledger["claims"][0]["latest_semantic_precheck"]["effective_verdict"] == "limited_by_scope"
