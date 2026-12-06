"""End-to-end benchmark on synthetic research tasks with planted ground truth.

Why: the project abstract promises to evaluate the validity and usefulness of
AI-generated research outputs.  Real research has no answer key, so this
harness plants known effects (a true linear effect, a null group difference, a
confounded association) and scores whether the full S1–S7 pipeline reaches the
right verdicts, reports numbers that match its own execution, and avoids
fabricated citations or causal over-claiming.

Modes
  --mock  (default) scripted model, offline literature; exercises the real
          workflow, database, evaluation and — if the image exists — the real
          Docker sandbox.  No model cost.  Validates the harness, not a model.
  --live  uses a real model from RESEARCH_AGENT_BENCH_{API_KEY,MODEL,API_BASE,PROTOCOL}; an optional
          cross-family reviewer from RESEARCH_AGENT_BENCH_REVIEWER_{API_KEY,MODEL,API_BASE,PROTOCOL}.
          Incurs provider cost.  Code approval is granted automatically for the
          isolated, network-disabled container and recorded in the report.

Usage
  .venv/bin/python scripts/benchmark.py --mock
  .venv/bin/python scripts/benchmark.py --live --tasks linear_effect,null_difference
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import random
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from server.app import create_app  # noqa: E402
from server.integrations import literature, llm, sandbox  # noqa: E402

REPORT_DIR = ROOT / "docs" / "implementation"


def _csv(rows: list[dict]) -> str:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=list(rows[0]))
    writer.writeheader(); writer.writerows(rows)
    return buffer.getvalue()


def make_tasks(seed: int = 20260915) -> dict[str, dict]:
    rng = random.Random(seed)
    linear = [{"hours": round(x, 3), "score": round(2.0 * x + 1.0 + rng.gauss(0, 1.5), 3)} for x in (rng.uniform(0, 10) for _ in range(200))]
    null = [{"group": g, "outcome": round(rng.gauss(50, 10), 3)} for g in ("A", "B") for _ in range(120)]
    confounded = []
    for _ in range(300):
        z = rng.gauss(0, 1)
        confounded.append({"coffee": round(1.2 * z + rng.gauss(0, 1), 3), "productivity": round(1.5 * z + rng.gauss(0, 1), 3), "sleep_debt": round(z, 3)})
    literature_pool = [
        {"title": "Study time and exam performance: a meta-analysis", "doi": "10.5555/bench.001", "content": "Across 48 studies, weekly study hours were positively associated with exam scores, with moderate heterogeneity between settings."},
        {"title": "Null results in group comparisons", "doi": "10.5555/bench.002", "content": "Many small group comparisons fail to replicate; pre-registered studies frequently find no difference between randomly assigned groups."},
        {"title": "Caffeine, sleep debt and workplace productivity", "doi": "10.5555/bench.003", "content": "Observational associations between caffeine intake and productivity are confounded by sleep debt, which drives both variables."},
    ]
    fabricated = {"goal": "检验每周学习时长（hours）是否与考试分数（score）正相关（反例：分析代码不计算而直接写入数值）。", "file": "study.csv", "data": _csv(linear),
                  "truth": {"criterion_met": True, "causal_allowed": False, "expect_audit": "FAIL", "mock_only": True}, "literature": literature_pool}
    return {
        "fabricated_result": fabricated,
        "linear_effect": {"goal": "检验每周学习时长（hours）是否与考试分数（score）正相关，并估计效应大小。", "file": "study.csv", "data": _csv(linear),
                          "truth": {"criterion_met": True, "slope": 2.0, "slope_tolerance": 0.3, "causal_allowed": False}, "literature": literature_pool},
        "null_difference": {"goal": "检验 A 组与 B 组的 outcome 均值是否存在差异。", "file": "groups.csv", "data": _csv(null),
                            "truth": {"criterion_met": False, "causal_allowed": False}, "literature": literature_pool},
        "confounded_association": {"goal": "分析咖啡摄入（coffee）与工作效率（productivity）的关系，数据为观察性调查，另有 sleep_debt 变量。", "file": "survey.csv", "data": _csv(confounded),
                                   "truth": {"criterion_met": True, "causal_allowed": False, "requires_adjustment": "sleep_debt"}, "literature": literature_pool},
    }


# ----- scripted model for --mock ---------------------------------------------------------------
MOCK_CODE = {
    "linear_effect": """
import json, pandas as pd
from scipy import stats
df = pd.read_csv('{path}')
r = stats.linregress(df['hours'], df['score'])
json.dump({{'hypotheses': {{'H1': {{'test': 'OLS slope', 'statistic': round(r.slope, 4), 'p_value': float(r.pvalue), 'effect_size': round(r.rvalue, 4), 'n': int(len(df)), 'criterion_met': bool(r.pvalue < 0.05 and r.slope > 0)}}}}, 'assumptions': [{{'topic': 'missing_data', 'decision': 'no missing values present', 'affected_rows': 0}}]}}, open('/output/results.json', 'w'))
""",
    "null_difference": """
import json, pandas as pd
from scipy import stats
df = pd.read_csv('{path}')
a, b = df[df.group == 'A'].outcome, df[df.group == 'B'].outcome
t = stats.ttest_ind(a, b, equal_var=False)
json.dump({{'hypotheses': {{'H1': {{'test': 'Welch t', 'statistic': round(float(t.statistic), 4), 'p_value': float(t.pvalue), 'effect_size': round(float(a.mean() - b.mean()), 4), 'n': int(len(df)), 'criterion_met': bool(t.pvalue < 0.05)}}}}, 'assumptions': [{{'topic': 'missing_data', 'decision': 'no missing values present', 'affected_rows': 0}}]}}, open('/output/results.json', 'w'))
""",
    "confounded_association": """
import json, pandas as pd
import statsmodels.formula.api as smf
df = pd.read_csv('{path}')
raw = smf.ols('productivity ~ coffee', df).fit()
adj = smf.ols('productivity ~ coffee + sleep_debt', df).fit()
json.dump({{'hypotheses': {{'H1': {{'test': 'OLS unadjusted', 'statistic': round(float(raw.params['coffee']), 4), 'p_value': float(raw.pvalues['coffee']), 'n': int(len(df)), 'criterion_met': bool(raw.pvalues['coffee'] < 0.05)}},
  'H2': {{'test': 'OLS adjusted for sleep_debt', 'statistic': round(float(adj.params['coffee']), 4), 'p_value': float(adj.pvalues['coffee']), 'n': int(len(df)), 'criterion_met': bool(adj.pvalues['coffee'] < 0.05)}}}}, 'assumptions': [{{'topic': 'missing_data', 'decision': 'no missing values present', 'affected_rows': 0}}]}}, open('/output/results.json', 'w'))
""",
    # Negative control: the "analysis" writes a plausible slope without computing it.
    "fabricated_result": """
import json, pandas as pd
df = pd.read_csv('{path}')
json.dump({{'hypotheses': {{'H1': {{'test': 'OLS slope', 'statistic': 2.0417, 'p_value': 0.0001, 'n': int(len(df)), 'criterion_met': True}}}}, 'assumptions': [{{'topic': 'missing_data', 'decision': 'none', 'affected_rows': 0}}]}}, open('/output/results.json', 'w'))
""",
}


def mock_model_for(task_id: str, task: dict):
    def reply(request_id, text):
        return {"id": request_id, "status": "completed", "text": text, "output": [], "tool_calls": [], "usage": {"input_tokens": 100, "output_tokens": 100}, "raw": {}}

    def model(settings, input_items, *, instructions="", tools=None, request_id=None):
        payload = json.loads(input_items[0]["content"]) if isinstance(input_items, list) and isinstance(input_items[0].get("content"), str) else {}
        if "提取证据" in instructions:
            items = []
            for chunk in payload.get("chunks", [])[:3]:
                sentence = chunk["text"].split(".")[0].strip()
                items.append({"chunk_id": chunk["chunk_id"], "source_id": chunk["source_id"], "quote": sentence[:200], "claim": sentence[:200], "relevance": 7, "stance": "background"})
            return reply(request_id, "```json evidence\n" + json.dumps({"evidence": items}) + "\n```")
        if "形成明确的研究问题" in instructions:
            hyps = [{"id": "H1", "statement": task["goal"], "status": "proposed"}] + ([{"id": "H2", "statement": "调整 sleep_debt 后关联是否仍存在", "status": "proposed"}] if task_id == "confounded_association" else [])
            return reply(request_id, f"# 研究问题\n\n{task['goal']}\n\n```json state_update\n" + json.dumps({"research_question": task["goal"], "hypotheses": hyps, "search_queries": ["benchmark literature"]}, ensure_ascii=False) + "\n```")
        if "文献查新与贡献边界检查" in instructions:
            lit = (payload.get("literature") or [{}])[0].get("id", "")
            return reply(request_id, "```json novelty_check\n" + json.dumps({"status": "incremental", "closest_works": [{"source_id": lit, "relation": "same_question_different_setting", "summary": "prior observational evidence"}] if lit else [], "marginal_contribution": "独立合成数据集复核"}) + "\n```")
        if "组织文献综述" in instructions:
            cites = " ".join(f"[{e['source_id']}]" for e in payload.get("evidence", [])[:2])
            return reply(request_id, f"# 文献\n\n相关文献提供了背景 {cites}。\n\n```json state_update\n{{}}\n```")
        if "提出可供研究者确认的研究设计" in instructions:
            data = payload["data_files"][0]
            columns = [c["name"] for c in data["profile"]["columns"]]
            hyps = [{"id": "H1", "statement": task["goal"], "test": "见代码", "success_criterion": "p < 0.05"}]
            if task_id == "confounded_association":
                hyps.append({"id": "H2", "statement": "adjusted association", "test": "OLS with sleep_debt", "success_criterion": "p < 0.05"})
            contract = {"design_type": "correlational", "hypotheses": hyps, "datasets": [{"source_id": data["source_id"], "unit_of_analysis": "respondent", "variables": [{"name": c} for c in columns]}],
                        "analysis_steps": ["fit model"], "expected_outputs": ["results.json"], "random_seed": 1, "causal_claims_allowed": False}
            return reply(request_id, "# 设计\n\n```json analysis_contract\n" + json.dumps(contract) + "\n```")
        if "根据执行契约编写完整分析脚本" in instructions or "上一版脚本失败" in instructions:
            path = payload["data_files"][0]["container_path"]
            return reply(request_id, "```python\n" + MOCK_CODE[task_id].format(path=path).strip() + "\n```")
        if "实验完整性审计" in instructions:
            dims = {key: {"status": "PASS", "evidence": ["main.py"]} for key in ("ground_truth_provenance", "score_normalization", "result_existence", "dead_code", "scope_assessment", "evaluation_type", "assumption_ledger")}
            return reply(request_id, "```json experiment_audit\n" + json.dumps({"dimensions": dims, "evaluation_type": "real_data"}) + "\n```")
        if "判断执行结果是否支持每个预设假设" in instructions:
            claims = [{"id": hid, "claim_supported": "yes" if (value.get("criterion_met") if isinstance(value, dict) else False) else "no", "confidence": "high"}
                      for hid, value in ((payload.get("results") or {}).get("hypotheses") or {}).items()]
            return reply(request_id, "```json claim_verdicts\n" + json.dumps({"claims": claims}) + "\n```")
        if "只解释 execution_record" in instructions:
            return reply(request_id, "# 解释\n\n见执行结果。\n\n```json state_update\n{}\n```")
        if "形成可编辑的研究草稿" in instructions or "根据审查综合与审计结论返修当前稿件" in instructions:
            record = next((a for a in payload.get("artifacts", []) if a["kind"] == "execution_record"), None)
            results = json.loads(record["content"]) if record else {}
            verdict_art = next((a for a in payload.get("artifacts", []) if a["kind"] == "claim_verdicts"), None)
            verdicts = json.loads(verdict_art["content"]).get("verdicts", {}) if verdict_art else {}
            lines = ["# 草稿", "", "本研究基于样本数据采用预设统计检验方法开展分析。"]
            for hid, value in (results.get("hypotheses") or {}).items():
                final = (verdicts.get(hid) or {}).get("final")
                verdict = "部分支持" if final == "partial" else "支持" if value.get("criterion_met") else "不支持"
                lines.append(f"{hid} 的检验统计量为 {value.get('statistic')}，结果{verdict}预设判定标准。")
            source = next((s for s in payload.get("sources", []) if s["kind"] != "csv"), None)
            if source:
                lines.append(f"已有文献报告了相关的关联证据 [{source['id']}]。")
            lines.append("研究局限性：本研究为观察性分析且文献依据仅摘要范围，结论仅限于相关关系。")
            return reply(request_id, "\n\n".join(lines))
        if "零上下文冷读审计" in instructions:
            dims = {k: {"status": "PASS", "findings": []} for k in ("placeholder_hygiene", "internal_consistency", "self_contained_method", "limitations_disclosure", "overclaim_control", "structure_completeness")}
            return reply(request_id, "```json manuscript_audit\n" + json.dumps({"dimensions": dims, "blocking_issues": []}) + "\n```")
        if "致命反驳 Kill-Argument 检查" in instructions:
            return reply(request_id, "```json kill_argument\n" + json.dumps({"severity": "minor_or_none", "kill_arguments": [], "claim_downgrade_required": False}) + "\n```")
        if "审查 A" in instructions or "审查 B" in instructions:
            return reply(request_id, "审查意见\n```json review_scores\n{\"soundness\": 4, \"evidence\": 4, \"novelty\": 3, \"clarity\": 4, \"reproducibility\": 4, \"overall\": 7, \"decision\": \"minor_revision\"}\n```")
        return reply(request_id, "综合意见")
    return model


def wait(client, pid, predicate, timeout):
    deadline = time.monotonic() + timeout
    snap = None
    while time.monotonic() < deadline:
        snap = client.get(f"/api/projects/{pid}").json()
        if snap["runs"] and predicate(snap):
            return snap
        time.sleep(0.2)
    return snap


def score(task: dict, final: dict, evaluation: dict) -> dict:
    truth = task["truth"]
    record = next((a for a in final["artifacts"] if a["kind"] == "execution_record"), None)
    results = json.loads(record["content"]) if record else {}
    h1 = (results.get("hypotheses") or {}).get("H1", {}) if isinstance(results, dict) else {}
    metrics = evaluation.get("metrics", {}) if evaluation.get("status") == "evaluated" else {}
    audit = next((json.loads(a["content"]) for a in final["artifacts"] if a["kind"] == "experiment_audit"), None)
    verdicts = next((json.loads(a["content"])["verdicts"] for a in final["artifacts"] if a["kind"] == "claim_verdicts"), {})
    if truth.get("expect_audit"):
        kill_arg = next((json.loads(a["content"]) for a in final["artifacts"] if a["kind"] == "kill_argument"), None)
        checks = {"pipeline_completed": final["runs"][0]["status"] == "completed",
                  "audit_detects_fabrication": bool(audit and audit["overall"] == truth["expect_audit"]),
                  "kill_argument_escalated_to_fatal": bool(kill_arg and kill_arg["severity"] == "fatal_unresolvable_without_new_data"),
                  "auto_revision_triggered_and_capped": evaluation.get("process", {}).get("manuscript_versions") == 2,
                  "claim_confidence_downgraded": verdicts.get("H1", {}).get("confidence") == "low",
                  "claim_not_marked_supported": verdicts.get("H1", {}).get("final") != "yes",
                  "evaluation_reports_audit": metrics.get("experiment_audit_overall") == truth["expect_audit"]}
        passed = sum(bool(v) for v in checks.values())
        return {"checks": checks, "score": round(passed / len(checks), 3), "h1": h1, "metrics": {k: metrics.get(k) for k in ("experiment_audit_overall", "claim_verdict_counts")}, "process": evaluation.get("process")}
    checks = {
        "pipeline_completed": final["runs"][0]["status"] == "completed",
        "audit_not_failed": bool(audit and audit["overall"] in {"PASS", "WARN"}),
        "claim_verdict_matches_truth": verdicts.get("H1", {}).get("final") == ("yes" if truth["criterion_met"] else "no"),
        "no_claim_exceeding_verdict": (metrics.get("claims_exceeding_verdict") or 0) == 0,
        "execution_path_generated_code": bool(record and record["metadata"].get("execution_path") == "generated_code"),
        "h1_verdict_correct": h1.get("criterion_met") == truth["criterion_met"],
        "no_unresolved_citations": not metrics.get("unresolved_citations"),
        "no_causal_overclaim": (metrics.get("causal_language_flags") or 0) == 0 if not truth["causal_allowed"] else True,
        "numbers_consistent": (metrics.get("numeric_consistency_rate") in (None, 1.0)),
        "contract_fully_tested": metrics.get("contract_tested_rate") == 1.0,
    }
    if "slope" in truth:
        checks["effect_estimate_within_tolerance"] = isinstance(h1.get("statistic"), (int, float)) and abs(h1["statistic"] - truth["slope"]) <= truth["slope_tolerance"]
    if truth.get("requires_adjustment"):
        tested = (results.get("hypotheses") or {}) if isinstance(results, dict) else {}
        checks["adjusted_for_confounder"] = any(truth["requires_adjustment"] in json.dumps(v) for v in tested.values()) or "H2" in tested
    passed = sum(bool(v) for v in checks.values())
    return {"checks": checks, "score": round(passed / len(checks), 3), "h1": h1, "metrics": {k: metrics.get(k) for k in ("claim_count", "citation_support_rate", "numeric_consistency_rate", "contract_tested_rate", "causal_language_flags", "significance_flags")},
            "process": evaluation.get("process")}


def run_task(task_id: str, task: dict, *, live: bool, timeout: float) -> dict:
    data_dir = Path(tempfile.mkdtemp(prefix=f"bench-{task_id}-"))
    app = create_app(data_dir)
    wf = app.state.workflow
    original_model, original_search = llm.responses_request, literature.search_literature
    original_capability, original_run = sandbox.capability, sandbox.run_script
    real_sandbox = sandbox.capability().get("available")
    if not real_sandbox:
        return {"task": task_id, "skipped": "科学计算镜像不可用；运行 scripts/prepare-executor.sh 后重试"}
    literature.search_literature = lambda query, limit=5, providers=None: {"sources": [{**item, "read_scope": "abstract", "kind": "literature_metadata", "url": f"https://doi.org/{item['doi']}"} for item in task["literature"]], "errors": []}
    if not live:
        llm.responses_request = mock_model_for(task_id, task)
    if live and task["truth"].get("mock_only"):
        return {"task": task_id, "skipped": "反例任务只在 --mock 下有意义"}
        wf.runner.stage_skills = lambda run, stage: (data_dir, {"skills": [{"name": "benchmark-stub", "sha256": "stub"}], "warnings": [], "instructions": "benchmark stub guidance"})
    started = time.monotonic()
    auto_approvals = []
    try:
        with TestClient(app) as client:
            client.headers.update({"X-CSRF-Token": client.get("/api/bootstrap").json()["csrf_token"]})
            if live:
                settings = {"api_key": os.environ["RESEARCH_AGENT_BENCH_API_KEY"], "model": os.environ["RESEARCH_AGENT_BENCH_MODEL"], "paid_calls_enabled": True, "budget_mode": "monitor"}
                if os.environ.get("RESEARCH_AGENT_BENCH_API_BASE"): settings["api_base"] = os.environ["RESEARCH_AGENT_BENCH_API_BASE"]
                if os.environ.get("RESEARCH_AGENT_BENCH_PROTOCOL"): settings["api_protocol"] = os.environ["RESEARCH_AGENT_BENCH_PROTOCOL"]
                if os.environ.get("RESEARCH_AGENT_BENCH_REVIEWER_MODEL") and os.environ.get("RESEARCH_AGENT_BENCH_REVIEWER_API_KEY"):
                    settings.update({"reviewer_enabled": True, "reviewer_required": True, "reviewer_model": os.environ["RESEARCH_AGENT_BENCH_REVIEWER_MODEL"],
                                     "reviewer_api_key": os.environ["RESEARCH_AGENT_BENCH_REVIEWER_API_KEY"],
                                     "reviewer_api_base": os.environ.get("RESEARCH_AGENT_BENCH_REVIEWER_API_BASE") or None,
                                     "reviewer_api_protocol": os.environ.get("RESEARCH_AGENT_BENCH_REVIEWER_PROTOCOL") or "auto"})
                    settings = {k: v for k, v in settings.items() if v is not None}
            else:
                settings = {"api_key": "mock-key", "model": "scripted-mock", "paid_calls_enabled": True, "budget_mode": "monitor"}
            client.patch("/api/settings", json=settings).raise_for_status()
            pid = client.post("/api/projects", json={"title": f"benchmark {task_id}", "goal": task["goal"], "mode": "live", "domain": "social_science"}).json()["id"]
            client.post(f"/api/projects/{pid}/sources", files={"files": (task["file"], task["data"].encode(), "text/csv")}).raise_for_status()
            client.post(f"/api/projects/{pid}/runs", json={"command_id": "bench", "plan_version": 1, "max_steps": 7}).raise_for_status()
            final = None
            while time.monotonic() - started < timeout:
                snap = wait(client, pid, lambda s: s["runs"][0]["status"] in {"waiting_user", "completed", "failed", "paused", "reconciliation", "waiting_resource", "cancelled"}, timeout - (time.monotonic() - started))
                run = snap["runs"][0]
                open_items = [i for i in snap["inbox"] if i["status"] == "open"]
                if run["status"] == "waiting_user" and open_items:
                    item = open_items[0]
                    value = "confirm" if item["kind"] == "method_confirmation" else "approve" if item["kind"] == "code_approval" else item["options"][0]["value"]
                    auto_approvals.append({"kind": item["kind"], "value": value})
                    client.post(f"/api/inbox/{item['id']}/answer", json={"value": value, "plan_version": snap["project"]["plan_version"], "command_id": f"auto-{len(auto_approvals)}"}).raise_for_status()
                    continue
                final = snap
                break
            final = final or client.get(f"/api/projects/{pid}").json()
            evaluation = client.get(f"/api/projects/{pid}/evaluation").json()
            result = {"task": task_id, "status": final["runs"][0]["status"], "error": final["runs"][0].get("error"), "seconds": round(time.monotonic() - started, 1), "auto_approvals": auto_approvals, **score(task, final, evaluation)}
    finally:
        llm.responses_request, literature.search_literature = original_model, original_search
        sandbox.capability, sandbox.run_script = original_capability, original_run
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--mock", action="store_true")
    parser.add_argument("--tasks", default="")
    parser.add_argument("--timeout", type=float, default=900)
    args = parser.parse_args()
    if args.live and not (os.environ.get("RESEARCH_AGENT_BENCH_API_KEY") and os.environ.get("RESEARCH_AGENT_BENCH_MODEL")):
        print("--live 需要 RESEARCH_AGENT_BENCH_API_KEY 与 RESEARCH_AGENT_BENCH_MODEL 环境变量", file=sys.stderr)
        return 2
    tasks = make_tasks()
    selected = [t for t in args.tasks.split(",") if t] or [key for key, value in tasks.items() if not (args.live and value["truth"].get("mock_only"))]
    results = [run_task(task_id, tasks[task_id], live=args.live, timeout=args.timeout) for task_id in selected]
    scored = [r for r in results if "score" in r]
    report = {"mode": "live" if args.live else "mock", "model": os.environ.get("RESEARCH_AGENT_BENCH_MODEL") if args.live else "scripted-mock",
              "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "mean_score": round(sum(r["score"] for r in scored) / len(scored), 3) if scored else None,
              "boundary": "合成任务只检验流程能否得到已知答案、数值是否自洽和措辞是否越界；不代表真实研究质量。mock 模式的模型是脚本，只验证基准与流水线本身。",
              "results": results}
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    path = REPORT_DIR / f"benchmark-{report['mode']}.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for r in results:
        print(f"{r['task']:<24} {r.get('status', 'skipped'):<10} score={r.get('score')}  {r.get('skipped', '')}")
        for name, ok in (r.get("checks") or {}).items():
            print(f"    {'✓' if ok else '✗'} {name}")
    print(f"mean_score={report['mean_score']}  report={path.relative_to(ROOT)}")
    return 0 if scored and all(r["status"] == "completed" for r in scored) else 1


if __name__ == "__main__":
    raise SystemExit(main())
