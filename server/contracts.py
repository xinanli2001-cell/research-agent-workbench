"""Typed research contracts and long-horizon research memory.

Borrowed ideas: FAROS "PlanPackage" (a typed contract that carries scientific
intent across stages) and "Research Memory" (versioned provenance of
hypotheses, decisions and findings), plus Open Science Desktop's provenance
records.  The goal is to counter two failure modes documented in
"Why LLMs Aren't Scientists Yet" (arXiv:2601.03315): implementation drift and
memory/context degradation over long tasks.
"""

from __future__ import annotations

import json
import re
from typing import Any

from .db import dumps, loads, new_id, utcnow

FENCE = re.compile(r"```json[ \t]*(?P<label>[A-Za-z_]+)?[ \t]*\n(?P<body>.*?)```", re.S | re.I)
MEMORY_LISTS = ("hypotheses", "key_decisions", "constraints", "open_questions", "key_findings", "search_queries", "terminology")
DESIGN_TYPES = {"descriptive", "correlational", "quasi_experimental", "experimental", "computational", "simulation", "qualitative", "review"}
MEMORY_SCHEMA_HINT = ('在正文最后附一个 ```json state_update``` 代码块，只写本阶段新增或更新的内容，字段可省略：'
                      '{"research_question": "…", "hypotheses": [{"id": "H1", "statement": "…", "status": "proposed|tested|supported|not_supported|dropped"}], '
                      '"key_decisions": ["…"], "constraints": ["…"], "open_questions": ["…"], "key_findings": [{"text": "…", "basis": "来源或产物 ID"}], '
                      '"search_queries": ["英文检索式"], "terminology": [{"term": "…", "definition": "…"}]}。'
                      '不得在状态块写入未实际获得的结果。')
CONTRACT_SCHEMA_HINT = ('在设计正文之后附一个 ```json analysis_contract``` 代码块，供自动执行和一致性检查使用：'
                        '{"design_type": "descriptive|correlational|quasi_experimental|experimental|computational|simulation|qualitative|review", '
                        '"hypotheses": [{"id": "H1", "statement": "…", "test": "具体统计或计算方法", "success_criterion": "预先设定的判定标准"}], '
                        '"datasets": [{"source_id": "项目来源 ID", "unit_of_analysis": "…", "variables": [{"name": "列名", "role": "outcome|predictor|covariate|group|id", "unit": "…"}], "missing_data_rule": "…", "split_rule": "…"}], '
                        '"analysis_steps": ["…"], "expected_outputs": ["results.json 中的键或图表文件名"], "random_seed": 20260915, '
                        '"causal_claims_allowed": false, "limitations": ["…"]}。'
                        '字段必须对应真实上传的数据列；无法确定的内容写入 open_questions，不要猜测。')


def extract_blocks(text: str) -> dict[str, Any]:
    """Parse labelled ```json <label>``` blocks. Unlabelled blocks are ignored."""
    found: dict[str, Any] = {}
    for match in FENCE.finditer(text or ""):
        label = (match.group("label") or "").lower()
        if not label:
            continue
        try:
            found[label] = json.loads(match.group("body"))
        except json.JSONDecodeError as exc:
            found[f"{label}__error"] = f"JSON 解析失败：{exc.msg}（第 {exc.lineno} 行）"
    return found


def strip_blocks(text: str, labels: set[str]) -> str:
    def replace(match: re.Match) -> str:
        return "" if (match.group("label") or "").lower() in labels else match.group(0)
    return FENCE.sub(replace, text or "").rstrip() + "\n"


def validate_contract(contract: Any, data_sources: dict[str, list[str]] | None = None) -> list[str]:
    """Return problems; an empty list means the contract is usable for automated execution."""
    if not isinstance(contract, dict):
        return ["缺少 analysis_contract JSON 块"]
    problems = []
    if contract.get("design_type") not in DESIGN_TYPES:
        problems.append("design_type 缺失或不在允许值内")
    hypotheses = contract.get("hypotheses")
    if not isinstance(hypotheses, list) or not hypotheses:
        problems.append("至少需要一个带 id 的假设或分析问题")
    else:
        ids = [h.get("id") for h in hypotheses if isinstance(h, dict)]
        if len(ids) != len(hypotheses) or not all(isinstance(i, str) and i.strip() for i in ids):
            problems.append("每个假设都需要非空 id")
        if len(set(ids)) != len(ids):
            problems.append("假设 id 重复")
        for h in hypotheses:
            if isinstance(h, dict) and not (h.get("test") and h.get("success_criterion")):
                problems.append(f"假设 {h.get('id')} 缺少 test 或 success_criterion")
    datasets = contract.get("datasets")
    if not isinstance(datasets, list):
        problems.append("datasets 必须是列表")
        datasets = []
    for dataset in datasets:
        if not isinstance(dataset, dict):
            problems.append("datasets 条目必须是对象")
            continue
        if not dataset.get("unit_of_analysis"):
            problems.append(f"数据 {dataset.get('source_id')} 缺少分析单位")
        if data_sources is not None:
            source_id = dataset.get("source_id")
            if source_id not in data_sources:
                problems.append(f"数据来源 {source_id} 不是本项目已上传的数据文件")
            else:
                columns = set(data_sources[source_id])
                for variable in dataset.get("variables") or []:
                    name = variable.get("name") if isinstance(variable, dict) else None
                    if columns and name not in columns:
                        problems.append(f"变量 {name} 不在数据 {source_id} 的列中")
    return sorted(set(problems))


def _merge_list(current: list, update: list, key: str | None) -> list:
    result = list(current)
    for item in update:
        if key and isinstance(item, dict) and item.get(key):
            existing = next((i for i, old in enumerate(result) if isinstance(old, dict) and old.get(key) == item[key]), None)
            if existing is not None:
                result[existing] = {**result[existing], **item}
                continue
        if item not in result:
            result.append(item)
    return result[-60:]


def merge_memory(current: dict[str, Any], update: dict[str, Any], *, stage: str, artifact_id: str | None) -> dict[str, Any]:
    merged = dict(current or {})
    if not isinstance(update, dict):
        return merged
    if isinstance(update.get("research_question"), str) and update["research_question"].strip():
        merged["research_question"] = update["research_question"].strip()
    keys = {"hypotheses": "id", "terminology": "term", "key_findings": "text"}
    for field in MEMORY_LISTS:
        value = update.get(field)
        if isinstance(value, list):
            if field == "key_findings":
                value = [{**item, "stage": stage, "artifact_id": artifact_id} if isinstance(item, dict) else item for item in value]
            merged[field] = _merge_list(merged.get(field, []), value, keys.get(field))
    return merged


def ensure_tables(db) -> None:
    with db.lock:
        db.conn.executescript('''
          CREATE TABLE IF NOT EXISTS research_memory (
            id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            version INTEGER NOT NULL, stage TEXT NOT NULL, run_id TEXT, artifact_id TEXT,
            data TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(project_id, version)
          );
        ''')


def current_memory(db, project_id: str) -> dict[str, Any]:
    row = db.one("SELECT * FROM research_memory WHERE project_id=? ORDER BY version DESC LIMIT 1", (project_id,))
    return {"version": row["version"], "stage": row["stage"], "data": loads(row["data"], {}), "created_at": row["created_at"]} if row else {"version": 0, "stage": None, "data": {}, "created_at": None}


def record_memory(db, project_id: str, update: dict[str, Any], *, stage: str, run_id: str | None, artifact_id: str | None) -> dict[str, Any]:
    with db.transaction() as conn:
        row = conn.execute("SELECT * FROM research_memory WHERE project_id=? ORDER BY version DESC LIMIT 1", (project_id,)).fetchone()
        previous = loads(row["data"], {}) if row else {}
        if artifact_id and conn.execute("SELECT 1 FROM research_memory WHERE project_id=? AND artifact_id=?", (project_id, artifact_id)).fetchone():
            return current_memory(db, project_id)  # idempotent on resume
        merged = merge_memory(previous, update, stage=stage, artifact_id=artifact_id)
        version = (row["version"] if row else 0) + 1
        conn.execute("INSERT INTO research_memory(id,project_id,version,stage,run_id,artifact_id,data,created_at) VALUES(?,?,?,?,?,?,?,?)",
                     (new_id("mem_"), project_id, version, stage, run_id, artifact_id, dumps(merged), utcnow()))
    db.event(project_id, "memory.updated", f"研究记忆已更新（{stage}）", {"version": version, "artifact_id": artifact_id})
    return current_memory(db, project_id)
