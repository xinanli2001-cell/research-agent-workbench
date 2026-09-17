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
