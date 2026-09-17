"""Cross-model assurance adapted from ARIS (Auto-Research-In-Sleep, MIT).

ARIS (arXiv:2605.03042, github.com/wanshuiyin/Auto-claude-code-research-in-sleep)
pairs an executor with a reviewer from a different model family, audits
experiment integrity, and gates claims on results.  This module reimplements
those ideas for this platform's scheduler; no ARIS files are copied.

Everything here is either deterministic application code or a normalizer that
enforces fail-closed rules on a reviewer's structured verdict.  Verdicts are
advisory research signals: they never satisfy the human-attested export gate.
"""

from __future__ import annotations

import ast
import math
import re
from typing import Any

REVIEWER_FIELDS = ("provider_id", "api_base", "api_protocol", "model", "reasoning_effort", "input_price_per_million", "output_price_per_million")
AUDIT_DIMENSIONS = {
    "ground_truth_provenance": "真值或参照数据来自数据集，而非由模型输出派生",
    "score_normalization": "指标没有用模型自身统计量归一化",
    "result_existence": "结果中的数值由代码实际计算产生，而非硬编码或凭空写入",
    "dead_code": "定义的指标或检验函数确实被调用并反映在输出中",
    "scope_assessment": "结论范围与实际样本量、数据集数量、检验数量一致",
    "evaluation_type": "评估类型明确（真实数据 / 合成代理 / 描述性）",
    "assumption_ledger": "数据处理选择（缺失、异常值、筛选、编码、变换）已声明且与契约一致",
}
AUDIT_VERDICTS = ("PASS", "WARN", "FAIL", "NOT_APPLICABLE", "BLOCKED")
CLAIM_VERDICTS = ("yes", "partial", "no")
ASSUMPTION_TOPICS = {"missing_data", "outliers", "filtering", "encoding", "transformation", "weighting", "other"}
# Constants that routinely appear in analysis code and are not results.
BENIGN_LITERALS = {0.0, 1.0, -1.0, 0.5, 0.05, 0.01, 0.001, 0.1, 0.9, 0.95, 0.975, 0.99, 2.0, 3.0, 100.0, 1.96}

_FAMILY_PATTERNS = [
    ("anthropic", r"claude|anthropic"), ("openai", r"\bgpt|chatgpt|\bo[1-9]\b|\bo[1-9]-|openai"), ("google", r"gemini|gemma|google"),
    ("deepseek", r"deepseek"), ("alibaba", r"qwen|qwq|dashscope|tongyi|bailian"), ("moonshot", r"kimi|moonshot"),
    ("zhipu", r"glm|zhipu|bigmodel"), ("minimax", r"minimax|abab"), ("bytedance", r"doubao|seed|volc|ark\."),
    ("baidu", r"ernie|wenxin|qianfan|baidu"), ("mistral", r"mistral|mixtral|codestral"), ("meta", r"llama"), ("xai", r"grok|x\.ai"),
]


def model_family(settings: dict[str, Any] | None) -> str:
    if not settings:
        return "unknown"
    for field in ("model", "provider_id", "api_base"):
        value = str(settings.get(field) or "").lower()
        for family, pattern in _FAMILY_PATTERNS:
            if value and re.search(pattern, value):
                return family
    protocol = str(settings.get("api_protocol") or "")
    return {"anthropic": "anthropic", "gemini": "google"}.get(protocol, "unknown")


def reviewer_settings(settings: dict[str, Any]) -> dict[str, Any] | None:
    """Return a complete settings dict for the configured reviewer, or None if not usable."""
    if not settings.get("reviewer_enabled") or not settings.get("reviewer_model") or not settings.get("reviewer_api_key"):
        return None
    merged = dict(settings)
    for field in REVIEWER_FIELDS:
        value = settings.get(f"reviewer_{field}")
        if value not in (None, ""):
            merged[field] = value
        elif field in {"input_price_per_million", "output_price_per_million"}:
            merged[field] = 0
    merged["api_key"] = settings["reviewer_api_key"]
    merged["cached_input_price_per_million"] = None
    merged["cache_creation_price_per_million"] = None
    if not settings.get("reviewer_api_protocol"):
        merged["api_protocol"] = "auto"
    return merged


def independence(executor: dict[str, Any], reviewer: dict[str, Any] | None) -> dict[str, Any]:
    executor_family = model_family(executor)
    if reviewer is None:
        return {"mode": "same_model_fallback", "executor_model": executor.get("model"), "reviewer_model": executor.get("model"),
                "executor_family": executor_family, "reviewer_family": executor_family, "cross_family": False,
                "note": "未配置独立审查模型，审查由执行模型完成，可能共享盲点。"}
    reviewer_family = model_family(reviewer)
    cross = executor_family != "unknown" and reviewer_family != "unknown" and executor_family != reviewer_family
    mode = "cross_family" if cross else "same_family" if executor_family == reviewer_family and executor_family != "unknown" else "unverified_family"
    notes = {"cross_family": "执行与审查来自不同模型家族。", "same_family": "审查模型与执行模型属于同一家族，独立性有限。",
             "unverified_family": "无法从模型 ID 判断家族，独立性未核实。"}
    return {"mode": mode, "executor_model": executor.get("model"), "reviewer_model": reviewer.get("model"), "reviewer_provider": reviewer.get("provider_id"),
            "executor_family": executor_family, "reviewer_family": reviewer_family, "cross_family": cross, "note": notes[mode]}


# ----- experiment audit: deterministic part -------------------------------------------------------
def _numbers(value: Any, out: list[float]) -> list[float]:
    if isinstance(value, bool):
        return out
    if isinstance(value, (int, float)) and math.isfinite(value):
        out.append(float(value))
    elif isinstance(value, dict):
        for item in value.values():
            _numbers(item, out)
    elif isinstance(value, list):
        for item in value[:5000]:
            _numbers(item, out)
    return out


def hardcoded_result_literals(code: str, results: Any) -> list[dict[str, Any]]:
    """Numeric literals in the code whose value reappears in results (possible fabricated results)."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return []
    produced = [n for n in _numbers(results, []) if not float(n).is_integer()]
    hits = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, float) and not isinstance(node.value, bool):
            value = float(node.value)
            if value in BENIGN_LITERALS or abs(value) < 1e-9:
                continue
            if any(abs(value - p) <= max(1e-9, abs(p) * 1e-6) for p in produced):
                hits.append({"line": node.lineno, "value": value})
    return hits


def uncalled_functions(code: str) -> list[dict[str, Any]]:
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return []
    defined = {node.name: node.lineno for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
    referenced = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)} | {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    return [{"name": name, "line": line} for name, line in sorted(defined.items(), key=lambda item: item[1]) if name not in referenced and not name.startswith("_") and name != "main"]


def assumption_check(results: Any, contract: dict[str, Any]) -> dict[str, Any]:
    ledger = results.get("assumptions") if isinstance(results, dict) else None
    if not isinstance(ledger, list):
        return {"status": "WARN", "findings": ["results.json 没有 assumptions 台账，数据处理选择无法核对"], "assumptions": []}
    findings = []
    topics = {str(item.get("topic")) for item in ledger if isinstance(item, dict)}
    declared_rules = " ".join(str(d.get("missing_data_rule") or "") + " " + str(d.get("split_rule") or "") for d in contract.get("datasets", []) if isinstance(d, dict))
    for dataset in contract.get("datasets", []):
        if isinstance(dataset, dict) and dataset.get("missing_data_rule") and "missing_data" not in topics:
            findings.append(f"契约规定了缺失处理（{dataset['missing_data_rule']}），代码台账未记录实际做法")
    for item in ledger:
        if not isinstance(item, dict):
            findings.append("assumptions 条目不是对象")
            continue
        topic = str(item.get("topic"))
        if topic not in ASSUMPTION_TOPICS:
            findings.append(f"未知的处理类别 {topic}")
        elif topic in {"outliers", "filtering", "weighting", "transformation"} and topic not in declared_rules and not any(word in declared_rules for word in ("异常", "剔除", "筛选", "变换", "加权", "outlier", "exclude", "filter", "transform", "weight")):
            findings.append(f"代码做了契约未声明的处理：{topic} — {item.get('decision')}")
    return {"status": "WARN" if findings else "PASS", "findings": findings, "assumptions": ledger}


def deterministic_audit(code: str, results: Any, contract: dict[str, Any]) -> dict[str, Any]:
    hypotheses = [h.get("id") for h in contract.get("hypotheses", []) if isinstance(h, dict)]
    entries = results.get("hypotheses") if isinstance(results, dict) and isinstance(results.get("hypotheses"), dict) else {}
    missing = [h for h in hypotheses if h not in entries]
    empty = [h for h, value in entries.items() if isinstance(value, dict) and not _numbers(value, []) and value.get("criterion_met") is not None]
    literals = hardcoded_result_literals(code, results)
    dead = uncalled_functions(code)
    assumptions = assumption_check(results, contract)
    return {
        "result_existence": {"status": "FAIL" if literals or empty else "WARN" if missing else "PASS",
                             "findings": [f"第 {hit['line']} 行常量 {hit['value']} 与结果中的数值相同，可能是硬编码结果" for hit in literals]
                             + [f"假设 {h} 给出了判定却没有任何数值依据" for h in empty] + [f"契约假设 {h} 在结果中缺失" for h in missing]},
        "dead_code": {"status": "WARN" if dead else "PASS", "findings": [f"函数 {item['name']}（第 {item['line']} 行）已定义但未被调用" for item in dead]},
        "assumption_ledger": assumptions,
    }


def normalize_audit(block: Any, deterministic: dict[str, Any]) -> dict[str, Any]:
    """Merge reviewer dimensions with deterministic ones; the worse status wins, missing dimensions are BLOCKED."""
    rank = {"PASS": 0, "NOT_APPLICABLE": 0, "WARN": 1, "BLOCKED": 2, "FAIL": 3}
    reviewer_dims = (block or {}).get("dimensions") if isinstance(block, dict) else None
    reviewer_dims = reviewer_dims if isinstance(reviewer_dims, dict) else {}
    dimensions = {}
    for key, description in AUDIT_DIMENSIONS.items():
        reviewed = reviewer_dims.get(key) if isinstance(reviewer_dims.get(key), dict) else None
        status = str(reviewed.get("status", "")).upper() if reviewed else "BLOCKED"
        status = status if status in AUDIT_VERDICTS else "BLOCKED"
        findings = [str(item) for item in (reviewed.get("evidence") or reviewed.get("findings") or [])] if reviewed else ["审查者没有给出该维度结论"]
        if key in deterministic:
            auto = deterministic[key]
            if rank[auto["status"]] > rank[status] or status == "BLOCKED":
                status = auto["status"]
            findings = auto["findings"] + findings
        dimensions[key] = {"description": description, "status": status, "findings": findings[:20]}
    overall = max((d["status"] for d in dimensions.values()), key=lambda s: rank[s])
    if not isinstance(block, dict):
        overall = "BLOCKED" if overall != "FAIL" else "FAIL"
    evaluation_type = (block or {}).get("evaluation_type") if isinstance(block, dict) else None
    return {"overall": overall, "dimensions": dimensions, "evaluation_type": evaluation_type, "claim_impact": (block or {}).get("claim_impact") if isinstance(block, dict) else None}


# ----- result-to-claim gate -------------------------------------------------------------------------
def claim_prechecks(results: Any, contract: dict[str, Any]) -> dict[str, dict[str, Any]]:
    entries = results.get("hypotheses") if isinstance(results, dict) and isinstance(results.get("hypotheses"), dict) else {}
    checks = {}
    for hypothesis in contract.get("hypotheses", []):
        if not isinstance(hypothesis, dict) or not hypothesis.get("id"):
            continue
        entry = entries.get(hypothesis["id"])
        if not isinstance(entry, dict):
            checks[hypothesis["id"]] = {"status": "missing", "detail": "执行结果中没有该假设的记录"}
        elif not _numbers({k: v for k, v in entry.items() if k != "criterion_met"}, []):
            checks[hypothesis["id"]] = {"status": "no_numeric_evidence", "detail": "记录中没有任何数值结果"}
        else:
            checks[hypothesis["id"]] = {"status": "verified", "detail": "结果文件中存在数值记录", "criterion_met": entry.get("criterion_met")}
    return checks


def normalize_claim_verdicts(block: Any, prechecks: dict[str, dict[str, Any]], audit_overall: str | None) -> dict[str, Any]:
    """Enforce ARIS fail-closed rules: missing evidence forces 'no', audit failure lowers confidence, nothing is upgraded."""
    raw = block.get("claims") if isinstance(block, dict) else None
    by_id = {str(item.get("id")): item for item in raw if isinstance(item, dict)} if isinstance(raw, list) else {}
    verdicts = {}
    for hid, check in prechecks.items():
        item = by_id.get(hid)
        verdict = str(item.get("claim_supported", "")).lower() if item else ""
        confidence = str(item.get("confidence", "low")).lower() if item else "low"
        record = {"precheck": check["status"], "reviewer_verdict": verdict or None,
                  "what_results_support": (item or {}).get("what_results_support"), "missing_evidence": (item or {}).get("missing_evidence"),
                  "next_experiments": (item or {}).get("next_experiments", []), "enforcement": []}
        if check["status"] != "verified":
            final = "no"
            record["enforcement"].append("结果文件缺少可核对的数值，强制判定为 no")
        elif verdict not in CLAIM_VERDICTS:
            final = "unreviewed"
            record["enforcement"].append("审查者没有给出有效判定，不能按支持处理")
        else:
            final = verdict
            if check.get("criterion_met") is False and verdict == "yes":
                final = "partial"
                record["enforcement"].append("预设判定标准未满足，审查者的 yes 下调为 partial")
        if audit_overall == "FAIL" and final == "yes":
            final = "partial"
            record["enforcement"].append("实验审计未通过，结果可信度不足，yes 下调为 partial")
        if confidence not in {"high", "medium", "low"}:
            confidence = "low"
        if audit_overall in {"FAIL", "BLOCKED"} and confidence != "low":
            confidence = "low"
            record["enforcement"].append(f"实验审计为 {audit_overall}，置信度下调为 low")
        record.update(final=final, confidence=confidence)
        verdicts[hid] = record
    return verdicts


def memory_status(final: str) -> str:
    return {"yes": "supported", "partial": "partially_supported", "no": "not_supported"}.get(final, "tested")
