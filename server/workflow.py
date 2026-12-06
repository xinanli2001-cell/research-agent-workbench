from __future__ import annotations

import hashlib
import importlib
import re
import json
import os
import threading
import time
import tempfile
import fcntl
from decimal import Decimal, ROUND_HALF_UP, ROUND_CEILING
from pathlib import Path
from typing import Any

from .db import Database, dumps, loads, new_id, utcnow
from .security import Security
from .usage import DEFAULT_SETTINGS, budget_state, effective_budget_mode, estimate_cost, is_configured_price, operation_priced, provider_snapshot, setting_snapshot, normalize_usage, protocol_for


STAGES = [
    ("S1", "研究问题", "明确问题、范围、假设与未知项。"),
    ("S2", "文献与证据", "检索材料，记录出处、阅读范围与支持关系。"),
    ("S3", "研究设计", "登记并确认方法、数据、分析与检查条件。"),
    ("S4", "执行与实验", "执行固定分析配方，或登记人工任务。"),
    ("S5", "分析与图表", "检查实际结果、复现信息与解释边界。"),
    ("S6", "写作与表达", "保留可编辑稿件及引用、结果版本。"),
    ("S7", "审查与返修", "保留隔离报告、分歧、主张检查与返修记录。"),
]


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _public_project(row: dict[str, Any]) -> dict[str, Any]:
    value = {k: row[k] for k in ("id", "title", "goal", "mode", "language", "status", "stage", "plan_version", "budget_usd", "created_at", "updated_at")}
    value["domain"] = row["domain"] if "domain" in row.keys() and row["domain"] else "general"
    return value


class Workflow:
    def __init__(self, db: Database, data_dir: Path, security: Security):
        self.db, self.data_dir, self.security = db, Path(data_dir), security
        self._dispatch_lock = threading.RLock()
        self._lease_handle = None
        self._lease_path = self.data_dir / "scheduler.lock"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._migrate()
        from .runner import Runner
        self.runner = Runner(self)
        self._capability_cache = None
        self._capability_time = 0.0

    def _migrate(self) -> None:
        from .contracts import ensure_tables
        with self.db.lock:
            for table, column, definition in (("projects", "domain", "TEXT NOT NULL DEFAULT 'general'"), ("evidence", "origin", "TEXT NOT NULL DEFAULT 'user'"),
                                              ("evidence", "relevance", "REAL"), ("evidence", "stance", "TEXT"), ("evidence", "run_id", "TEXT")):
                try:
                    self.db.conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
                except Exception:
                    pass
        ensure_tables(self.db)

    def project(self, project_id: str) -> dict[str, Any] | None:
        return self.db.row(self.db.one("SELECT * FROM projects WHERE id=?", (project_id,)))

    def require_project(self, project_id: str) -> dict[str, Any]:
        row = self.project(project_id)
        if not row:
            raise KeyError("project not found")
        return row

    def project_response(self, project_id: str) -> dict[str, Any]:
        project = self.require_project(project_id)
        latest_run = self.db.one('SELECT steps FROM runs WHERE project_id=? ORDER BY rowid DESC LIMIT 1', (project_id,))
        step_states = {step['stage']:step['status'] for step in loads(latest_run['steps'], [])} if latest_run else {}
        stages = [{"id": sid, "title": title, "status": step_states.get(sid, 'pending'), "description": desc} for sid, title, desc in STAGES]
        sources = [self._source(r) for r in self.db.all("SELECT * FROM sources WHERE project_id=? ORDER BY created_at,id", (project_id,))]
        artifacts = [self._artifact(r) for r in self.db.all("SELECT * FROM artifacts WHERE project_id=? ORDER BY created_at DESC,rowid DESC", (project_id,))]
        runs = [self._run(r) for r in self.db.all("SELECT * FROM runs WHERE project_id=? ORDER BY COALESCE(started_at,'') DESC,rowid DESC", (project_id,))]
        inbox = [self._inbox(r) for r in self.db.all("SELECT * FROM inbox WHERE project_id=? ORDER BY CASE status WHEN 'open' THEN 0 ELSE 1 END,created_at", (project_id,))]
        decisions = [self._decision(r) for r in self.db.all("SELECT * FROM decisions WHERE project_id=? ORDER BY created_at,id", (project_id,))]
        evidence = [dict(r) for r in self.db.all("SELECT * FROM evidence WHERE project_id=? ORDER BY created_at,id", (project_id,))]
        events = [self._event(r) for r in self.db.all("SELECT * FROM events WHERE project_id=? ORDER BY id", (project_id,))]
        pending = sum(x["status"] in {"open", "waiting_user"} for x in inbox)
        return {"project": _public_project(project), "stages": stages, "sources": sources, "artifacts": artifacts, "runs": runs, "inbox": inbox, "decisions": decisions, "evidence": evidence, "events": events, "metrics": {"source_count": len(sources), "artifact_count": len(artifacts), "pending_count": pending, "cost_usd": None if any(x.get("cost_status") in {"unknown", "unpriced"} for x in runs) else round(sum(float(x.get("cost_usd") or 0) for x in runs), 8)}, "capabilities": self.capabilities(), "memory": self._memory(project_id)}

    def _memory(self, project_id: str) -> dict[str, Any]:
        from .contracts import current_memory
        return current_memory(self.db, project_id)

    def create_project(self, title: str, goal: str, mode: str, language: str = "zh", budget_usd: float = 0, domain: str = "general") -> dict[str, Any]:
        pid, ts = new_id("prj_"), utcnow()
        with self.db.transaction() as conn:
            micros = int((Decimal(str(budget_usd)) * 1_000_000).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            conn.execute("INSERT INTO projects(id,title,goal,mode,language,status,stage,plan_version,budget_usd,budget_micros,created_at,updated_at,domain) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", (pid, title, goal, mode, language, "idle", "S1", 1, float(Decimal(micros) / Decimal(1_000_000)), micros, ts, ts, domain or "general"))
        self.db.event(pid, "project.created", "Project created", {"mode": mode, "domain": domain})
        return _public_project(self.require_project(pid))

    def acquire_dispatcher(self) -> None:
        if self._lease_handle is not None:
            return
        handle = self._lease_path.open("a+")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            handle.close()
            raise ValueError("another service process owns the scheduler lease") from exc
        handle.seek(0); handle.truncate(); handle.write(str(os.getpid())); handle.flush(); os.fsync(handle.fileno())
        self._lease_handle = handle

    def close(self) -> None:
        self.runner.close()
        if any(thread.is_alive() for thread in self.runner.threads.values()):
            return  # retain the process lease until in-flight work has stopped
        if self._lease_handle is not None:
            try: fcntl.flock(self._lease_handle.fileno(), fcntl.LOCK_UN)
            finally:
                self._lease_handle.close(); self._lease_handle = None

    def patch_project(self, project_id: str, values: dict[str, Any]) -> dict[str, Any]:
        old = self.require_project(project_id)
        if int(values["plan_version"]) != int(old["plan_version"]):
            raise ValueError("plan version conflict")
        changed_goal = (values.get("goal") is not None and values.get("goal") != old["goal"]) or (values.get("domain") is not None and values.get("domain") != (old["domain"] or "general"))
        updates, params = [], []
        for key in ("title", "goal", "language", "domain"):
            if values.get(key) is not None:
                updates.append(f"{key}=?"); params.append(values[key])
        if values.get("budget_usd") is not None:
            micros = int((Decimal(str(values["budget_usd"])) * 1_000_000).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            updates.extend(["budget_usd=?", "budget_micros=?"]); params.extend([float(Decimal(micros) / Decimal(1_000_000)), micros])
        if changed_goal:
            updates.append("plan_version=plan_version+1")
        updates.append("updated_at=?"); params.append(utcnow()); params.append(project_id)
        with self.db.transaction() as conn:
            conn.execute(f"UPDATE projects SET {','.join(updates)} WHERE id=?", params)
            if changed_goal:
                conn.execute("UPDATE artifacts SET stale=1, acceptance_status='needs_review' WHERE project_id=?", (project_id,))
        self.db.event(project_id, "project.updated", "Project updated", {"plan_changed": changed_goal})
        return _public_project(self.require_project(project_id))

    def add_text_source(self, project_id: str, title: str, content: str, kind: str, read_scope: str, filename: str | None = None, metadata: dict[str, Any] | None = None, doi: str | None = None, url: str | None = None) -> dict[str, Any]:
        self.require_project(project_id)
        digest = sha256_text(content)
        existing = self.db.one("SELECT * FROM sources WHERE project_id=? AND sha256=?", (project_id, digest))
        if existing:
            return self._source(existing)
        previous = self.db.one("SELECT COALESCE(MAX(version),0) n FROM sources WHERE project_id=? AND title=?", (project_id, title))
        version = int(previous["n"]) + 1
        sid, ts = new_id("src_"), utcnow()
        stored_metadata = dict(metadata or {})
        stored_metadata.setdefault("path", f"sources/{digest}.txt")
        self._write_object(project_id, "sources", digest, content.encode("utf-8"), ".txt")
        with self.db.transaction() as conn:
            conn.execute("INSERT INTO sources(id,project_id,title,filename,kind,doi,url,content,read_scope,sha256,version,created_at,metadata) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", (sid, project_id, title, filename, kind, doi, url, content, read_scope, digest, version, ts, dumps(stored_metadata)))
            impacted: list[str] = []
            if version > 1:
                old_ids = [r["id"] for r in conn.execute("SELECT id FROM sources WHERE project_id=? AND title=? AND id<>?", (project_id, title, sid)).fetchall()]
                impacted = self._propagate_staleness(conn, project_id, old_ids)
                plan_impacted = bool(impacted) and bool(conn.execute(
                    f"SELECT 1 FROM artifacts WHERE project_id=? AND id IN ({','.join('?' for _ in impacted)}) AND kind IN ('research_plan','analysis_contract') LIMIT 1",
                    (project_id, *impacted),
                ).fetchone())
                if plan_impacted:
                    conn.execute("UPDATE projects SET plan_version=plan_version+1,status='paused',updated_at=? WHERE id=?", (ts, project_id))
                elif impacted:
                    conn.execute("UPDATE projects SET updated_at=? WHERE id=?", (ts, project_id))
        self.db.event(project_id, "source.added", "Source added", {"source_id": sid, "version": version, "impacted_artifacts": impacted})
        if version > 1:
            self.db.event(project_id, "artifact.stale_propagated", f"来源《{title}》更新至 v{version}，按依赖图标记 {len(impacted)} 个下游产物待复核。", {"source_id": sid, "impacted_artifact_ids": impacted})
        return self._source(self.db.one("SELECT * FROM sources WHERE id=?", (sid,)))

    def add_file_source(self, project_id: str, filename: str, data: bytes) -> dict[str, Any]:
        try:
            parser = importlib.import_module("server.integrations.documents")
            parsed = parser.parse_document(data, filename)
        except Exception as exc:
            raise ValueError(f"cannot parse {filename}: {exc}") from exc
        digest = hashlib.sha256(data).hexdigest()
        extension = Path(filename).suffix.lower()
        self._write_object(project_id, 'sources', digest, data, extension)
        return self.add_text_source(project_id, filename, parsed.get("content", ""), parsed.get("kind", "text"), parsed.get("read_scope", "metadata"), filename=filename, metadata={**(parsed.get("metadata") or {}), "bytes": len(data), 'raw_sha256': digest, 'raw_path': f'sources/{digest}{extension}'})

    def add_evidence(self, project_id: str, source_id: str, claim: str, quote: str, locator: str, *, origin: str = "user", relevance: float | None = None, stance: str | None = None, run_id: str | None = None) -> dict[str, Any]:
        source = self.db.one("SELECT * FROM sources WHERE id=? AND project_id=?", (source_id, project_id))
        if not source:
            raise KeyError("source not found")
        # A located quote only establishes that the words exist in the source; it is not a semantic verification.
        from .integrations.retrieval import locate_quote
        status = "quote_found" if quote and (quote in source["content"] or (origin != "user" and locate_quote(quote, source["content"]) is not None)) else "unverified"
        eid, ts = new_id("ev_"), utcnow()
        with self.db.transaction() as conn:
            conn.execute("INSERT INTO evidence(id,project_id,source_id,claim,quote,locator,status,created_at,origin,relevance,stance,run_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (eid, project_id, source_id, claim, quote, locator, status, ts, origin, relevance, stance, run_id))
        self.db.event(project_id, "evidence.added", "Evidence recorded", {"evidence_id": eid, "status": status})
        return dict(self.db.one("SELECT * FROM evidence WHERE id=?", (eid,)))

    def search(self, project_id: str, query: str, limit: int, providers: list[str] | None = None) -> dict[str, Any]:
        project = self.require_project(project_id)
        from .domains import domain_profile
        providers = providers or (domain_profile(project["domain"])["providers"] if project["domain"] and project["domain"] != "general" else None)
        try:
            mod = importlib.import_module("server.integrations.literature")
        except Exception as exc:
            return {"sources": [], "errors": [f"literature integration unavailable: {exc}"], "query": query}
        try:
            result = mod.search_literature(query, limit=limit, providers=providers) if providers else mod.search_literature(query, limit=limit)
        except Exception as exc:
            return {"sources": [], "errors": [str(exc)], "query": query}
        added, errors, skipped = [], list(result.get("errors", [])), 0
        known_dois = {str(r["doi"]).lower() for r in self.db.all("SELECT doi FROM sources WHERE project_id=? AND doi IS NOT NULL", (project_id,))}
        known_titles = {re.sub(r"\W+", "", str(r["title"]).lower()) for r in self.db.all("SELECT title FROM sources WHERE project_id=? AND kind LIKE 'literature%'", (project_id,))}
        for item in result.get("sources", []):
            try:
                title = item.get("title") or "Untitled"
                doi, url = item.get("doi"), item.get("url")
                title_key = re.sub(r"\W+", "", title.lower())
                if (doi and doi.lower() in known_dois) or (title_key and title_key in known_titles):
                    skipped += 1
                    continue
                known_titles.add(title_key)
                if doi:
                    known_dois.add(doi.lower())
                content = item.get("content") or ""
                # Keep metadata-only records distinct, and prevent identical abstracts from collapsing distinct works.
                identity = f"\n\n[Source identity: title={title}; doi={doi or ''}; url={url or ''}]"
                if doi or url or not content.strip():
                    content = content + identity
                added.append(self.add_text_source(project_id, title, content, item.get("kind") or "literature", item.get("read_scope") or "metadata", metadata=item.get("metadata") or {}, doi=doi, url=url))
            except Exception as exc:
                errors.append(str(exc))
        return {"sources": added, "errors": errors, "query": query, "duplicates_skipped": skipped, "providers": result.get("providers")}

    def create_run(self, project_id: str, command_id: str, plan_version: int, max_steps: int, start_stage: str = "S1") -> dict[str, Any]:
        with self._dispatch_lock:
            self.acquire_dispatcher()
            self.require_project(project_id)
            prior = self.db.one("SELECT result FROM commands WHERE project_id=? AND command_id=?", (project_id, command_id))
            if prior:
                return loads(prior["result"])
            project = self.require_project(project_id)
            if int(plan_version) != int(project["plan_version"]):
                raise ValueError("plan version conflict")
            if self.db.one("SELECT 1 FROM external_operations WHERE project_id=? AND COALESCE(imported,0)=0 AND status IN ('sending','unknown','billingpending','billing_pending','pending') LIMIT 1", (project_id,)):
                raise ValueError('当前项目存在未核对的外部调用；不能启动新的计费运行。')
            unresolved = self.db.one("SELECT * FROM runs WHERE project_id=? AND status NOT IN ('completed','cancelled','failed') ORDER BY rowid DESC LIMIT 1", (project_id,))
            if unresolved and unresolved['plan_version'] == plan_version:
                result = self._run(unresolved)
                self.db.execute('INSERT INTO commands VALUES(?,?,?,?)', (project_id, command_id, dumps(result), utcnow()))
                return result
            rid, ts = new_id("run_"), utcnow()
            first = int(str(start_stage).lstrip("S") or 1)
            if not 1 <= first <= 7:
                raise ValueError("start_stage must be S1..S7")
            steps = [{"id": f"{rid}_S{i}", "stage": f"S{i}", "status": "pending", "artifact_ids": [], "error": None} for i in range(first, min(first + max_steps - 1, 7) + 1)]
            status, error = "waiting_resource", "请先在模型与设置中配置模型、密钥并启用调用；预算与价格可在监控模式下稍后补充。"
            cost_usd = 0.0
            if project["mode"] == "demo":
                status, error = ("completed", None) if steps[-1]["stage"] == "S7" else ("paused", "step limit reached")
                for step in steps:
                    stage = step["stage"]
                    demo_text = f"# {dict((sid, title) for sid, title, _ in STAGES)[stage]}\n\n[演示产物] 本内容展示 {stage} 阶段如何留存版本，不是实际研究结果。\n\n研究目标：{project['goal']}\n\n请在真实项目中添加原始材料并配置模型后开展研究。"
                    aid = self._create_artifact(project_id, stage, 'manuscript' if stage == 'S6' else 'demo_stage', f"{stage} 演示产物", demo_text, evidence_status="unverified", dependencies=self._artifact_ids(project_id), metadata={"demo": True, "stage": stage})
                    step["status"], step["artifact_ids"] = "completed", [aid["id"]]
                if steps[-1]["stage"] == "S7":
                    self._create_artifact(project_id, "S7", "demo_review_report", "演示：隔离审查 A", "[演示产物] 这是一份审查报告占位示例，未经真实模型或独立研究者审查。", metadata={"demo": True, "review_context": "A"})
                    self._create_artifact(project_id, "S7", "demo_review_report", "演示：隔离审查 B", "[演示产物] 这是一份审查报告占位示例，不构成研究结论或独立科学验证。", metadata={"demo": True, "review_context": "B"})
            elif self._live_authorized(project):
                status, error = "queued", None
            with self.db.transaction() as conn:
                current_stage = "S7" if status == "completed" else next((s["stage"] for s in steps if s["status"] in {"pending", "running"}), steps[0]["stage"])
                conn.execute("INSERT INTO runs(id,project_id,mode,status,current_stage,plan_version,started_at,finished_at,error,cost_usd,steps,command_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (rid, project_id, project["mode"], status, current_stage, plan_version, ts, ts if status == "completed" else None, error, cost_usd, dumps(steps), command_id))
            result = self._run(self.db.one("SELECT * FROM runs WHERE id=?", (rid,)))
            with self.db.transaction() as conn:
                conn.execute("INSERT INTO commands(project_id,command_id,result,created_at) VALUES(?,?,?,?)", (project_id, command_id, dumps(result), ts))
                conn.execute("UPDATE projects SET status=?,stage=?,updated_at=? WHERE id=?", (status, "S7" if status == "completed" else current_stage, ts, project_id))
            self.db.event(project_id, "run.created", "Run created", {"run_id": rid, "status": status, "start_stage": steps[0]["stage"]})
        if status == "queued":
            self.runner.start(rid)
        return result

    def _live_authorized(self, project: dict[str, Any]) -> bool:
        settings = self._settings()
        capability = self.capabilities()["model"]
        if not settings.get("model"):
            return False
        if not (capability.get("available") and settings.get("paid_calls_enabled")):
            return False
        # Inferred legacy limits retain their old project gate.  Explicit
        # monitor mode never requires a positive budget or price.
        if effective_budget_mode(settings) == "enforced" and (is_configured_price(settings.get("input_price_per_million")) or is_configured_price(settings.get("output_price_per_million")) or float(settings.get("budget_limit_usd") or 0) > 0):
            if float(project.get("budget_usd") or 0) <= 0:
                return False
        return True

    def dispatch_run(self, run_id: str, max_steps: int = 7) -> None:
        self.runner.start(run_id)

    def _settings(self) -> dict[str, Any]:
        settings = dict(DEFAULT_SETTINGS)
        rows = self.db.all("SELECT key,value FROM settings")
        settings.update({r["key"]: loads(r["value"], r["value"]) for r in rows})
        settings["_budget_mode_present"] = any(r["key"] == "budget_mode" for r in rows)
        settings.update({"api_key": self.security.api_key(), "has_api_key": self.security.has_api_key(),
                         "reviewer_api_key": self.security.reviewer_api_key(), "has_reviewer_api_key": self.security.has_reviewer_api_key()})
        settings["budget_mode"] = effective_budget_mode(settings)
        settings.pop("_budget_mode_present", None)
        return settings

    def _artifact_ids(self, project_id: str) -> list[str]:
        return [r["id"] for r in self.db.all("SELECT id FROM artifacts WHERE project_id=? ORDER BY created_at,id", (project_id,))]

    def _finish_operation(self, operation_id: str, status: str, error: str | None, cost: float | None) -> None:
        op = self.db.one("SELECT * FROM external_operations WHERE id=?", (operation_id,))
        if not op: return
        with self.db.transaction() as conn:
            conn.execute("UPDATE external_operations SET status=?,error=?,cost_usd=?,updated_at=? WHERE id=?", (status, error, cost, utcnow(), operation_id))
            if cost is not None:
                micros = int((Decimal(str(cost)) * 1000000).to_integral_value(rounding=ROUND_CEILING))
                conn.execute("UPDATE budget_reservations SET status='settled',settled_usd=?,amount_micros=? WHERE operation_id=?", (cost, micros, operation_id))

    def command_run(self, run_id: str, action: str, command_id: str) -> dict[str, Any]:
        launch = False
        with self._dispatch_lock, self.db.transaction() as conn:
            run = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            if not run:
                raise KeyError("run not found")
            project_id = run['project_id']
            previous = conn.execute('SELECT result FROM commands WHERE project_id=? AND command_id=?', (project_id, command_id)).fetchone()
            if previous:
                return loads(previous['result'])
            current, next_status = run['status'], run['status']
            generation = run['generation']
            if action in {'pause', 'cancel'} and current not in {'completed','failed','cancelled','reconciliation','stop_unconfirmed'}:
                thread = self.runner.threads.get(run_id)
                alive = thread is not None and thread.is_alive()
                next_status = 'paused' if action == 'pause' else 'stopping' if alive else 'cancelled'
                generation += 1
                if run_id in self.runner.cancels:
                    self.runner.cancels[run_id].set()
            elif action == 'resume' and current in {'paused','waiting_resource'}:
                project = self.require_project(project_id)
                if run['plan_version'] != project['plan_version']:
                    raise ValueError('plan version conflict; start a new run for the changed plan')
                if conn.execute("SELECT 1 FROM external_operations WHERE run_id=? AND COALESCE(imported,0)=0 AND status IN ('sending','unknown','billingpending','billing_pending','pending')", (run_id,)).fetchone():
                    next_status = 'reconciliation'
                elif conn.execute("SELECT 1 FROM inbox WHERE run_id=? AND status='open'", (run_id,)).fetchone():
                    next_status = 'waiting_user'
                elif self.runner.threads.get(run_id) and self.runner.threads[run_id].is_alive():
                    raise ValueError('前一步尚未返回，请稍后恢复；不会重复派发。')
                else:
                    next_status = 'queued' if self._live_authorized(project) else 'waiting_resource'
                    generation += 1
                    launch = next_status == 'queued'
            conn.execute('UPDATE runs SET status=?,generation=?,finished_at=? WHERE id=?', (next_status,generation,utcnow() if next_status=='cancelled' else None,run_id))
            conn.execute('UPDATE projects SET status=?,updated_at=? WHERE id=?', (next_status,utcnow(),project_id))
            result = self._run(conn.execute('SELECT * FROM runs WHERE id=?', (run_id,)).fetchone())
            conn.execute('INSERT INTO commands VALUES(?,?,?,?)', (project_id,command_id,dumps(result),utcnow()))
            self.db.event(project_id,'run.command',f'已记录运行操作：{action}',{'run_id':run_id,'status':next_status})
        if launch:
            self.acquire_dispatcher()
            self.runner.start(run_id)
        return result

    def answer_inbox(self, inbox_id: str, value: str, reason: str | None, plan_version: int, command_id: str) -> dict[str, Any]:
        launch = False
        with self._dispatch_lock, self.db.transaction() as conn:
            item = conn.execute('SELECT * FROM inbox WHERE id=?', (inbox_id,)).fetchone()
            if not item:
                raise KeyError('inbox item not found')
            prior = conn.execute('SELECT result FROM commands WHERE project_id=? AND command_id=?', (item['project_id'], command_id)).fetchone()
            if prior:
                return loads(prior['result'])
            project = self.require_project(item['project_id'])
            if item['status'] != 'open' or item['plan_version'] != plan_version or project['plan_version'] != plan_version:
                raise ValueError('inbox version conflict')
            options = loads(item['options'], [])
            if options and value not in {option.get('value') for option in options}:
                raise ValueError('请明确选择当前候选操作。')
            if value == 'change' and not (reason or '').strip():
                raise ValueError('请填写需要修改的设计内容。')
            answer = {'value':value,'reason':reason,'at':utcnow()}
            conn.execute("UPDATE inbox SET status='answered',answer=? WHERE id=?", (dumps(answer),inbox_id))
            conn.execute('INSERT INTO decisions VALUES(?,?,?,?,?,?,?,?)', (new_id('dec_'),item['project_id'],plan_version,'user',item['question'],value,reason,utcnow()))
            run = conn.execute('SELECT * FROM runs WHERE id=?', (item['run_id'],)).fetchone()
            if run and run['status'] == 'waiting_user':
                steps = loads(run['steps'], [])
                if item['kind'] == 'method_confirmation' and value == 'change':
                    conn.execute("UPDATE projects SET plan_version=plan_version+1,status='paused' WHERE id=?", (item['project_id'],))
                    conn.execute("UPDATE artifacts SET stale=1,acceptance_status='needs_review' WHERE project_id=?", (item['project_id'],))
                    conn.execute("UPDATE runs SET status='cancelled',generation=generation+1,error='设计已变更，请启动新计划' WHERE id=?", (run['id'],))
                else:
                    for step in steps:
                        if step.get('status') == 'waiting_user':
                            step['status'] = 'completed' if item['kind']=='method_confirmation' and value=='confirm' else 'pending'
                    conn.execute("UPDATE runs SET status='queued',steps=?,generation=generation+1,error=NULL WHERE id=?", (dumps(steps),run['id']))
                    launch = True
            result = self._inbox(conn.execute('SELECT * FROM inbox WHERE id=?', (inbox_id,)).fetchone())
            conn.execute('INSERT INTO commands VALUES(?,?,?,?)', (item['project_id'],command_id,dumps(result),utcnow()))
        if launch:
            self.runner.start(item['run_id'])
        return result

    def create_manuscript(self, project_id: str, content: str, title: str, parent_id: str | None) -> dict[str, Any]:
        self.require_project(project_id)
        deps = [parent_id] if parent_id else []
        impacted: list[str] = []
        if parent_id:
            parent = self.db.one("SELECT id FROM artifacts WHERE id=? AND project_id=?", (parent_id, project_id))
            if not parent: raise KeyError("parent artifact not found")
            with self.db.transaction() as conn:
                # Downstream S7 reviews/audits/evaluations of the superseded draft become stale; earlier drafts themselves stay intact for diffing.
                impacted = self._propagate_staleness(conn, project_id, [parent_id], exclude_kinds={"manuscript"})
        art = self._create_artifact(project_id, "S6", "manuscript", title, content, dependencies=deps, metadata={"origin": "user"})
        if impacted:
            self.db.event(project_id, "artifact.stale_propagated", f"保存新稿件版本 v{art['version']}，标记基于旧稿件的 {len(impacted)} 份审查/评估产物待复核。", {"manuscript_id": art["id"], "impacted_artifact_ids": impacted})
        return art

    def decide_artifact(self, artifact_id: str, value: str, reason: str | None) -> dict[str, Any]:
        row = self.db.one("SELECT * FROM artifacts WHERE id=?", (artifact_id,))
        if not row: raise KeyError("artifact not found")
        with self.db.transaction() as conn:
            conn.execute("UPDATE artifacts SET acceptance_status=? WHERE id=?", (value, artifact_id))
        self.db.event(row["project_id"], "artifact.decision", "Artifact decision recorded", {"artifact_id": artifact_id, "value": value, "reason": reason})
        return self._artifact(self.db.one("SELECT * FROM artifacts WHERE id=?", (artifact_id,)))

    def accepted_export_ok(self, project_id: str) -> tuple[bool, str]:
        arts = self.db.all("SELECT * FROM artifacts WHERE project_id=? AND kind='manuscript' ORDER BY version DESC,created_at DESC", (project_id,))
        if not arts: return False, "no manuscript exists"
        latest = arts[0]
        if latest["acceptance_status"] != "accepted": return False, "manuscript is not accepted"
        if latest["stale"]: return False, "manuscript is stale and requires review"
        from .review import review_gate
        allowed, message = review_gate(self, project_id, latest["id"])
        if not allowed: return False, message
        for dependency_id in loads(latest["dependencies"], []):
            dependency = self.db.one("SELECT stale FROM artifacts WHERE id=? AND project_id=?", (dependency_id, project_id))
            if dependency and dependency["stale"]: return False, "a manuscript dependency is stale"
        bad = self.db.one("SELECT 1 FROM evidence WHERE project_id=? AND status IN ('unverified','contradictory') LIMIT 1", (project_id,))
        if bad: return False, "evidence contains unresolved verification issues"
        return True, "ok"

    @staticmethod
    def _budget_used_micros(conn, project_id: str | None = None) -> int:
        used, uncertain = budget_state(conn, project_id)
        if uncertain:
            raise ValueError("历史调用费用尚未定价或核对，无法执行累计强制预算检查；未派发新请求。")
        return used

    def reserve_budget(self, project_id: str, amount: float, operation_id: str) -> dict[str, Any]:
        project = self.require_project(project_id)
        with self.db.transaction() as conn:
            existing = conn.execute("SELECT * FROM budget_reservations WHERE operation_id=?", (operation_id,)).fetchone()
            if existing: return dict(existing)
            amount_micros = int((Decimal(str(amount)) * 1_000_000).to_integral_value(rounding=ROUND_CEILING))
            used = self._budget_used_micros(conn, project_id)
            budget = int(project["budget_micros"] or 0)
            if budget <= 0 or int(used) + amount_micros > budget:
                raise ValueError("budget is not configured or insufficient")
            rid = new_id("res_")
            conn.execute("INSERT INTO budget_reservations(id,project_id,operation_id,amount_usd,amount_micros,status,created_at) VALUES(?,?,?,?,?,?,?)", (rid, project_id, operation_id, float(Decimal(amount_micros) / Decimal(1_000_000)), amount_micros, "reserved", utcnow()))
            return dict(conn.execute("SELECT * FROM budget_reservations WHERE id=?", (rid,)).fetchone())

    def record_external_operation(self, project_id: str, provider: str, request_fingerprint: str, run_id: str | None = None, request_id: str | None = None, amount: float = 0, *, settings: dict[str, Any] | None = None) -> dict[str, Any]:
        oid = new_id("op_")
        ts = utcnow()
        settings = settings or self._settings()
        mode = effective_budget_mode(settings)
        snap = provider_snapshot(settings)
        price_configured = int(is_configured_price(settings.get("input_price_per_million")) and is_configured_price(settings.get("output_price_per_million")))
        with self.db.transaction() as conn:
            project = conn.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
            if not project: raise KeyError("project not found")
            amount_micros = int((Decimal(str(amount)) * 1_000_000).to_integral_value(rounding=ROUND_CEILING))
            if mode == "enforced":
                used = self._budget_used_micros(conn, project_id)
                if int(project["budget_micros"] or 0) <= 0 or int(used) + amount_micros > int(project["budget_micros"]):
                    raise ValueError("budget is not configured or insufficient")
                global_setting = conn.execute("SELECT value FROM settings WHERE key='budget_limit_usd'").fetchone()
                global_limit = float(loads(global_setting["value"], 0)) if global_setting else 0.0
                if global_limit <= 0:
                    raise ValueError("global budget is not configured")
                if global_limit > 0:
                    global_micros = int((Decimal(str(global_limit)) * 1_000_000).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
                    global_used = self._budget_used_micros(conn)
                    if int(global_used) + amount_micros > global_micros:
                        raise ValueError("user budget is insufficient")
                conn.execute("INSERT INTO budget_reservations(id,project_id,operation_id,amount_usd,amount_micros,status,created_at) VALUES(?,?,?,?,?,?,?)", (new_id("res_"), project_id, oid, float(Decimal(amount_micros) / Decimal(1_000_000)), amount_micros, "reserved", ts))
            conn.execute("INSERT INTO external_operations(id,project_id,run_id,status,provider,request_id,request_fingerprint,created_at,updated_at,provider_id,model,api_protocol,input_price_per_million,output_price_per_million,cached_input_price_per_million,cache_creation_price_per_million,reasoning_effort,timeout_seconds,max_tokens_parameter,price_configured) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (oid, project_id, run_id, "sending", provider, request_id, request_fingerprint, ts, ts, snap["provider_id"], snap["model"], snap["api_protocol"], settings.get("input_price_per_million") if is_configured_price(settings.get("input_price_per_million")) else None, settings.get("output_price_per_million") if is_configured_price(settings.get("output_price_per_million")) else None, settings.get("cached_input_price_per_million"), settings.get("cache_creation_price_per_million"), settings.get("reasoning_effort"), settings.get("timeout_seconds"), settings.get("max_tokens_parameter"), price_configured))
        return dict(self.db.one("SELECT * FROM external_operations WHERE id=?", (oid,)))

    def mark_operation_unknown(self, operation_id: str, error: str = "response unknown") -> dict[str, Any]:
        op = self.db.one("SELECT * FROM external_operations WHERE id=?", (operation_id,))
        if not op: raise KeyError("operation not found")
        with self.db.transaction() as conn:
            conn.execute("UPDATE external_operations SET status='unknown',error=?,updated_at=? WHERE id=?", (error, utcnow(), operation_id))
            if op["run_id"]:
                conn.execute("UPDATE runs SET status='reconciliation',error=? WHERE id=? AND status NOT IN ('completed','failed','cancelled')", (error, op["run_id"]))
                conn.execute("UPDATE projects SET status='reconciliation' WHERE id=?", (op['project_id'],))
        self.db.event(op["project_id"], "operation.unknown", "External operation requires reconciliation", {"operation_id": operation_id})
        return dict(self.db.one("SELECT * FROM external_operations WHERE id=?", (operation_id,)))

    def capabilities(self) -> dict[str, Any]:
        from .integrations import executor, sandbox, skills
        from .domains import domain_catalog
        if self._capability_cache is None or time.monotonic() - self._capability_time > 10:
            try:
                skill_list = [{**item, 'available':True} for item in skills.list_skills()]
            except Exception as exc:
                skill_list = [{'name':'科研 skills','available':False,'reason':str(exc)}]
            self._capability_cache = {'executor':executor.executor_capability(), 'sandbox':sandbox.capability(), 'skills':skill_list, 'domains':domain_catalog(),
                                      'search':{'available':True,'reason':'Crossref / arXiv / OpenAlex / Semantic Scholar / PubMed 适配器可用；实际网络状态以每次请求为准'},
                                      'documents':{'available':True,'reason':'本地文本、表格、PDF 与 DOCX 解析'}}
            self._capability_time = time.monotonic()
        result = dict(self._capability_cache)
        settings = self._settings()
        available = bool(settings.get('has_api_key') and settings.get('model'))
        result['model'] = {'available':available,'reason':'configured' if available else 'no_api_key'}
        from .assurance import independence, reviewer_settings
        reviewer = reviewer_settings(settings)
        result['reviewer'] = {'available': reviewer is not None, 'required': bool(settings.get('reviewer_required')), **independence(settings, reviewer)}
        return result

    def _create_artifact(self, project_id: str, stage: str, kind: str, title: str, content: str, *, evidence_status: str = "unverified", dependencies: list[str] | None = None, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
        prev = self.db.one("SELECT COALESCE(MAX(version),0) n FROM artifacts WHERE project_id=? AND kind=?", (project_id, kind))
        aid, ts = new_id("art_"), utcnow()
        digest = sha256_text(content)
        stored_metadata = dict(metadata or {})
        extension = ".md" if kind == "manuscript" or "report" in kind else ".txt"
        stored_metadata.setdefault("path", f"artifacts/{digest}{extension}")
        self._write_object(project_id, "artifacts", digest, content.encode("utf-8"), extension)
        with self.db.transaction() as conn:
            conn.execute("INSERT INTO artifacts(id,project_id,stage,kind,title,content,version,sha256,evidence_status,acceptance_status,stale,dependencies,created_at,metadata) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (aid, project_id, stage, kind, title, content, int(prev["n"]) + 1, digest, evidence_status, "pending", 0, dumps(dependencies or []), ts, dumps(stored_metadata)))
        self.db.event(project_id, "artifact.created", "Artifact created", {"artifact_id": aid, "kind": kind})
        return self._artifact(self.db.one("SELECT * FROM artifacts WHERE id=?", (aid,)))

    @staticmethod
    def _source(r: Any) -> dict[str, Any]:
        x = dict(r); x["metadata"] = loads(x.get("metadata"), {}); return x
    @staticmethod
    def _artifact(r: Any) -> dict[str, Any]:
        x = dict(r); x["stale"] = bool(x.get("stale")); x["dependencies"] = loads(x.get("dependencies"), []); x["metadata"] = loads(x.get("metadata"), {}); return x
    def _run(self, r: Any) -> dict[str, Any]:
        x = dict(r)
        x['steps'] = loads(x.get('steps'), [])
        unknown = self.db.one("SELECT 1 FROM external_operations WHERE run_id=? AND COALESCE(imported,0)=0 AND status IN ('unknown','sending','billingpending','billing_pending','pending') LIMIT 1", (x['id'],))
        unpriced = None
        for operation in self.db.all("SELECT * FROM external_operations WHERE run_id=? AND COALESCE(imported,0)=0 AND status='known'", (x['id'],)):
            if not operation_priced(operation):
                unpriced = operation
                break
        x['known_cost_usd'] = x['cost_usd']
        x['cost_status'] = 'unknown' if unknown else 'unpriced' if unpriced else 'known'
        if unknown or unpriced:
            x['cost_usd'] = None
        return x
    @staticmethod
    def _inbox(r: Any) -> dict[str, Any]:
        x = dict(r); x["options"] = loads(x.get("options"), []); x["answer"] = loads(x.get("answer"), None); return x
    @staticmethod
    def _decision(r: Any) -> dict[str, Any]: return dict(r)
    @staticmethod
    def _event(r: Any) -> dict[str, Any]:
        x = dict(r); x["data"] = loads(x.get("data"), {}); return x

    def _write_object(self, project_id: str, category: str, digest: str, data: bytes, extension: str) -> None:
        root = self.data_dir / "projects" / project_id
        if root.exists() and root.is_symlink():
            raise ValueError("project storage cannot be a symbolic link")
        directory = root / category
        directory.mkdir(parents=True, exist_ok=True)
        if directory.is_symlink():
            raise ValueError("project storage cannot be a symbolic link")
        target = directory / f"{digest}{extension}"
        fd, temporary_name = tempfile.mkstemp(prefix=f'.{digest}.', suffix='.tmp', dir=directory)
        temporary = Path(temporary_name)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
        parent_fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(parent_fd)
        finally:
            os.close(parent_fd)

    # ----- DAG dependency graph, OA full-text upgrade, and unknown-operation reconciliation ----------
    def _build_dag(self, conn, project_id: str) -> tuple[list[dict[str, Any]], list[dict[str, str]], dict[str, set[str]]]:
        sources = conn.execute("SELECT id,title,kind,read_scope,version,sha256 FROM sources WHERE project_id=? ORDER BY created_at,id", (project_id,)).fetchall()
        artifacts = conn.execute("SELECT id,stage,kind,title,version,stale,dependencies,metadata FROM artifacts WHERE project_id=? ORDER BY created_at,rowid", (project_id,)).fetchall()
        nodes: list[dict[str, Any]] = [
            {"id": s["id"], "node_type": "source", "title": s["title"], "kind": s["kind"], "read_scope": s["read_scope"], "version": s["version"], "stale": False}
            for s in sources
        ]
        known_ids = {s["id"] for s in sources} | {a["id"] for a in artifacts}
        forward: dict[str, set[str]] = {nid: set() for nid in known_ids}
        edges: list[dict[str, str]] = []
        seen_edges: set[tuple[str, str]] = set()

        def add_edge(upstream: str, downstream: str, relation: str = "dependency") -> None:
            if upstream in known_ids and downstream in known_ids and upstream != downstream and (upstream, downstream) not in seen_edges:
                seen_edges.add((upstream, downstream))
                forward.setdefault(upstream, set()).add(downstream)
                edges.append({"from": upstream, "to": downstream, "relation": relation})

        for art in artifacts:
            aid = art["id"]
            nodes.append({
                "id": aid, "node_type": "artifact", "stage": art["stage"], "kind": art["kind"],
                "title": art["title"], "version": art["version"], "stale": bool(art["stale"]),
            })
            for dep in loads(art["dependencies"], []):
                if isinstance(dep, str):
                    add_edge(dep, aid, "dependency")
            meta = loads(art["metadata"], {})
            for inp in meta.get("inputs", []) if isinstance(meta, dict) else []:
                if isinstance(inp, dict) and isinstance(inp.get("source_id"), str):
                    add_edge(inp["source_id"], aid, "execution_input")

        try:
            claims = conn.execute("SELECT artifact_id,dependencies FROM key_claims WHERE project_id=?", (project_id,)).fetchall()
            for claim in claims:
                for ref in loads(claim["dependencies"], []):
                    if isinstance(ref, str):
                        add_edge(ref, claim["artifact_id"], "claim_reference")
        except Exception:
            pass
        return nodes, edges, forward

    def _propagate_staleness(self, conn, project_id: str, root_ids: list[str], *, exclude_kinds: set[str] | None = None) -> list[str]:
        if not root_ids:
            return []
        nodes, _, forward = self._build_dag(conn, project_id)
        art_by_id = {n["id"]: n for n in nodes if n["node_type"] == "artifact"}
        visited: set[str] = set()
        queue = list(root_ids)
        impacted: list[str] = []
        while queue:
            current = queue.pop(0)
            for nxt in sorted(forward.get(current, ())):
                if nxt in visited:
                    continue
                visited.add(nxt)
                queue.append(nxt)
                if nxt in art_by_id and art_by_id[nxt]["kind"] not in (exclude_kinds or set()) and art_by_id[nxt]["kind"] != "execution_attempt":
                    impacted.append(nxt)
        if impacted:
            placeholders = ",".join("?" for _ in impacted)
            conn.execute(f"UPDATE artifacts SET stale=1,acceptance_status='needs_review' WHERE project_id=? AND id IN ({placeholders})", (project_id, *impacted))
        return impacted

    def project_dag(self, project_id: str, preview_change: str | None = None) -> dict[str, Any]:
        self.require_project(project_id)
        with self.db.lock:
            nodes, edges, forward = self._build_dag(self.db.conn, project_id)
        art_ids = [n["id"] for n in nodes if n["node_type"] == "artifact" and n["kind"] != "execution_attempt"]
        impacted: list[str] = []
        if preview_change:
            visited: set[str] = set()
            queue = [preview_change]
            while queue:
                cur = queue.pop(0)
                for nxt in sorted(forward.get(cur, ())):
                    if nxt not in visited:
                        visited.add(nxt)
                        queue.append(nxt)
                        if nxt in art_ids:
                            impacted.append(nxt)
        return {
            "project_id": project_id,
            "nodes": nodes,
            "edges": edges,
            "stale_artifact_count": sum(1 for n in nodes if n["node_type"] == "artifact" and n["stale"]),
            "preview_change": preview_change,
            "impacted_artifact_ids": impacted,
            "unaffected_artifact_ids": [aid for aid in art_ids if aid not in set(impacted)] if preview_change else art_ids,
        }

    def upgrade_source_open_access(self, project_id: str, source_id: str) -> dict[str, Any]:
        from .integrations import literature

        self.require_project(project_id)
        source = self.db.one("SELECT * FROM sources WHERE id=? AND project_id=?", (source_id, project_id))
        if not source:
            raise KeyError("source not found")
        if source["read_scope"] == "full":
            return {"status": "already_full", "source": self._source(source), "message": "该来源已是全文范围。"}
        meta = loads(source["metadata"], {})
        oa_url = literature.resolve_open_access_url(doi=source["doi"], url=source["url"], metadata=meta)
        if not oa_url:
            return {"status": "no_oa_url", "source": self._source(source), "message": "未找到可用的 HTTPS 开放获取 PDF 链接。"}
        try:
            fetched = literature.fetch_open_access_pdf(oa_url)
        except Exception as exc:
            return {"status": "unavailable", "reason": str(exc), "url": oa_url, "source": self._source(source), "message": f"拉取开放获取全文失败：{exc}"}
        if fetched.get("status") != "fetched":
            reason = fetched.get("reason") or "unavailable"
            return {"status": "unavailable", "reason": reason, "url": fetched.get("url") or oa_url, "source": self._source(source), "message": f"开放获取 PDF 不可用：{reason}"}
        extracted = str(fetched.get("content") or "").strip()
        existing_clean = re.sub(r"\s*\[Source identity:.*?\]\s*$", "", str(source["content"] or ""), flags=re.S).strip()
        if fetched.get("read_scope") not in {"full", "excerpt"} or len(extracted) <= len(existing_clean):
            return {"status": "not_upgraded", "reason": "scanned_or_shorter_than_existing", "source": self._source(source), "message": "PDF 为扫描件或可提取文本未超过现有摘要，保留原记录。"}

        pdf_bytes: bytes = fetched["pdf_bytes"]
        pdf_digest = hashlib.sha256(pdf_bytes).hexdigest()
        self._write_object(project_id, "sources", pdf_digest, pdf_bytes, ".pdf")
        identity = f"\n\n[Source identity: title={source['title']}; doi={source['doi'] or ''}; url={source['url'] or ''}]"
        full_content = extracted + identity
        text_digest = sha256_text(full_content)
        clash = self.db.one("SELECT id FROM sources WHERE project_id=? AND sha256=? AND id<>?", (project_id, text_digest, source_id))
        if clash:
            full_content = full_content + f"\n[Upgraded source: {source_id}]"
            text_digest = sha256_text(full_content)
        self._write_object(project_id, "sources", text_digest, full_content.encode("utf-8"), ".txt")
        new_meta = {
            **meta, **(fetched.get("metadata") or {}),
            "open_access_url": oa_url,
            "oa_fetched_url": fetched.get("url") or oa_url,
            "oa_upgraded_at": utcnow(),
            "previous_read_scope": source["read_scope"],
            "previous_sha256": source["sha256"],
            "raw_pdf_path": f"sources/{pdf_digest}.pdf",
            "raw_pdf_sha256": pdf_digest,
            "path": f"sources/{text_digest}.txt",
        }
        new_version = int(source["version"] or 1) + 1
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE sources SET content=?,read_scope=?,sha256=?,version=?,metadata=? WHERE id=? AND project_id=?",
                (full_content, fetched["read_scope"], text_digest, new_version, dumps(new_meta), source_id, project_id),
            )
            impacted = self._propagate_staleness(conn, project_id, [source_id])
        self.db.event(project_id, "source.oa_upgraded", f"已拉取《{source['title']}》开放获取全文（{fetched['read_scope']}，共 {(fetched.get('metadata') or {}).get('page_count', '?')} 页）。",
                      {"source_id": source_id, "read_scope": fetched["read_scope"], "impacted_artifacts": impacted})
        return {"status": "upgraded", "source": self._source(self.db.one("SELECT * FROM sources WHERE id=?", (source_id,))), "impacted_artifact_ids": impacted, "message": "已成功升级为开放获取全文。"}

    def fetch_project_open_access(self, project_id: str, limit: int = 5) -> dict[str, Any]:
        self.require_project(project_id)
        candidates = self.db.all(
            "SELECT id,title FROM sources WHERE project_id=? AND read_scope IN ('abstract','metadata') AND kind LIKE 'literature%' ORDER BY created_at DESC,rowid DESC LIMIT ?",
            (project_id, max(1, min(int(limit), 20))),
        )
        upgraded, skipped, errors = [], [], []
        for row in candidates:
            res = self.upgrade_source_open_access(project_id, row["id"])
            if res["status"] == "upgraded":
                upgraded.append(res["source"])
            elif res["status"] in {"already_full", "no_oa_url", "not_upgraded"}:
                skipped.append({"source_id": row["id"], "title": row["title"], "reason": res.get("reason") or res["status"]})
            else:
                errors.append({"source_id": row["id"], "title": row["title"], "reason": res.get("reason") or "unavailable"})
        return {"upgraded": upgraded, "skipped": skipped, "errors": errors}

    def reconcilable_operations(self, project_id: str | None = None) -> list[dict[str, Any]]:
        if project_id is not None:
            self.require_project(project_id)
        where = "COALESCE(o.imported,0)=0 AND (o.status IN ('unknown','sending','billingpending','billing_pending','pending') OR (o.status='failed' AND o.cost_usd IS NULL))"
        params: list[Any] = []
        if project_id is not None:
            where += " AND o.project_id=?"
            params.append(project_id)
        rows = self.db.all(
            f"SELECT o.*, p.title AS project_title, r.amount_usd AS reserved_usd FROM external_operations o "
            f"LEFT JOIN projects p ON p.id=o.project_id LEFT JOIN budget_reservations r ON r.operation_id=o.id "
            f"WHERE {where} ORDER BY o.created_at DESC, o.rowid DESC",
            tuple(params),
        )
        return [
            {
                "id": r["id"], "project_id": r["project_id"], "project_title": r["project_title"], "run_id": r["run_id"],
                "status": r["status"], "provider_id": r["provider_id"], "model": r["model"], "api_protocol": r["api_protocol"],
                "error": r["error"], "reserved_usd": r["reserved_usd"], "created_at": r["created_at"],
            }
            for r in rows
        ]

    def reconcile_operation(self, operation_id: str, *, resolution: str, note: str, cost_usd: float = 0.0, input_tokens: int = 0, output_tokens: int = 0) -> dict[str, Any]:
        clean_note = (note or "").strip()
        if not clean_note:
            raise ValueError("请填写核对说明（如服务商后台账单或请求日志结论）")
        if resolution not in {"not_billed", "billed"}:
            raise ValueError("resolution must be not_billed or billed")
        ts = utcnow()
        with self._dispatch_lock, self.db.transaction() as conn:
            op = conn.execute("SELECT * FROM external_operations WHERE id=? AND COALESCE(imported,0)=0", (operation_id,)).fetchone()
            if not op:
                raise KeyError("operation not found")
            unresolved = op["status"] in {"unknown", "sending", "billingpending", "billing_pending", "pending"} or (op["status"] == "failed" and op["cost_usd"] is None)
            if not unresolved:
                raise ValueError("该调用已完成结算，无需重复核对")
            prior_result = loads(op["result"], {})
            if not isinstance(prior_result, dict):
                prior_result = {}
            rec_record = {
                "resolution": resolution, "note": clean_note, "at": ts, "source": "user_attested",
                "cost_usd": 0.0 if resolution == "not_billed" else float(cost_usd),
                "input_tokens": int(input_tokens), "output_tokens": int(output_tokens),
            }
            prior_result["reconciliation"] = rec_record
            if resolution == "not_billed":
                conn.execute("UPDATE external_operations SET status='failed',cost_usd=0,updated_at=?,result=? WHERE id=?", (ts, dumps(prior_result), operation_id))
                conn.execute("UPDATE budget_reservations SET status='settled',settled_usd=0,amount_micros=0 WHERE operation_id=?", (operation_id,))
            else:
                settled = float(Decimal(str(cost_usd)))
                micros = int((Decimal(str(cost_usd)) * 1_000_000).to_integral_value(rounding=ROUND_CEILING))
                conn.execute("UPDATE external_operations SET status='known',cost_usd=?,price_configured=1,updated_at=?,result=? WHERE id=?", (settled, ts, dumps(prior_result), operation_id))
                conn.execute("UPDATE budget_reservations SET status='settled',settled_usd=?,amount_micros=? WHERE operation_id=?", (settled, micros, operation_id))
                existing_usage = conn.execute("SELECT id FROM usage_records WHERE operation_id=?", (operation_id,)).fetchone()
                if existing_usage:
                    conn.execute("UPDATE usage_records SET status='user_reconciled',input_tokens=?,output_tokens=?,cost_usd=? WHERE id=?", (int(input_tokens), int(output_tokens), settled, existing_usage["id"]))
                else:
                    conn.execute(
                        "INSERT INTO usage_records(id,project_id,operation_id,status,input_tokens,output_tokens,cost_usd,created_at,data,provider_id,model,api_protocol) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                        (new_id("usage_"), op["project_id"], operation_id, "user_reconciled", int(input_tokens), int(output_tokens), settled, ts, dumps({"price_source": "user_reconciled", "note": clean_note}), op["provider_id"], op["model"], op["api_protocol"]),
                    )
                if op["run_id"] and settled > 0:
                    conn.execute("UPDATE runs SET cost_usd=cost_usd+? WHERE id=?", (settled, op["run_id"]))

            run_unlocked = False
            if op["run_id"]:
                still_open = conn.execute(
                    "SELECT 1 FROM external_operations WHERE run_id=? AND COALESCE(imported,0)=0 AND (status IN ('unknown','sending','billingpending','billing_pending','pending') OR (status='failed' AND cost_usd IS NULL)) LIMIT 1",
                    (op["run_id"],),
                ).fetchone()
                if not still_open:
                    run_row = conn.execute("SELECT status,steps FROM runs WHERE id=?", (op["run_id"],)).fetchone()
                    if run_row:
                        steps = loads(run_row["steps"], [])
                        if steps:
                            steps[0]["reconcile_epoch"] = int(steps[0].get("reconcile_epoch") or 0) + 1
                        if run_row["status"] == "reconciliation":
                            conn.execute("UPDATE runs SET status='paused',steps=?,error='未知调用已人工核对，可恢复或取消运行。' WHERE id=?", (dumps(steps), op["run_id"]))
                            run_unlocked = True
                        elif steps:
                            conn.execute("UPDATE runs SET steps=? WHERE id=?", (dumps(steps), op["run_id"]))
            proj_still_open = conn.execute(
                "SELECT 1 FROM external_operations WHERE project_id=? AND COALESCE(imported,0)=0 AND (status IN ('unknown','sending','billingpending','billing_pending','pending') OR (status='failed' AND cost_usd IS NULL)) LIMIT 1",
                (op["project_id"],),
            ).fetchone()
            if not proj_still_open:
                conn.execute("UPDATE projects SET status='paused',updated_at=? WHERE id=? AND status='reconciliation'", (ts, op["project_id"]))

        self.db.event(op["project_id"], "operation.reconciled", f"外部调用 {operation_id[:12]} 已人工核对（{resolution}）。", {"operation_id": operation_id, "resolution": resolution, "run_unlocked": run_unlocked})
        return {"operation_id": operation_id, "project_id": op["project_id"], "run_id": op["run_id"], "resolution": resolution, "run_unlocked": run_unlocked}
