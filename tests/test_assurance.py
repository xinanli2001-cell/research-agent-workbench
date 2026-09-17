from __future__ import annotations

import json

from server.assurance import (assumption_check, deterministic_audit, independence, model_family, normalize_audit,
                              normalize_claim_verdicts, reviewer_settings, uncalled_functions)
from server.security import Security
from tests.test_runner import create_live_project, live_app, wait_run

CONTRACT = {"hypotheses": [{"id": "H1"}, {"id": "H2"}], "datasets": [{"source_id": "s", "missing_data_rule": "listwise deletion"}]}


def test_model_family_and_independence():
    assert model_family({"model": "claude-opus-5"}) == "anthropic"
    assert model_family({"model": "gpt-6-astra"}) == "openai"
    assert model_family({"model": "deepseek-flash"}) == "deepseek"
    assert model_family({"model": "my-endpoint", "api_protocol": "gemini"}) == "google"
    executor = {"model": "deepseek-flash", "reviewer_enabled": True, "reviewer_model": "claude-opus-5", "reviewer_api_key": "k", "api_key": "e"}
    reviewer = reviewer_settings(executor)
    assert reviewer["model"] == "claude-opus-5" and reviewer["api_key"] == "k"
    assert independence(executor, reviewer)["mode"] == "cross_family"
    assert independence(executor, None)["mode"] == "same_model_fallback"
    assert reviewer_settings({**executor, "reviewer_api_key": None}) is None
    assert independence({"model": "gpt-a"}, {"model": "gpt-b"})["mode"] == "same_family"


def test_deterministic_audit_flags_hardcoded_results_dead_code_and_undeclared_choices():
    code = "import json\ndef unused_metric(x):\n    return x\nr = 0.4231\njson.dump({'hypotheses': {'H1': {'statistic': r}}}, open('/output/results.json','w'))\n"
    results = {"hypotheses": {"H1": {"statistic": 0.4231}}, "assumptions": [{"topic": "outliers", "decision": "dropped |z|>3"}]}
    audit = deterministic_audit(code, results, CONTRACT)
    assert audit["result_existence"]["status"] == "FAIL"
    assert any("H2" in f for f in audit["result_existence"]["findings"])
    assert audit["dead_code"]["findings"] == ["函数 unused_metric（第 2 行）已定义但未被调用"]
    findings = assumption_check(results, CONTRACT)["findings"]
    assert any("缺失处理" in f for f in findings) and any("outliers" in f for f in findings)
    assert uncalled_functions("def main():\n    pass\n") == []


def test_normalize_audit_blocks_missing_dimensions_and_keeps_worse_status():
    deterministic = {"result_existence": {"status": "FAIL", "findings": ["hardcoded"]}}
    merged = normalize_audit({"dimensions": {"result_existence": {"status": "PASS", "evidence": []}, "dead_code": {"status": "PASS"}}}, deterministic)
    assert merged["dimensions"]["result_existence"]["status"] == "FAIL"
    assert merged["dimensions"]["scope_assessment"]["status"] == "BLOCKED"
    assert merged["overall"] == "FAIL"
    assert normalize_audit(None, {})["overall"] == "BLOCKED"


def test_claim_verdicts_fail_closed_rules():
    prechecks = {"H1": {"status": "verified", "criterion_met": False}, "H2": {"status": "missing"}, "H3": {"status": "verified", "criterion_met": True}, "H4": {"status": "verified"}}
    block = {"claims": [{"id": "H1", "claim_supported": "yes", "confidence": "high"}, {"id": "H2", "claim_supported": "yes"}, {"id": "H3", "claim_supported": "partial", "confidence": "medium"}]}
    verdicts = normalize_claim_verdicts(block, prechecks, "FAIL")
    assert verdicts["H1"]["final"] == "partial"
    assert verdicts["H2"]["final"] == "no"
    assert verdicts["H3"]["final"] == "partial" and verdicts["H3"]["confidence"] == "low"
    assert verdicts["H4"]["final"] == "unreviewed"


def test_reviewer_key_is_stored_separately(tmp_path):
    security = Security(tmp_path)
    security.set_api_key("executor")
    security.set_reviewer_api_key("reviewer")
    security.clear_api_key()
    assert security.api_key() is None and security.reviewer_api_key() == "reviewer"
    assert oct((tmp_path / "secrets.json").stat().st_mode & 0o777) == "0o600"


def test_required_reviewer_halts_before_review_call(tmp_path, monkeypatch):
    calls = []

    def model(settings, input_items, *, instructions="", tools=None, request_id=None):
        calls.append(instructions)
        return {"id": request_id, "status": "completed", "text": "稿件", "output": [], "tool_calls": [], "usage": {"input_tokens": 1, "output_tokens": 1}, "raw": {}}

    with live_app(tmp_path, monkeypatch, model=model) as (client, wf):
        client.patch("/api/settings", json={"reviewer_required": True})
        pid = create_live_project(client)["id"]
        client.post(f"/api/projects/{pid}/runs", json={"command_id": "r", "plan_version": 1, "max_steps": 2, "start_stage": "S6"})
        final = wait_run(client, pid, lambda r, _: r["status"] in {"waiting_resource", "completed", "failed"})
        assert final["runs"][0]["status"] == "waiting_resource" and "独立审查模型" in final["runs"][0]["error"]
        assert not any("审查 A" in text for text in calls)


def test_evaluation_flags_manuscript_stronger_than_verdict(tmp_path, monkeypatch):
    from server.evaluation import evaluate_project
    with live_app(tmp_path, monkeypatch, model=lambda *a, **k: None) as (client, wf):
        pid = create_live_project(client)["id"]
        wf._create_artifact(pid, "S5", "claim_verdicts", "判定", json.dumps({"verdicts": {"H1": {"final": "no"}, "H2": {"final": "partial"}}, "experiment_audit_overall": "WARN"}))
        wf._create_artifact(pid, "S4", "experiment_audit", "审计", json.dumps({"overall": "WARN", "dimensions": {"dead_code": {"status": "WARN", "findings": []}}}))
        wf._create_artifact(pid, "S6", "manuscript", "稿件", "结果表明 H1 得到支持，效应很明显。\n\nH2 仅得到部分支持，仍需更多样本。")
        report = evaluate_project(wf, pid)
        assert report["metrics"]["claims_exceeding_verdict"] == 1
        assert report["metrics"]["experiment_audit_overall"] == "WARN"
        assert report["metrics"]["claim_verdict_counts"] == {"yes": 0, "partial": 1, "no": 1, "unreviewed": 0}
        assert report["failure_mode_signals"]["overexcitement"]["flagged"]


def test_stage_memory_cannot_exceed_claim_verdicts(tmp_path, monkeypatch):
    with live_app(tmp_path, monkeypatch, model=lambda *a, **k: None) as (client, wf):
        pid = create_live_project(client)["id"]
        wf._create_artifact(pid, "S5", "claim_verdicts", "判定", json.dumps({"verdicts": {"H1": {"final": "partial"}, "H2": {"final": "no"}, "H3": {"final": "unreviewed"}, "H4": {"final": "yes"}}}))
        update = {"hypotheses": [{"id": "H1", "status": "supported"}, {"id": "H2", "status": "partially_supported"}, {"id": "H3", "status": "supported"}, {"id": "H4", "status": "supported"}, {"id": "H5", "status": "supported"}]}
        clamped = wf.runner.clamp_to_verdicts(pid, update, "art_x")
        assert [h["status"] for h in clamped["hypotheses"]] == ["partially_supported", "not_supported", "tested", "supported", "supported"]
