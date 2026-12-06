from __future__ import annotations

import io
import json
import os
import tempfile
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, File, Header, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .db import Database, dumps, loads, utcnow
from .models import ArtifactDecision, EvidenceCreate, InboxAnswer, ManuscriptCreate, OAFetchBatch, OperationReconcile, ProjectCreate, ProjectPatch, RunCommand, RunCreate, SearchCreate, SettingsPatch, TextSourceCreate
from .security import Security
from .workflow import Workflow
from .usage import DEFAULT_SETTINGS, effective_budget_mode, usage_report


DEFAULT_SETTINGS = {**DEFAULT_SETTINGS, "has_api_key": False}


def create_app(data_dir: Path | str | None = None) -> FastAPI:
    root = Path(data_dir or os.environ.get("RESEARCH_AGENT_DATA_DIR", ".research-agent")).expanduser().resolve()
    db, security = Database(root), Security(root)
    wf = Workflow(db, root, security)
    @asynccontextmanager
    async def lifespan(app):
        wf.acquire_dispatcher()
        wf.runner.recover()
        try:
            yield
        finally:
            wf.close()
            if not any(thread.is_alive() for thread in list(wf.runner.threads.values())):
                db.close()

    app = FastAPI(title="Research Agent", version="0.1", lifespan=lifespan)
    app.state.db, app.state.security, app.state.workflow, app.state.data_dir = db, security, wf, root

    @app.middleware("http")
    async def local_host_guard(request: Request, call_next):
        try:
            security.check_host(request)
        except PermissionError as exc:
            return JSONResponse({"detail": str(exc), "code": "forbidden"}, status_code=403)
        return await call_next(request)

    @app.exception_handler(KeyError)
    async def missing(_: Request, exc: KeyError):
        return JSONResponse({"detail": str(exc).strip("'")}, status_code=404)

    @app.exception_handler(ValueError)
    async def invalid(_: Request, exc: ValueError):
        msg = str(exc)
        return JSONResponse({"detail": msg, "code": "conflict" if "version" in msg else "invalid"}, status_code=409 if "version" in msg else 422)

    @app.exception_handler(PermissionError)
    async def forbidden(_: Request, exc: PermissionError):
        return JSONResponse({"detail": str(exc), "code": "forbidden"}, status_code=403)

    @app.get("/api/health")
    def health():
        return {"status": "ok", "version": "0.1"}

    @app.get("/api/bootstrap")
    def bootstrap():
        return {"csrf_token": security.public_token(), "capabilities": wf.capabilities(), "settings": public_settings(db, security)}

    def write_guard(request: Request):
        try:
            security.check_write(request)
        except PermissionError as exc:
            raise exc

    @app.get("/api/projects")
    def projects():
        from .workflow import _public_project
        return [_public_project(dict(row)) for row in db.all("SELECT * FROM projects ORDER BY updated_at DESC,id")]

    @app.post("/api/projects", dependencies=[Depends(write_guard)])
    def create_project(payload: ProjectCreate):
        return wf.create_project(**payload.model_dump())

    @app.post("/api/demo", dependencies=[Depends(write_guard)])
    def create_demo():
        return wf.create_project("演示项目：研究工作流", "体验七阶段工作台；所有演示产物均不能作为真实研究证据。", "demo", "zh", 0)

    @app.get("/api/projects/{project_id}")
    def project_snapshot(project_id: str):
        return wf.project_response(project_id)

    @app.patch("/api/projects/{project_id}", dependencies=[Depends(write_guard)])
    def patch_project(project_id: str, payload: ProjectPatch):
        return wf.patch_project(project_id, payload.model_dump(exclude_none=True))

    @app.post("/api/projects/{project_id}/sources/text", dependencies=[Depends(write_guard)])
    def add_text_source(project_id: str, payload: TextSourceCreate):
        return wf.add_text_source(project_id, **payload.model_dump())

    @app.get("/api/projects/{project_id}/sources")
    def list_sources(project_id: str):
        wf.require_project(project_id)
        return [wf._source(row) for row in db.all("SELECT * FROM sources WHERE project_id=? ORDER BY created_at,id", (project_id,))]

    @app.post("/api/projects/{project_id}/sources", dependencies=[Depends(write_guard)])
    async def add_sources(project_id: str, files: list[UploadFile] = File(...)):
        output = []
        for upload in files:
            try:
                data = await upload.read(50 * 1024 * 1024 + 1)
                if len(data) > 50 * 1024 * 1024:
                    raise ValueError('文件超过 50 MB 限制')
                output.append(wf.add_file_source(project_id, upload.filename or "unnamed", data))
            except ValueError as exc:
                raise HTTPException(422, str(exc))
        return output

    @app.post("/api/projects/{project_id}/search", dependencies=[Depends(write_guard)])
    def search(project_id: str, payload: SearchCreate):
        return wf.search(project_id, payload.query, payload.limit, payload.providers)

    @app.post("/api/projects/{project_id}/sources/fetch-oa", dependencies=[Depends(write_guard)])
    def fetch_project_oa(project_id: str, payload: OAFetchBatch | None = None):
        return wf.fetch_project_open_access(project_id, payload.limit if payload else 5)

    @app.post("/api/projects/{project_id}/sources/{source_id}/fetch-oa", dependencies=[Depends(write_guard)])
    def fetch_source_oa(project_id: str, source_id: str):
        return wf.upgrade_source_open_access(project_id, source_id)

    @app.get("/api/projects/{project_id}/dag")
    def project_dag(project_id: str, preview_change: str | None = None):
        return wf.project_dag(project_id, preview_change)

    @app.post("/api/projects/{project_id}/evidence", dependencies=[Depends(write_guard)])
    def evidence(project_id: str, payload: EvidenceCreate):
        return wf.add_evidence(project_id, **payload.model_dump())

    @app.post("/api/projects/{project_id}/runs", dependencies=[Depends(write_guard)])
    def create_run(project_id: str, payload: RunCreate):
        return wf.create_run(project_id, **payload.model_dump())

    @app.post("/api/runs/{run_id}/command", dependencies=[Depends(write_guard)])
    def run_command(run_id: str, payload: RunCommand):
        return wf.command_run(run_id, payload.action, payload.command_id)

    @app.post("/api/inbox/{inbox_id}/answer", dependencies=[Depends(write_guard)])
    def answer_inbox(inbox_id: str, payload: InboxAnswer):
        return wf.answer_inbox(inbox_id, **payload.model_dump())

    @app.post("/api/projects/{project_id}/manuscript", dependencies=[Depends(write_guard)])
    def manuscript(project_id: str, payload: ManuscriptCreate):
        return wf.create_manuscript(project_id, **payload.model_dump())

    @app.post("/api/artifacts/{artifact_id}/decision", dependencies=[Depends(write_guard)])
    def artifact_decision(artifact_id: str, payload: ArtifactDecision):
        return wf.decide_artifact(artifact_id, payload.value, payload.reason)

    @app.get("/api/projects/{project_id}/export")
    def export_project(project_id: str, format: str = "md", accepted: bool = False):
        project = wf.require_project(project_id)
        if format not in {"md", "docx", "zip"}:
            raise HTTPException(422, "format must be md, docx, or zip")
        if accepted:
            ok, reason = wf.accepted_export_ok(project_id)
            if not ok: raise HTTPException(422, reason)
        arts = [wf._artifact(r) for r in db.all("SELECT * FROM artifacts WHERE project_id=? ORDER BY version,created_at", (project_id,))]
        manuscripts = [x for x in arts if x["kind"] == "manuscript"]
        latest = manuscripts[-1] if manuscripts else None
        label = "CURRENT ACCEPTED" if accepted else "REVIEW DRAFT"
        unresolved = [x for x in arts if x['stale'] or x['evidence_status'] == 'unverified']
        content = f"状态：{label} · 项目模式：{project['mode']}\n\n" + (latest["content"] if latest else f"# {project['title']}\n\n{project['goal']}")
        if not accepted:
            content += '\n\n---\n\n## 待核实与版本说明\n\n此文件为审阅草稿。接受状态与证据支持分别记录；人工检查不自动证明科学有效性。\n\n'
            content += '\n'.join(f"- {x['title']}（版本 {x['version']}）：{'待复核' if x['stale'] else '证据尚未独立核验'}" for x in unresolved)
        if format == "md":
            return Response(content, media_type="text/markdown", headers={"Content-Disposition": f'attachment; filename="project-{project_id}.md"'})
        if format == "docx":
            try:
                from .integrations.documents import render_docx
                return Response(render_docx(content), media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document", headers={"Content-Disposition": f'attachment; filename="project-{project_id}.docx"'})
            except Exception as exc:
                raise HTTPException(422, f"DOCX export unavailable: {exc}")
        from .archive import create_archive
        return Response(create_archive(project_id, wf), media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="project-{project_id}.zip"'})

    @app.post("/api/projects/restore", dependencies=[Depends(write_guard)])
    async def restore(file: UploadFile = File(...)):
        data = await file.read(100 * 1024 * 1024 + 1)
        try:
            from .archive import restore_archive
            return restore_archive(data, wf)
        except ValueError as exc:
            raise HTTPException(422, str(exc))

    @app.get("/api/projects/{project_id}/events")
    def events(project_id: str, after: int = 0, last_event_id: str | None = Header(default=None, alias="Last-Event-ID")):
        wf.require_project(project_id)
        cursor = int(last_event_id or after or 0)
        rows = db.all("SELECT * FROM events WHERE project_id=? AND id>? ORDER BY id", (project_id, cursor))
        def stream():
            for row in rows:
                event = wf._event(row)
                yield f"id: {event['id']}\nevent: {event['type']}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
        return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})

    @app.get("/api/settings")
    def settings(): return public_settings(db, security)

    @app.get("/api/usage")
    def usage(project_id: str | None = None):
        if project_id is not None:
            wf.require_project(project_id)
        return usage_report(db, project_id, root)

    @app.get("/api/operations/reconciliation")
    def list_reconciliation(project_id: str | None = None):
        return {"operations": wf.reconcilable_operations(project_id)}

    @app.post("/api/operations/{operation_id}/reconcile", dependencies=[Depends(write_guard)])
    def reconcile_operation(operation_id: str, payload: OperationReconcile):
        return wf.reconcile_operation(operation_id, **payload.model_dump())

    @app.get("/api/providers")
    def providers():
        try:
            from .integrations.providers import provider_catalog
            catalog = provider_catalog()
        except (ImportError, AttributeError, TypeError):
            catalog = []
        return {"providers": catalog}

    @app.patch("/api/settings", dependencies=[Depends(write_guard)])
    def patch_settings(payload: SettingsPatch):
        with wf._dispatch_lock:
            supplied = set(payload.model_fields_set)
            raw_values = payload.model_dump(exclude_none=False)
            values = {key: raw_values[key] for key in supplied}
            # A null API key is not a secret update; the explicit clear flag
            # remains the only way to clear it.  Nullable cache prices, on the
            # other hand, intentionally accept null to remove a price.
            if values.get("api_key") is None:
                values.pop("api_key", None)
            old_settings = wf._settings()
            old_base = old_settings.get("api_base")
            new_base = values.get("api_base", old_base)
            old_parts = urlsplit(str(old_base)) if old_base else None
            new_parts = urlsplit(str(new_base)) if new_base else old_parts
            old_host = (old_parts.scheme.lower(), old_parts.netloc.lower()) if old_parts else ("", "")
            new_host = (new_parts.scheme.lower(), new_parts.netloc.lower()) if new_parts else old_host
            host_changed = bool(old_host and new_host and old_host != new_host)
            new_key_supplied = "api_key" in supplied and bool(values.get("api_key"))
            if "api_key" in values:
                key = values.pop("api_key")
                if key: security.set_api_key(key)
            if values.pop("clear_api_key", False):
                security.clear_api_key()
            if values.get("reviewer_api_key") is None:
                values.pop("reviewer_api_key", None)
            old_reviewer = urlsplit(str(old_settings.get("reviewer_api_base") or ""))
            new_reviewer = urlsplit(str(values.get("reviewer_api_base", old_settings.get("reviewer_api_base")) or ""))
            reviewer_host_changed = bool(old_reviewer.netloc) and (old_reviewer.scheme.lower(), old_reviewer.netloc.lower()) != (new_reviewer.scheme.lower(), new_reviewer.netloc.lower())
            reviewer_key = values.pop("reviewer_api_key", None)
            if reviewer_key:
                security.set_reviewer_api_key(reviewer_key)
            if values.pop("clear_reviewer_api_key", False) or (reviewer_host_changed and not reviewer_key):
                security.clear_reviewer_api_key()
            if host_changed and not new_key_supplied:
                security.clear_api_key()
                values["paid_calls_enabled"] = False
            for key, value in values.items():
                db.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, dumps(value)))
            return public_settings(db, security)

    @app.get("/api/capabilities")
    def capabilities(): return wf.capabilities()

    from .metrics import install_metrics_routes
    from .review import install_review_routes
    install_metrics_routes(app, wf, write_guard)
    install_review_routes(app, wf, write_guard)
    from .evaluation import install_evaluation_routes
    install_evaluation_routes(app, wf)

    @app.get("/api/domains")
    def domains():
        from .domains import domain_catalog
        return {"domains": domain_catalog()}

    @app.get('/api/projects/{project_id}/artifact-files/{artifact_id}/{filename}')
    def artifact_file(project_id: str, artifact_id: str, filename: str):
        from fastapi.responses import FileResponse
        row = db.one('SELECT metadata FROM artifacts WHERE id=? AND project_id=?', (artifact_id, project_id))
        if not row: raise KeyError('artifact not found')
        info = next((item for item in loads(row['metadata'], {}).get('files', []) if item['name'] == filename), None)
        if not info: raise KeyError('artifact file not found')
        project_root = root / 'projects' / project_id
        path = project_root / info['path']
        if path.is_symlink() or not path.resolve().is_relative_to(project_root.resolve()):
            raise PermissionError('artifact path outside project')
        return FileResponse(path, filename=filename)

    dist = Path(__file__).resolve().parent.parent / 'frontend' / 'dist'
    if dist.is_dir():
        app.mount('/', StaticFiles(directory=dist, html=True), name='frontend')

    return app


def public_settings(db: Database, security: Security) -> dict[str, Any]:
    out = dict(DEFAULT_SETTINGS)
    rows = db.all("SELECT key,value FROM settings")
    for row in rows:
        out[row["key"]] = loads(row["value"], row["value"])
    out["has_api_key"] = security.has_api_key()
    out["has_reviewer_api_key"] = security.has_reviewer_api_key()
    out.pop("reviewer_api_key", None)
    out["_budget_mode_present"] = any(row["key"] == "budget_mode" for row in rows)
    out["budget_mode"] = effective_budget_mode(out)
    out.pop("_budget_mode_present", None)
    out.pop("api_key", None)
    return out


app = create_app()
