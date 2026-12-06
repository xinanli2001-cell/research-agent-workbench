from __future__ import annotations

import json

from server.assurance import (
    assumption_check, deterministic_audit, deterministic_kill_triggers, deterministic_manuscript_audit,
    deterministic_novelty_check, independence, model_family, needs_manuscript_revision, normalize_audit,
    normalize_claim_verdicts, normalize_kill_argument, normalize_manuscript_audit, normalize_novelty_check,
    reviewer_settings, uncalled_functions,
)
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


def test_novelty_check_fail_closed_rules():
    sources = [
        {"id": "src_1", "title": "Exercise duration and sleep quality in adults", "read_scope": "abstract",
         "content": "Exercise duration improves sleep quality in adults across longitudinal cohorts."},
        {"id": "src_2", "title": "Physical activity and sleep outcomes", "read_scope": "abstract",
         "content": "Weekly physical activity duration is associated with better sleep quality scores."},
    ]
    precheck = deterministic_novelty_check("exercise duration sleep quality adults", [{"id": "H1", "statement": "exercise duration improves sleep quality"}], sources, [])
    assert precheck["readable_sources"] == 2 and precheck["max_lexical_overlap"] >= 0.7

    # High lexical overlap downgrades novel_angle -> incremental, and fake source_ids are stripped
    high_overlap = normalize_novelty_check(
        {"status": "novel_angle", "closest_works": [{"source_id": "src_1", "relation": "related_method", "summary": "close"}, {"source_id": "src_fake", "relation": "background"}]},
        precheck, {"src_1", "src_2"},
    )
    assert high_overlap["status"] == "incremental"
    assert high_overlap["discarded_references"] == ["src_fake"]
    assert [w["source_id"] for w in high_overlap["closest_works"]] == ["src_1"]

    # direct_overlap forces overlapping
    direct = normalize_novelty_check(
        {"status": "novel_angle", "closest_works": [{"source_id": "src_1", "relation": "direct_overlap", "summary": "same study"}]},
        precheck, {"src_1", "src_2"},
    )
    assert direct["status"] == "overlapping"

    # Fewer than 2 readable sources forces insufficient_literature on novel_angle
    sparse = deterministic_novelty_check("quantum catalysis", [], [sources[0]], [])
    downgraded = normalize_novelty_check({"status": "novel_angle"}, sparse, {"src_1"})
    assert downgraded["status"] == "insufficient_literature"


def test_manuscript_audit_and_kill_argument_normalizers():
    eval_snap = {
        "execution_record_id": "art_exec",
        "metrics": {
            "claim_count": 2, "unresolved_citations": ["src_missing"], "numeric_consistency_rate": 0.5,
            "claims_exceeding_verdict": 1, "causal_language_flags": 1, "significance_flags": 0,
            "novelty_overclaim_flags": 1, "limited_scope_citations": ["src_1"], "experiment_audit_overall": "FAIL",
        },
        "failure_mode_signals": {"memory_degradation": {"items": ["H9"]}},
    }
    det = deterministic_manuscript_audit("# 草稿\n\nTODO: 待补充。\n\n结果证明运动导致提升。", eval_snap, causal_allowed=False)
    assert det["placeholder_hygiene"]["status"] == "FAIL"
    assert det["internal_consistency"]["status"] == "FAIL"
    assert det["self_contained_method"]["status"] == "WARN"
    assert det["limitations_disclosure"]["status"] == "FAIL"
    assert det["overclaim_control"]["status"] == "FAIL"

    # Reviewer claiming PASS cannot override deterministic FAIL; omitted dimensions become BLOCKED
    audited = normalize_manuscript_audit({"dimensions": {"placeholder_hygiene": {"status": "PASS", "findings": []}}}, det)
    assert audited["dimensions"]["placeholder_hygiene"]["status"] == "FAIL"
    assert audited["dimensions"]["structure_completeness"]["status"] == "BLOCKED"
    assert audited["overall"] == "FAIL"

    triggers = deterministic_kill_triggers({"overall": "FAIL"}, {"H1": {"final": "no"}}, eval_snap["metrics"], {"status": "overlapping"})
    assert triggers["fatal"] and triggers["major"]
    killed = normalize_kill_argument({"severity": "minor_or_none", "kill_arguments": [], "claim_downgrade_required": False}, triggers)
    assert killed["severity"] == "fatal_unresolvable_without_new_data" and killed["claim_downgrade_required"] is True
    gate = needs_manuscript_revision(audited, killed, [{"decision": "accept"}], eval_snap["metrics"])
    assert gate["needed"] is True and len(gate["reasons"]) >= 4


def test_evaluation_flags_novelty_overclaim(tmp_path, monkeypatch):
    from server.evaluation import evaluate_project
    with live_app(tmp_path, monkeypatch, model=lambda *a, **k: None) as (client, wf):
        pid = create_live_project(client)["id"]
        wf._create_artifact(pid, "S2", "novelty_check", "文献查新与贡献边界", json.dumps({"status": "overlapping", "closest_works": [], "enforcement": []}))
        wf._create_artifact(pid, "S6", "manuscript", "稿件", "本研究首次证明了该变量之间的全新规律，填补了空白。\n\n但本研究并非首次讨论这一背景问题。")
        report = evaluate_project(wf, pid)
        assert report["metrics"]["novelty_status"] == "overlapping"
        assert report["metrics"]["novelty_overclaim_flags"] == 1
        assert report["failure_mode_signals"]["overexcitement"]["flagged"] is True


def test_bounded_auto_revision_loop_revises_manuscript_and_converges(tmp_path, monkeypatch):
    calls = []

    def model(settings, input_items, *, instructions="", tools=None, request_id=None):
        payload = json.loads(input_items[0]["content"]) if isinstance(input_items, list) and isinstance(input_items[0].get("content"), str) else {}
        calls.append(instructions[:50])

        def reply(text):
            return {"id": request_id, "status": "completed", "text": text, "output": [], "tool_calls": [], "usage": {"input_tokens": 5, "output_tokens": 5}, "raw": {}}

        if "形成可编辑的研究草稿" in instructions:
            # Round 1 draft deliberately contains TODO, fake citation, and causal overclaim
            return reply("# 初稿\n\nTODO: 补充方法。\n\n研究首次证明运动导致睡眠显著改善 [src_deadbeef]。\n\n```json state_update\n{\"research_question\": \"运动与睡眠关系\"}\n```")
        if "零上下文冷读审计" in instructions:
            assert "goal" not in payload and "research_memory" not in payload
            ms_text = payload["manuscript"]["content"]
            status = "FAIL" if "TODO" in ms_text else "PASS"
            dims = {k: {"status": status, "findings": ["issue"] if status == "FAIL" else []} for k in (
                "placeholder_hygiene", "internal_consistency", "self_contained_method", "limitations_disclosure", "overclaim_control", "structure_completeness"
            )}
            return reply("```json manuscript_audit\n" + json.dumps({"dimensions": dims, "blocking_issues": ["清理占位符与越界因果"] if status == "FAIL" else []}) + "\n```")
        if "致命反驳 Kill-Argument 检查" in instructions:
            flawed = "导致" in payload["manuscript"]["content"]
            body = {
                "severity": "major_resolvable_by_revision" if flawed else "minor_or_none",
                "kill_arguments": [{"title": "因果越界", "attack": "观察性数据不支持因果", "survives_defense": flawed, "remedy": "reframe_and_downgrade_claim"}],
                "claim_downgrade_required": flawed,
                "required_revisions": ["改为相关表述并披露局限"] if flawed else [],
            }
            return reply("```json kill_argument\n" + json.dumps(body, ensure_ascii=False) + "\n```")
        if "审查 A" in instructions or "审查 B" in instructions:
            ms = next(a for a in payload["artifacts"] if a["kind"] == "manuscript")
            flawed = "TODO" in ms["content"]
            decision = "major_revision" if flawed else "accept"
            overall = 4 if flawed else 8
            return reply("审稿报告\n```json review_scores\n" + json.dumps({"soundness": 4, "evidence": 4, "novelty": 3, "clarity": 4, "reproducibility": 4, "overall": overall, "decision": decision}) + "\n```")
        if "综合两份" in instructions:
            assert "manuscript_audit" in payload and "kill_argument" in payload
            return reply("审查综合：请删除虚构引用、移除因果措辞并补充样本与局限说明。")
        if "根据审查综合与审计结论返修当前稿件" in instructions:
            src_id = payload["sources"][0]["id"]
            clean = (
                f"# 修订稿\n\n基于样本数据与相关性检验方法，本研究考察运动时长与睡眠质量的关联 [{src_id}]。\n\n"
                "观察性分析显示两者呈正相关关系，非实验设计不能作因果推断。\n\n"
                "研究局限性：当前文献依据仅限于摘要范围，且潜在混杂因素尚待后续前瞻性研究验证。\n\n"
                "```json state_update\n{\"key_decisions\": [\"按审稿意见收窄为相关结论\"]}\n```"
            )
            return reply(clean)
        raise AssertionError("unexpected call: " + instructions[:80])

    with live_app(tmp_path, monkeypatch, model=model) as (client, wf):
        assert client.patch("/api/settings", json={"max_review_rounds": 3}).status_code == 200
        pid = create_live_project(client)["id"]
        client.post(f"/api/projects/{pid}/sources/text", json={"title": "Prior cohort", "content": "Exercise duration was associated with sleep quality in adult cohorts.", "kind": "literature", "read_scope": "abstract"})
        client.post(f"/api/projects/{pid}/runs", json={"command_id": "rev-loop", "plan_version": 1, "max_steps": 2, "start_stage": "S6"})
        final = wait_run(client, pid, lambda r, _: r["status"] in {"completed", "failed", "paused"}, timeout=15)
        assert final["runs"][0]["status"] == "completed", final["runs"][0]

        manuscripts = [a for a in final["artifacts"] if a["kind"] == "manuscript"]
        assert len(manuscripts) == 2, "must preserve initial S6 draft and v2 auto-revised manuscript"
        assert {m["version"] for m in manuscripts} == {1, 2}
        assert all(m["stage"] == "S6" for m in manuscripts)
        syntheses = [a for a in final["artifacts"] if a["kind"] == "review_synthesis"]
        assert len(syntheses) == 2, "should converge on round 2 without running round 3"

        eval_report = client.get(f"/api/projects/{pid}/evaluation").json()
        assert eval_report["manuscript"]["version"] == 2
        assert eval_report["metrics"]["unresolved_citations"] == []
        assert eval_report["metrics"]["causal_language_flags"] == 0
        assert eval_report["metrics"]["manuscript_audit_overall"] == "PASS"
        assert eval_report["metrics"]["kill_argument_severity"] == "minor_or_none"
        assert eval_report["process"]["review_rounds"] == 2
        assert eval_report["process"]["manuscript_versions"] == 2

        # Archive & restore must validate all multi-round dependencies cleanly
        archive = client.get(f"/api/projects/{pid}/export", params={"format": "zip", "accepted": "false"})
        assert archive.status_code == 200
        restored = client.post("/api/projects/restore", files={"file": ("loop.zip", archive.content, "application/zip")})
        assert restored.status_code == 200


def test_bounded_auto_revision_loop_stops_at_cap_when_fatal_remains(tmp_path, monkeypatch):
    def model(settings, input_items, *, instructions="", tools=None, request_id=None):
        def reply(text):
            return {"id": request_id, "status": "completed", "text": text, "output": [], "tool_calls": [], "usage": {"input_tokens": 5, "output_tokens": 5}, "raw": {}}

        if "零上下文冷读审计" in instructions:
            dims = {k: {"status": "PASS", "findings": []} for k in (
                "placeholder_hygiene", "internal_consistency", "self_contained_method", "limitations_disclosure", "overclaim_control", "structure_completeness"
            )}
            return reply("```json manuscript_audit\n" + json.dumps({"dimensions": dims, "blocking_issues": []}) + "\n```")
        if "致命反驳 Kill-Argument 检查" in instructions:
            return reply("```json kill_argument\n" + json.dumps({"severity": "minor_or_none", "kill_arguments": [], "claim_downgrade_required": False}) + "\n```")
        if "审查 A" in instructions or "审查 B" in instructions:
            return reply("审稿报告\n```json review_scores\n{\"overall\": 6, \"decision\": \"minor_revision\"}\n```")
        if "综合两份" in instructions:
            return reply("综合意见：实验审计未通过，需补做真实计算。")
        if "根据审查综合与审计结论返修当前稿件" in instructions:
            return reply("# 降级修订稿\n\n基于现有记录，当前计算存在完整性硬伤，H1 仅作待复核探索，局限性显著。")
        return reply("# 初稿\n\n基于样本数据初步报告结果，局限性待核查。")

    with live_app(tmp_path, monkeypatch, model=model) as (client, wf):
        assert client.patch("/api/settings", json={"max_review_rounds": 2}).status_code == 200
        pid = create_live_project(client)["id"]
        wf._create_artifact(pid, "S4", "experiment_audit", "实验完整性审计", json.dumps({"overall": "FAIL", "dimensions": {"result_existence": {"description": "d", "status": "FAIL", "findings": ["hardcoded"]}}}))
        client.post(f"/api/projects/{pid}/runs", json={"command_id": "cap-run", "plan_version": 1, "max_steps": 2, "start_stage": "S6"})
        final = wait_run(client, pid, lambda r, _: r["status"] in {"completed", "failed", "paused"}, timeout=15)
        assert final["runs"][0]["status"] == "completed"
        assert len([a for a in final["artifacts"] if a["kind"] == "manuscript"]) == 2
        assert len([a for a in final["artifacts"] if a["kind"] == "kill_argument"]) == 2
        assert any(e["type"] == "assurance.review_cap_reached" for e in final["events"])
