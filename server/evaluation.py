"""Automatic, auditable evaluation of AI-generated research outputs.

Inspired by FAROS ReviewX (claim–evidence–measurement consistency instead of a
single score), the AI-Scientist automated reviewer rubric, and the failure
modes in "Why LLMs Aren't Scientists Yet" (arXiv:2601.03315).  Every check here
is deterministic application code whose inputs are recorded; results are
*signals for the researcher*, never a certificate of scientific validity, and
they never satisfy the human-attested export gate in ``review.py``.
"""

from __future__ import annotations

import math
import re
from statistics import mean
from typing import Any

from .contracts import current_memory, extract_blocks
from .db import dumps, loads, utcnow
from .integrations.retrieval import lexical_support

CITATION = re.compile(r"\b((?:src|art)_[0-9a-f]{4,40})\b")
NUMBER = re.compile(r"(?<![\w.])[-−]?\d+(?:[.,]\d+)?(?:e[-+]?\d+)?\s*%?", re.I)
P_VALUE = re.compile(r"\bp\s*[<=>≤≥]\s*0?\.\d+", re.I)
CLAIM_CUES = re.compile(r"(表明|显示|发现|证明|证实|说明了|导致|提高|降低|显著|优于|支持|suggest|show|demonstrat|indicat|find|found|reveal|prove|caus|improv|outperform|significant|increase|decrease|reduce)", re.I)
CAUSAL = re.compile(r"(导致|引起|造成|因果|证明|证实|决定了|\bcaus(?:e|es|ed|al)\b|\bprove[sd]?\b|\bleads? to\b|\bresults? in\b|\bdetermin(?:e|es|ed)\b)", re.I)
CAUSAL_NEGATION = re.compile(r"(非因果|并非因果|不构成因果|不能.{0,6}因果|无法.{0,6}因果|不作因果|不支持因果|不证明|不能证明|无法证明|\bno causal\b|\bnot causal\b|\bnon-causal\b|\bcannot (?:establish|infer|prove) causal|\bdoes not (?:prove|establish))", re.I)
SIGNIFICANCE = re.compile(r"(显著|significant)", re.I)
SUPPORT_WORDS = re.compile(r"(支持|证实|成立|得到验证|supported|confirm|holds)", re.I)
HEDGE_WORDS = re.compile(r"(不支持|未支持|没有支持|未得到|不成立|部分|有限|未检验|并非首次|并非首创|not supported|unsupported|partial|limited|not tested|no support|fail|not the first|not novel)", re.I)
NOVELTY_CUES = re.compile(r"(首次|首创|填补了?空白|\bfirst to\b|\bnovel\b|\bunprecedented\b)", re.I)
LIMITED_SCOPES = {"abstract", "metadata", "metadata_only", "excerpt", "partial", "unreadable"}
RUBRIC_KEYS = ("soundness", "evidence", "novelty", "clarity", "reproducibility", "overall")
FAILURE_MODES = {
    "implementation_drift": "执行偏离设计（契约假设未被检验或结果键缺失）",
    "overexcitement": "过度宣称（因果/显著性措辞缺乏设计或检验支持，数字无法对应执行结果）",
    "memory_degradation": "长程记忆退化（稿件引入研究记忆与契约中不存在的假设或术语冲突）",
    "citation_fabrication": "引用不可解析或依据阅读范围受限",
    "weak_evidence": "主张与所引来源的词汇重合度低，缺少可定位引文",
    "training_data_bias": "未引用项目来源而给出文献性断言（可能来自模型记忆）",
}


def _script(text: str) -> str:
    letters = [ch for ch in text or "" if ch.isalpha()]
    if not letters:
        return "none"
    cjk = sum(1 for ch in letters if "\u4e00" <= ch <= "\u9fff")
    return "cjk" if cjk / len(letters) > 0.3 else "latin"


def split_sentences(text: str) -> list[dict[str, Any]]:
    sentences, offset, in_code = [], 0, False
    for line in (text or "").splitlines(keepends=True):
        stripped = line.strip()
        if stripped.startswith("```"):
            in_code = not in_code
        if in_code or stripped.startswith("#") or stripped.startswith("|") or not stripped:
            offset += len(line)
            continue
        for match in re.finditer(r"[^。！？!?]+?(?:[。！？!?]|\.(?=\s|$)|$)", line):
            sentence = match.group(0).strip(" -*\t\n")
            if len(sentence) >= 12:
                sentences.append({"text": sentence, "offset": offset + match.start()})
        offset += len(line)
    return sentences


def _numbers(text: str) -> list[float]:
    values = []
    for match in NUMBER.finditer(text or ""):
        raw = match.group(0).replace("−", "-").replace(",", ".").replace("%", "").strip()
        try:
            value = float(raw)
        except ValueError:
            continue
        if math.isfinite(value):
            values.append(value)
    return values


def _result_numbers(value: Any, out: list[float]) -> list[float]:
    if isinstance(value, bool):
        return out
    if isinstance(value, (int, float)) and math.isfinite(value):
        out.append(float(value))
    elif isinstance(value, dict):
        for item in value.values():
            _result_numbers(item, out)
    elif isinstance(value, list):
        for item in value[:5000]:
            _result_numbers(item, out)
    return out


def _is_reportable(value: float, text: str) -> bool:
    """Numbers worth matching: decimals, percentages, or p/stat values; skip years, IDs and small counts."""
    if 1900 <= value <= 2100 and float(value).is_integer():
        return False
    return not float(value).is_integer() or "%" in text


def _matches(value: float, pool: list[float]) -> bool:
    for candidate in pool:
        for scaled in (candidate, candidate * 100):
            if scaled == 0 and value == 0:
                return True
            if scaled == 0:
                continue
            decimals = len(str(value).split(".")[1]) if "." in str(value) else 0
            if abs(round(scaled, decimals) - value) <= 10 ** (-decimals) * 0.5 + 1e-12 or abs(scaled - value) / abs(scaled) <= 0.005:
                return True
    return False


def _latest(db, project_id: str, kind: str):
    return db.one("SELECT * FROM artifacts WHERE project_id=? AND kind=? AND stale=0 ORDER BY version DESC, rowid DESC LIMIT 1", (project_id, kind))


def evaluate_project(wf, project_id: str, manuscript_id: str | None = None) -> dict[str, Any]:
    db = wf.db
    project = wf.require_project(project_id)
    manuscript = db.one("SELECT * FROM artifacts WHERE project_id=? AND id=?", (project_id, manuscript_id)) if manuscript_id else _latest(db, project_id, "manuscript")
    if not manuscript:
        return {"status": "no_manuscript", "message": "尚无稿件，无法评估。", "project_id": project_id}
    text = manuscript["content"]
    sources = {row["id"]: dict(row) for row in db.all("SELECT id,title,content,read_scope,doi,kind FROM sources WHERE project_id=?", (project_id,))}
    artifacts = {row["id"]: dict(row) for row in db.all("SELECT id,kind,stale,content FROM artifacts WHERE project_id=?", (project_id,))}
    try:
        prov = wf.data_dir / "projects" / project_id / "restore-provenance.json"
        id_map = loads(prov.read_text(encoding="utf-8"), {}).get("id_map", {}) if prov.is_file() else {}
        for old_id, new_id in (id_map.items() if isinstance(id_map, dict) else ()):
            if new_id in sources and old_id not in sources:
                sources[old_id] = sources[new_id]
            elif new_id in artifacts and old_id not in artifacts:
                artifacts[old_id] = artifacts[new_id]
    except Exception:
        pass
    evidence = [dict(row) for row in db.all("SELECT * FROM evidence WHERE project_id=?", (project_id,))]
    execution = _latest(db, project_id, "execution_record")
    execution_results = loads(execution["content"], {}) if execution else {}
    result_pool = _result_numbers(execution_results, [])
    contract_row = _latest(db, project_id, "analysis_contract")
    contract = loads(contract_row["content"], {}) if contract_row else {}
    memory = current_memory(db, project_id)["data"]
    audit_row = _latest(db, project_id, "experiment_audit")
    audit = loads(audit_row["content"], {}) if audit_row else None
    verdict_row = _latest(db, project_id, "claim_verdicts")
    verdicts = loads(verdict_row["content"], {}).get("verdicts", {}) if verdict_row else {}
    novelty_row = _latest(db, project_id, "novelty_check")
    novelty = loads(novelty_row["content"], {}) if novelty_row else None
    manuscript_audit_row = _latest(db, project_id, "manuscript_audit")
    manuscript_audit = loads(manuscript_audit_row["content"], {}) if manuscript_audit_row else None
    kill_row = _latest(db, project_id, "kill_argument")
    kill_arg = loads(kill_row["content"], {}) if kill_row else None

    # 1. Claims and citation integrity
    claims, cited_ids, unresolved = [], set(), set()
    for sentence in split_sentences(text):
        citations = CITATION.findall(sentence["text"])
        numbers = [n for n in _numbers(CITATION.sub("", sentence["text"])) if _is_reportable(n, sentence["text"])]
        if not (citations or numbers or CLAIM_CUES.search(sentence["text"]) or NOVELTY_CUES.search(sentence["text"])):
            continue
        claim: dict[str, Any] = {"text": sentence["text"], "offset": sentence["offset"], "citations": citations, "signals": []}
        support = []
        for cid in citations:
            cited_ids.add(cid)
            if cid in sources:
                source = sources[cid]
                quotes = [e for e in evidence if e["source_id"] == cid and e["status"] == "quote_found"]
                overlap = lexical_support(sentence["text"], source["content"])
                quote_overlap = max((lexical_support(sentence["text"], e["quote"] + " " + e["claim"]) for e in quotes), default=0.0)
                cross_lingual = _script(CITATION.sub("", sentence["text"])) != _script(source["content"][:2000])
                if cross_lingual:
                    # Lexical overlap cannot compare languages; report availability of located quotes instead of a verdict.
                    level = "crosslingual_quotes_available" if quotes else "crosslingual_unassessed"
                else:
                    level = "quote_backed" if quotes and quote_overlap >= 0.25 else "source_related" if overlap >= 0.35 else "weak"
                support.append({"id": cid, "type": "source", "level": level, "lexical_overlap": overlap, "quote_overlap": quote_overlap, "read_scope": source["read_scope"]})
                if source["read_scope"] in LIMITED_SCOPES:
                    claim["signals"].append("citation_limited_scope")
            elif cid in artifacts:
                support.append({"id": cid, "type": "artifact", "kind": artifacts[cid]["kind"], "level": "stale" if artifacts[cid]["stale"] else "artifact_reference"})
            else:
                unresolved.add(cid)
                support.append({"id": cid, "type": "unresolved", "level": "unresolved"})
                claim["signals"].append("citation_unresolved")
        claim["support"] = support
        if numbers:
            matched = [n for n in numbers if _matches(n, result_pool)]
            claim["numbers"] = {"reported": numbers, "matched_execution": matched, "unmatched": [n for n in numbers if n not in matched]}
            if claim["numbers"]["unmatched"] and not citations:
                claim["signals"].append("number_not_in_results")
        if citations and support and all(item["level"] in {"weak", "unresolved"} for item in support):
            claim["signals"].append("weak_support")
        if not citations and not numbers and re.search(r"(研究|文献|已有|previous|prior|literature|studies|reported)", sentence["text"], re.I):
            claim["signals"].append("uncited_literature_assertion")
        if CAUSAL.search(sentence["text"]) and not CAUSAL_NEGATION.search(sentence["text"]) and not contract.get("causal_claims_allowed") and contract.get("design_type") not in {"experimental"}:
            claim["signals"].append("causal_language_without_design")
        for hid in re.findall(r"\bH\d{1,2}\b", sentence["text"]):
            final = (verdicts.get(hid) or {}).get("final")
            if final in {"no", "partial", "unreviewed"} and SUPPORT_WORDS.search(sentence["text"]) and not HEDGE_WORDS.search(sentence["text"]):
                claim["signals"].append("claim_exceeds_verdict")
        if SIGNIFICANCE.search(sentence["text"]) and not (P_VALUE.search(sentence["text"]) or re.search(r"p_?value|pvalue", dumps(execution_results), re.I)):
            claim["signals"].append("significance_without_test")
        if novelty and novelty.get("status") in {"overlapping", "insufficient_literature", "unreviewed"} and NOVELTY_CUES.search(sentence["text"]) and not HEDGE_WORDS.search(sentence["text"]):
            claim["signals"].append("novelty_exceeds_check")
        claim["id"] = f"auto_claim_{len(claims) + 1}"
        claims.append(claim)

    # 2. Contract coverage (implementation drift)
    hypotheses = [h for h in contract.get("hypotheses", []) if isinstance(h, dict)] if isinstance(contract, dict) else []
    tested_keys = set((execution_results.get("hypotheses") or {}).keys()) if isinstance(execution_results, dict) and isinstance(execution_results.get("hypotheses"), dict) else set()
    coverage = [{"id": h.get("id"), "statement": h.get("statement"), "tested_in_execution": h.get("id") in tested_keys,
                 "reported_in_manuscript": bool(h.get("id") and re.search(rf"\b{re.escape(h['id'])}\b", text)) or lexical_support(str(h.get("statement", "")), text) >= 0.5}
                for h in hypotheses]
    memory_ids = {h.get("id") for h in memory.get("hypotheses", []) if isinstance(h, dict)}
    contract_ids = {h.get("id") for h in hypotheses}
    manuscript_ids = set(re.findall(r"\bH\d{1,2}\b", text))
    unknown_hypotheses = sorted(manuscript_ids - memory_ids - contract_ids) if (memory_ids or contract_ids) else []

    # 3. Reviewer rubric (structured blocks in the latest isolated reviews)
    rubric = []
    for row in db.all("SELECT id,title,content,metadata FROM artifacts WHERE project_id=? AND kind='review_report' AND stale=0 ORDER BY rowid DESC LIMIT 2", (project_id,)):
        block = extract_blocks(row["content"]).get("review_scores")
        if isinstance(block, dict):
            scores = {k: block.get(k) for k in RUBRIC_KEYS if isinstance(block.get(k), (int, float))}
            rubric.append({"artifact_id": row["id"], "title": row["title"], "scores": scores, "decision": block.get("decision"), "failure_modes": block.get("failure_modes", [])})
    agreement = {}
    if len(rubric) == 2:
        for key in RUBRIC_KEYS:
            a, b = rubric[0]["scores"].get(key), rubric[1]["scores"].get(key)
            if a is not None and b is not None:
                agreement[key] = abs(a - b)

    # 4. Evidence quality
    literature_sources = [s for s in sources.values() if s["kind"] not in {"csv", "tsv", "xlsx", "json", "python"}]
    evidence_total = len(evidence)
    evidence_verified = sum(1 for e in evidence if e["status"] == "quote_found")

    def count(signal: str) -> int:
        return sum(1 for c in claims if signal in c["signals"])

    numbers_reported = sum(len(c.get("numbers", {}).get("reported", [])) for c in claims)
    numbers_matched = sum(len(c.get("numbers", {}).get("matched_execution", [])) for c in claims)
    assessable = {"quote_backed", "source_related", "artifact_reference", "weak", "unresolved", "stale"}
    cited_claims = [c for c in claims if c["citations"]]
    assessed_claims = [c for c in cited_claims if any(s["level"] in assessable for s in c["support"])]
    supported = [c for c in assessed_claims if any(s["level"] in {"quote_backed", "source_related", "artifact_reference"} for s in c["support"])]
    metrics = {
        "claim_count": len(claims),
        "cited_claim_share": round(len(cited_claims) / len(claims), 3) if claims else None,
        "citation_support_rate": round(len(supported) / len(assessed_claims), 3) if assessed_claims else None,
        "crosslingual_citations_unassessed": sum(1 for c in cited_claims if c not in assessed_claims),
        "quote_backed_claims": sum(1 for c in claims if any(s["level"] == "quote_backed" for s in c["support"])),
        "unresolved_citations": sorted(unresolved),
        "limited_scope_citations": sorted({cid for cid in cited_ids if cid in sources and sources[cid]["read_scope"] in LIMITED_SCOPES}),
        "numeric_consistency_rate": round(numbers_matched / numbers_reported, 3) if numbers_reported and result_pool else None,
        "numbers_reported": numbers_reported,
        "numbers_matched": numbers_matched,
        "contract_hypotheses": len(hypotheses),
        "contract_tested_rate": round(sum(1 for c in coverage if c["tested_in_execution"]) / len(coverage), 3) if coverage else None,
        "contract_reported_rate": round(sum(1 for c in coverage if c["reported_in_manuscript"]) / len(coverage), 3) if coverage else None,
        "causal_language_flags": count("causal_language_without_design"),
        "significance_flags": count("significance_without_test"),
        "uncited_literature_assertions": count("uncited_literature_assertion"),
        "evidence_rows": evidence_total,
        "evidence_quote_verified_rate": round(evidence_verified / evidence_total, 3) if evidence_total else None,
        "literature_sources": len(literature_sources),
        "full_text_sources": sum(1 for s in literature_sources if s["read_scope"] == "full"),
        "reviewer_mean_overall": round(mean([r["scores"]["overall"] for r in rubric if "overall" in r["scores"]]), 2) if any("overall" in r["scores"] for r in rubric) else None,
        "reviewer_disagreement": agreement,
        "claims_exceeding_verdict": count("claim_exceeds_verdict"),
        "novelty_overclaim_flags": count("novelty_exceeds_check"),
        "novelty_status": novelty.get("status") if novelty else None,
        "experiment_audit_overall": audit.get("overall") if audit else None,
        "manuscript_audit_overall": manuscript_audit.get("overall") if manuscript_audit else None,
        "kill_argument_severity": kill_arg.get("severity") if kill_arg else None,
        "claim_verdict_counts": {key: sum(1 for v in verdicts.values() if v.get("final") == key) for key in ("yes", "partial", "no", "unreviewed")} if verdicts else None,
    }
    try:
        sem_rows = db.all("SELECT claim_id,effective_verdict FROM semantic_prechecks WHERE project_id=? AND artifact_id=? ORDER BY created_at,rowid", (project_id, manuscript["id"]))
        latest_sem = {r["claim_id"]: r["effective_verdict"] for r in sem_rows}
    except Exception:
        latest_sem = {}
    metrics["semantic_prechecked_claims"] = len(latest_sem)
    metrics["semantic_support_counts"] = ({k: sum(1 for v in latest_sem.values() if v == k) for k in ("entailed", "limited_by_scope", "partial", "unsupported", "contradicted", "unverified")} if latest_sem else None)
    reviewer_meta = next((loads(row["metadata"], {}).get("reviewer") for row in db.all("SELECT metadata FROM artifacts WHERE project_id=? AND kind IN ('review_report','claim_verdicts','experiment_audit','novelty_check','manuscript_audit','kill_argument') AND stale=0 ORDER BY rowid DESC", (project_id,)) if loads(row["metadata"], {}).get("reviewer")), None)
    assurance = {
        "reviewer_independence": reviewer_meta,
        "experiment_audit": audit, "experiment_audit_id": audit_row["id"] if audit_row else None,
        "claim_verdicts": verdicts, "claim_verdicts_id": verdict_row["id"] if verdict_row else None,
        "novelty_check": novelty, "novelty_check_id": novelty_row["id"] if novelty_row else None,
        "manuscript_audit": manuscript_audit, "manuscript_audit_id": manuscript_audit_row["id"] if manuscript_audit_row else None,
        "kill_argument": kill_arg, "kill_argument_id": kill_row["id"] if kill_row else None,
    }
    failure_signals = {
        "implementation_drift": ([c["id"] for c in coverage if not c["tested_in_execution"]] if execution else []) + ([f"experiment_audit:{k}" for k, v in audit["dimensions"].items() if v["status"] in {"FAIL", "BLOCKED"}] if audit else []),
        "overexcitement": [c["id"] for c in claims if {"causal_language_without_design", "significance_without_test", "number_not_in_results", "claim_exceeds_verdict", "novelty_exceeds_check"} & set(c["signals"])],
        "memory_degradation": unknown_hypotheses,
        "citation_fabrication": sorted(unresolved) + metrics["limited_scope_citations"],
        "weak_evidence": [c["id"] for c in claims if "weak_support" in c["signals"]],
        "training_data_bias": [c["id"] for c in claims if "uncited_literature_assertion" in c["signals"]],
    }
    usage = db.one("SELECT COUNT(*) n, COALESCE(SUM(input_tokens),0) i, COALESCE(SUM(output_tokens),0) o, SUM(cost_usd) c FROM usage_records WHERE project_id=?", (project_id,))
    attempts = db.one("SELECT COUNT(*) n FROM artifacts WHERE project_id=? AND kind='execution_attempt'", (project_id,))
    manuscript_versions = db.one("SELECT COUNT(*) n FROM artifacts WHERE project_id=? AND kind='manuscript' AND stale=0", (project_id,))["n"]
    review_rounds = db.one("SELECT COUNT(*) n FROM artifacts WHERE project_id=? AND kind='review_synthesis' AND stale=0", (project_id,))["n"]
    process = {"model_calls": usage["n"], "input_tokens": usage["i"], "output_tokens": usage["o"], "cost_usd": usage["c"],
               "execution_attempts": attempts["n"], "manuscript_versions": manuscript_versions, "review_rounds": review_rounds,
               "stale_artifacts": db.one("SELECT COUNT(*) n FROM artifacts WHERE project_id=? AND stale=1", (project_id,))["n"],
               "memory_version": current_memory(db, project_id)["version"]}
    try:
        effort = db.one("SELECT COALESCE(SUM(seconds),0) s FROM time_entries WHERE project_id=?", (project_id,))
        process["human_seconds_logged"] = effort["s"]
    except Exception:
        process["human_seconds_logged"] = None
    return {
        "status": "evaluated", "project_id": project_id, "plan_version": project["plan_version"], "domain": project.get("domain") or "general",
        "manuscript": {"id": manuscript["id"], "version": manuscript["version"], "sha256": manuscript["sha256"]},
        "execution_record_id": execution["id"] if execution else None, "analysis_contract_id": contract_row["id"] if contract_row else None,
        "metrics": metrics, "claims": claims, "contract_coverage": coverage, "reviewer_rubric": rubric,
        "failure_mode_signals": {key: {"description": FAILURE_MODES[key], "items": value, "flagged": bool(value)} for key, value in failure_signals.items()},
        "process": process, "assurance": assurance,
        "boundary": "自动评估只检查可计算的一致性信号（引用可解析性、词汇重合、数值对应、契约覆盖、措辞）。它不能判断语义正确性或科学价值，也不会替代研究者在主张台账中的检查。",
        "generated_at": utcnow(),
    }


def install_evaluation_routes(app, wf):
    @app.get("/api/projects/{project_id}/evaluation")
    def evaluation(project_id: str, manuscript_id: str | None = None):
        return evaluate_project(wf, project_id, manuscript_id)

    @app.get("/api/projects/{project_id}/memory")
    def memory(project_id: str):
        wf.require_project(project_id)
        rows = wf.db.all("SELECT version,stage,run_id,artifact_id,created_at FROM research_memory WHERE project_id=? ORDER BY version DESC LIMIT 50", (project_id,))
        return {"current": current_memory(wf.db, project_id), "history": [dict(row) for row in rows]}
