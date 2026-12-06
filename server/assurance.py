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


# ----- ARIS P2/P3: novelty check, zero-context manuscript audit, kill-argument, revision gate ------
NOVELTY_STATUSES = ("novel_angle", "incremental", "overlapping", "insufficient_literature")
NOVELTY_RELATIONS = {"direct_overlap", "same_question_different_setting", "related_method", "background"}
MANUSCRIPT_AUDIT_DIMENSIONS = {
    "placeholder_hygiene": "无未完成占位符、未解析引用或结构化代码块泄露",
    "internal_consistency": "文内数字、引用与假设结论彼此一致且未超出判定",
    "self_contained_method": "仅凭稿件即可读懂数据样本、分析方法与检验口径",
    "limitations_disclosure": "诚实披露设计边界、仅摘要依据与实验审计问题",
    "overclaim_control": "因果、显著性与新颖性表述均在设计与证据允许范围内",
    "structure_completeness": "具备研究问题、方法、结果与局限的完整学术结构",
}
KILL_SEVERITIES = ("fatal_unresolvable_without_new_data", "major_resolvable_by_revision", "minor_or_none")
KILL_REMEDIES = {"reframe_and_downgrade_claim", "rewrite_and_clarify", "new_experiment_required"}
_PLACEHOLDER_RE = re.compile(
    r"(\b(?:TODO|TBD|FIXME|XXX)\b|\[citation needed\]|待补充|此处略|占位符|```json\s+(?:state_update|analysis_contract|claim_verdicts|experiment_audit|novelty_check|manuscript_audit|kill_argument))",
    re.I,
)
_METHOD_CUE_RE = re.compile(r"(样本|\bn\s*=|数据|方法|检验|回归|相关|比较|sample|dataset|method|regression|correlation|t-test|anova|cohort)", re.I)
_LIMITATION_CUE_RE = re.compile(r"(局限|限制|边界|仅基于摘要|仅摘要|观察性|相关关系|非因果|尚需|待验证|limitation|caveat|boundary|observational|non-causal|abstract[- ]only|future work)", re.I)


def deterministic_novelty_check(question: str, hypotheses: list[Any], sources: list[dict[str, Any]], evidence: list[dict[str, Any]]) -> dict[str, Any]:
    from .integrations.retrieval import lexical_support

    statements = [str(h.get("statement") or "") for h in (hypotheses or []) if isinstance(h, dict)]
    query_text = " ".join(part for part in [question or "", *statements] if part.strip()).strip()
    readable = 0
    full_text = 0
    overlaps = []
    for source in sources or []:
        content = str(source.get("content") or "").strip()
        scope = str(source.get("read_scope") or "metadata")
        if scope in {"full", "abstract", "excerpt"} and len(content) >= 40:
            readable += 1
        if scope == "full":
            full_text += 1
        score = lexical_support(query_text, f"{source.get('title') or ''} {content}") if query_text and content else 0.0
        if score >= 0.2:
            overlaps.append({"source_id": source.get("id"), "title": source.get("title"), "read_scope": scope, "lexical_overlap": score})
    overlaps.sort(key=lambda item: item["lexical_overlap"], reverse=True)
    stances: dict[str, int] = {}
    for row in evidence or []:
        stance = str(row.get("stance") or "supports")
        stances[stance] = stances.get(stance, 0) + 1
    return {
        "literature_count": len(sources or []),
        "readable_sources": readable,
        "full_text_sources": full_text,
        "max_lexical_overlap": overlaps[0]["lexical_overlap"] if overlaps else 0.0,
        "top_overlapping": overlaps[:6],
        "stance_counts": stances,
    }


def normalize_novelty_check(block: Any, precheck: dict[str, Any], valid_source_ids: set[str]) -> dict[str, Any]:
    raw_status = str((block or {}).get("status") or "").strip().lower() if isinstance(block, dict) else ""
    reviewer_status = raw_status if raw_status in NOVELTY_STATUSES else None
    status = reviewer_status or "unreviewed"
    enforcement: list[str] = []
    if reviewer_status is None:
        enforcement.append("审查者未给出有效查新状态，记为 unreviewed，不得宣称首创性")
    raw_works = (block or {}).get("closest_works") if isinstance(block, dict) else None
    closest_works, discarded = [], []
    for item in (raw_works if isinstance(raw_works, list) else [])[:12]:
        if not isinstance(item, dict):
            continue
        sid = str(item.get("source_id") or "").strip()
        if sid not in valid_source_ids:
            if sid:
                discarded.append(sid)
            continue
        relation = str(item.get("relation") or "background").strip().lower()
        if relation not in NOVELTY_RELATIONS:
            relation = "background"
        closest_works.append({"source_id": sid, "relation": relation, "summary": str(item.get("summary") or item.get("overlap") or "").strip()[:500]})
    if discarded:
        enforcement.append(f"丢弃了 {len(discarded)} 个不在项目来源中的虚构或越界引用 ID")
    if any(w["relation"] == "direct_overlap" for w in closest_works) and status in {"novel_angle", "incremental"}:
        status = "overlapping"
        enforcement.append("存在直接重合的已有文献（direct_overlap），查新状态强制下调为 overlapping")
    if precheck.get("readable_sources", 0) < 2 and status == "novel_angle":
        status = "insufficient_literature"
        enforcement.append("可读文献少于 2 篇，不足以支撑 novel_angle，强制下调为 insufficient_literature")
    elif precheck.get("max_lexical_overlap", 0.0) >= 0.7 and status == "novel_angle":
        status = "incremental"
        enforcement.append("研究问题与已入库文献词汇高度重合（≥0.70），novel_angle 下调为 incremental")
    if precheck.get("full_text_sources", 0) == 0 and status in {"novel_angle", "incremental"}:
        enforcement.append("当前文献均非全文（仅摘要或元数据），查新结论受限于阅读范围")
    risks = [str(x).strip() for x in ((block or {}).get("overclaim_risks") or []) if str(x).strip()][:10] if isinstance(block, dict) else []
    recs = [str(x).strip() for x in ((block or {}).get("design_recommendations") or []) if str(x).strip()][:10] if isinstance(block, dict) else []
    marginal = str((block or {}).get("marginal_contribution") or "").strip()[:1000] if isinstance(block, dict) else ""
    return {
        "status": status,
        "reviewer_status": reviewer_status,
        "closest_works": closest_works,
        "discarded_references": discarded,
        "marginal_contribution": marginal or None,
        "overclaim_risks": risks,
        "design_recommendations": recs,
        "precheck": precheck,
        "enforcement": enforcement,
        "boundary": "查新仅基于本项目已入库文献，未命中不代表全球首创。",
    }


def deterministic_manuscript_audit(manuscript_text: str, eval_report: dict[str, Any], *, causal_allowed: bool = False) -> dict[str, Any]:
    text = manuscript_text or ""
    metrics = eval_report.get("metrics") or {}
    has_execution = bool(eval_report.get("execution_record_id"))
    placeholders = [m.group(0) for m in _PLACEHOLDER_RE.finditer(text)]
    unresolved = list(metrics.get("unresolved_citations") or [])
    num_rate = metrics.get("numeric_consistency_rate")
    exceed = int(metrics.get("claims_exceeding_verdict") or 0)
    causal_flags = int(metrics.get("causal_language_flags") or 0)
    sig_flags = int(metrics.get("significance_flags") or 0)
    novelty_flags = int(metrics.get("novelty_overclaim_flags") or 0)
    limited = list(metrics.get("limited_scope_citations") or [])
    audit_overall = metrics.get("experiment_audit_overall")
    mem_deg = (eval_report.get("failure_mode_signals") or {}).get("memory_degradation", {}).get("items") or []

    consistency_findings = []
    if unresolved:
        consistency_findings.append("存在不可解析引用：" + "、".join(unresolved[:8]))
    if num_rate is not None and num_rate < 1.0:
        consistency_findings.append(f"文内数字与执行结果不完全一致（一致率 {num_rate}）")
    if exceed > 0:
        consistency_findings.append(f"{exceed} 处假设表述强于结果-主张判定")
    if mem_deg:
        consistency_findings.append("出现了契约与研究记忆之外的未知假设编号：" + "、".join(map(str, mem_deg[:6])))
    consistency_status = "FAIL" if (unresolved or (num_rate is not None and num_rate < 1.0) or exceed > 0) else "WARN" if mem_deg else "PASS"

    method_missing = has_execution and not _METHOD_CUE_RE.search(text)
    needs_limitation = bool(limited or not causal_allowed or audit_overall in {"WARN", "FAIL", "BLOCKED"})
    has_limitation = bool(_LIMITATION_CUE_RE.search(text))
    lim_findings = []
    if needs_limitation and not has_limitation:
        lim_findings.append("存在观察性设计、仅摘要引用或审计风险，但稿件冷读未见明确的局限性/边界说明")
    lim_status = ("FAIL" if audit_overall == "FAIL" else "WARN") if lim_findings else "PASS"

    overclaim_findings = []
    if causal_flags > 0:
        overclaim_findings.append(f"{causal_flags} 处句子在缺少实验设计支持时使用了因果措辞")
    if exceed > 0:
        overclaim_findings.append(f"{exceed} 处句子结论强于主张判定")
    if sig_flags > 0:
        overclaim_findings.append(f"{sig_flags} 处“显著”表述缺少对应检验支持")
    if novelty_flags > 0:
        overclaim_findings.append(f"{novelty_flags} 处首创/新颖性宣称超出查新结论")
    overclaim_status = "FAIL" if (causal_flags > 0 or exceed > 0) else "WARN" if (sig_flags > 0 or novelty_flags > 0) else "PASS"

    short_stub = len(text.strip()) < 120 or int(metrics.get("claim_count") or 0) == 0
    return {
        "placeholder_hygiene": {
            "status": "FAIL" if placeholders else "PASS",
            "findings": [f"发现未清理占位或代码块残留：{item}" for item in placeholders[:10]],
        },
        "internal_consistency": {"status": consistency_status, "findings": consistency_findings},
        "self_contained_method": {
            "status": "WARN" if method_missing else "PASS",
            "findings": ["稿件引用了执行结果，但冷读未见数据样本或统计检验方法说明"] if method_missing else [],
        },
        "limitations_disclosure": {"status": lim_status, "findings": lim_findings},
        "overclaim_control": {"status": overclaim_status, "findings": overclaim_findings},
        "structure_completeness": {
            "status": "WARN" if short_stub else "PASS",
            "findings": ["稿件正文过短或缺少可评估的学术陈述段落"] if short_stub else [],
        },
    }


def normalize_manuscript_audit(block: Any, deterministic: dict[str, Any]) -> dict[str, Any]:
    rank = {"PASS": 0, "NOT_APPLICABLE": 0, "WARN": 1, "BLOCKED": 2, "FAIL": 3}
    reviewer_dims = (block or {}).get("dimensions") if isinstance(block, dict) else None
    reviewer_dims = reviewer_dims if isinstance(reviewer_dims, dict) else {}
    dimensions = {}
    for key, description in MANUSCRIPT_AUDIT_DIMENSIONS.items():
        reviewed = reviewer_dims.get(key) if isinstance(reviewer_dims.get(key), dict) else None
        status = str(reviewed.get("status", "")).upper() if reviewed else "BLOCKED"
        status = status if status in AUDIT_VERDICTS else "BLOCKED"
        findings = [str(item) for item in (reviewed.get("findings") or reviewed.get("evidence") or []) if str(item).strip()] if reviewed else ["冷读审查者未给出该维度结论"]
        if key in deterministic:
            auto = deterministic[key]
            if rank[auto["status"]] > rank[status] or status == "BLOCKED":
                status = auto["status"] if rank[auto["status"]] >= rank[status] or status == "BLOCKED" else status
                if not reviewed and auto["status"] in {"PASS", "WARN"}:
                    status = "BLOCKED"
            findings = auto["findings"] + findings
        dimensions[key] = {"description": description, "status": status, "findings": findings[:20]}
    overall = max((d["status"] for d in dimensions.values()), key=lambda s: rank[s])
    if not isinstance(block, dict) and overall != "FAIL":
        overall = "BLOCKED"
    raw_blocking = (block or {}).get("blocking_issues") if isinstance(block, dict) else None
    blocking = [str(x).strip() for x in (raw_blocking if isinstance(raw_blocking, list) else []) if str(x).strip()]
    for dim in dimensions.values():
        if dim["status"] in {"FAIL", "BLOCKED"}:
            for item in dim["findings"]:
                if item not in blocking:
                    blocking.append(item)
    return {"overall": overall, "dimensions": dimensions, "blocking_issues": blocking[:20]}


def deterministic_kill_triggers(audit: dict[str, Any] | None, verdicts: dict[str, Any], metrics: dict[str, Any], novelty: dict[str, Any] | None = None) -> dict[str, list[str]]:
    fatal, major = [], []
    if audit and audit.get("overall") == "FAIL":
        fatal.append("实验完整性审计为 FAIL（代码结果真实性或契约覆盖存在硬伤，仅靠文字润色无法修复）")
    if verdicts and all(v.get("final") in {"no", "unreviewed"} for v in verdicts.values()) and int(metrics.get("claims_exceeding_verdict") or 0) > 0:
        fatal.append("所有预设假设均未获实验支持，但稿件仍作支持性核心宣称")
    if metrics.get("unresolved_citations"):
        major.append("稿件含不可解析的虚构或缺失引用")
    if metrics.get("numeric_consistency_rate") is not None and metrics["numeric_consistency_rate"] < 1.0:
        major.append("稿件报告的数值与执行记录不一致")
    if int(metrics.get("causal_language_flags") or 0) > 0:
        major.append("缺少实验设计支撑却使用了因果断言")
    if int(metrics.get("claims_exceeding_verdict") or 0) > 0:
        major.append("稿件对假设的表述强度超过结果-主张判定上限")
    if int(metrics.get("novelty_overclaim_flags") or 0) > 0 or (novelty and novelty.get("status") == "overlapping" and int(metrics.get("novelty_overclaim_flags") or 0) > 0):
        major.append("查新显示存在重合或文献不足，但稿件仍作首创性宣称")
    return {"fatal": fatal, "major": major}


def normalize_kill_argument(block: Any, triggers: dict[str, list[str]]) -> dict[str, Any]:
    raw_sev = str((block or {}).get("severity") or "").strip().lower() if isinstance(block, dict) else ""
    reviewer_sev = raw_sev if raw_sev in KILL_SEVERITIES else None
    severity = reviewer_sev or "blocked"
    enforcement: list[str] = []
    if reviewer_sev is None:
        enforcement.append("审查者未给出有效致命反驳等级，记为 blocked")
    raw_args = (block or {}).get("kill_arguments") if isinstance(block, dict) else None
    args = []
    for item in (raw_args if isinstance(raw_args, list) else [])[:8]:
        if not isinstance(item, dict) or not str(item.get("attack") or item.get("title") or "").strip():
            continue
        remedy = str(item.get("remedy") or "rewrite_and_clarify").strip().lower()
        if remedy not in KILL_REMEDIES:
            remedy = "rewrite_and_clarify"
        args.append({
            "title": str(item.get("title") or "潜在拒稿反驳").strip()[:200],
            "attack": str(item.get("attack") or "").strip()[:1000],
            "existing_defense": (str(item["existing_defense"]).strip()[:600] if item.get("existing_defense") else None),
            "survives_defense": bool(item.get("survives_defense", True)),
            "remedy": remedy,
        })
    downgrade = bool((block or {}).get("claim_downgrade_required")) if isinstance(block, dict) else False
    revisions = [str(x).strip() for x in ((block or {}).get("required_revisions") or []) if str(x).strip()][:15] if isinstance(block, dict) else []
    if triggers.get("fatal"):
        if severity != "fatal_unresolvable_without_new_data":
            enforcement.append("存在程序核实的致命触发项，严重程度强制设为 fatal_unresolvable_without_new_data")
        severity = "fatal_unresolvable_without_new_data"
        downgrade = True
    elif triggers.get("major") and severity == "minor_or_none":
        severity = "major_resolvable_by_revision"
        enforcement.append("存在程序核实的严重一致性问题，minor_or_none 上调为 major_resolvable_by_revision")
    for item in args:
        if item["survives_defense"] and item["remedy"] == "new_experiment_required" and severity in {"minor_or_none", "major_resolvable_by_revision"}:
            severity = "fatal_unresolvable_without_new_data"
            downgrade = True
            enforcement.append(f"反驳“{item['title']}”需补新实验且现有证据无法防御，升级为 fatal_unresolvable_without_new_data")
        elif item["survives_defense"] and severity == "minor_or_none":
            severity = "major_resolvable_by_revision"
            enforcement.append(f"反驳“{item['title']}”未被现有证据化解，升级为 major_resolvable_by_revision")
    for trigger in triggers.get("fatal", []) + triggers.get("major", []):
        if trigger not in revisions:
            revisions.insert(0, trigger)
    return {
        "severity": severity,
        "reviewer_severity": reviewer_sev,
        "kill_arguments": args,
        "claim_downgrade_required": downgrade,
        "required_revisions": revisions[:20],
        "deterministic_triggers": triggers,
        "enforcement": enforcement,
    }


def needs_manuscript_revision(manuscript_audit: dict[str, Any] | None, kill_arg: dict[str, Any] | None, rubric: list[dict[str, Any]], metrics: dict[str, Any]) -> dict[str, Any]:
    reasons: list[str] = []
    if manuscript_audit and manuscript_audit.get("overall") in {"FAIL", "BLOCKED"}:
        reasons.append(f"零上下文稿件审计未通过（{manuscript_audit['overall']}）")
    if kill_arg and (kill_arg.get("severity") in {"fatal_unresolvable_without_new_data", "major_resolvable_by_revision", "blocked"} or kill_arg.get("claim_downgrade_required")):
        reasons.append(f"致命反驳检查要求降级结论或返修（{kill_arg.get('severity')}）")
    if any(r.get("decision") in {"major_revision", "reject"} for r in (rubric or [])):
        reasons.append("隔离审查结论为大修或拒稿")
    if metrics.get("unresolved_citations"):
        reasons.append("稿件存在不可解析引用")
    if int(metrics.get("claims_exceeding_verdict") or 0) > 0:
        reasons.append("稿件存在强于主张判定的结论表述")
    if int(metrics.get("causal_language_flags") or 0) > 0:
        reasons.append("稿件存在缺少实验设计支持的因果表述")
    if int(metrics.get("novelty_overclaim_flags") or 0) > 0:
        reasons.append("稿件存在超出查新边界的首创性表述")
    if metrics.get("numeric_consistency_rate") is not None and metrics["numeric_consistency_rate"] < 1.0:
        reasons.append("稿件数值与执行记录不一致")
    return {"needed": bool(reasons), "reasons": reasons}
