import hashlib
import io
import json
import threading
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile, ZIP_DEFLATED

import pytest

from server.archive import create_archive, restore_archive
from server.db import Database, dumps, utcnow


@pytest.fixture
def project_store(tmp_path):
    db = Database(tmp_path)
    wf = SimpleNamespace(db=db, data_dir=tmp_path, _dispatch_lock=threading.RLock())
    wf.require_project = lambda pid: dict(db.one("SELECT * FROM projects WHERE id=?", (pid,)))
    now = utcnow()
    db.execute("INSERT INTO projects(id,title,goal,mode,language,status,stage,plan_version,budget_usd,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
               ("prj_original", "合成案例", "核对来源与稿件的恢复", "demo", "zh", "completed", "S7", 1, 0, now, now))
    text = "合成来源：x 的均值为 3.5。"
    digest = hashlib.sha256(text.encode()).hexdigest()
    db.execute("INSERT INTO sources(id,project_id,title,filename,kind,content,read_scope,sha256,version,created_at,metadata) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
               ("src_original", "prj_original", "来源", "input.txt", "txt", text, "full", digest, 1, now, dumps({"file_path": "sources/src_original/input.txt"})))
    path = tmp_path / "projects/prj_original/sources/src_original/input.txt"
    path.parent.mkdir(parents=True)
    path.write_text(text)
    manuscript = "# 合成案例技术说明\n\n仅用于检查恢复。"
    db.execute("INSERT INTO artifacts(id,project_id,stage,kind,title,content,version,sha256,evidence_status,acceptance_status,stale,dependencies,created_at,metadata) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               ("art_original", "prj_original", "S6", "manuscript", "技术说明", manuscript, 1, hashlib.sha256(manuscript.encode()).hexdigest(), "unverified", "draft", 0, dumps(["src_original"]), now, "{}"))
    db.execute("INSERT INTO evidence(id,project_id,source_id,claim,quote,locator,status,created_at) VALUES(?,?,?,?,?,?,?,?)",
               ("ev_original", "prj_original", "src_original", "示例均值", "3.5", "第一行", "quote_found", now))
    db.event("prj_original", "test.fixture", "仅用于备份测试")
    yield wf
    db.close()


def rewrite_archive(data, replacements=None, extra=None):
    replacements = replacements or {}
    buffer = io.BytesIO()
    with ZipFile(io.BytesIO(data)) as src, ZipFile(buffer, "w", ZIP_DEFLATED) as dst:
        for name in src.namelist():
            dst.writestr(name, replacements.get(name, src.read(name)))
        if extra:
            dst.writestr(extra[0], extra[1])
    return buffer.getvalue()


def test_round_trip_preserves_content_relationships_and_original(project_store):
    wf = project_store
    payload = create_archive("prj_original", wf)
    restored = restore_archive(payload, wf)
    pid = restored["id"]
    assert pid != "prj_original"
    assert restored["budget_usd"] == 0
    assert len(wf.db.all("SELECT * FROM projects")) == 2
    source = dict(wf.db.one("SELECT * FROM sources WHERE project_id=?", (pid,)))
    artifact = dict(wf.db.one("SELECT * FROM artifacts WHERE project_id=?", (pid,)))
    evidence = dict(wf.db.one("SELECT * FROM evidence WHERE project_id=?", (pid,)))
    assert source["id"] != "src_original"
    assert json.loads(artifact["dependencies"]) == [source["id"]]
    assert evidence["source_id"] == source["id"]
    source_file = wf.data_dir / "projects" / pid / json.loads(source["metadata"])["file_path"]
    assert source_file.read_text() == source["content"]
    assert wf.require_project("prj_original")["title"] == "合成案例"
    assert artifact["evidence_status"] == "unverified"


def test_archive_never_contains_global_secret_or_settings(project_store):
    wf = project_store
    wf.db.execute("INSERT INTO settings(key,value) VALUES(?,?)", ("private_setting", '"sentinel-private-setting"'))
    (wf.data_dir / "secrets.json").write_text('{"api_key":"sentinel-not-a-real-key"}')
    payload = create_archive("prj_original", wf)
    with ZipFile(io.BytesIO(payload)) as archive:
        combined = b"".join(archive.read(name) for name in archive.namelist())
    assert b"sentinel-not-a-real-key" not in combined
    assert b"sentinel-private-setting" not in combined


def test_tampered_member_rejected_before_project_creation(project_store):
    wf = project_store
    payload = create_archive("prj_original", wf)
    changed = rewrite_archive(payload, {"snapshot.json": b'{}'})
    with pytest.raises(ValueError, match="指纹"):
        restore_archive(changed, wf)
    assert len(wf.db.all("SELECT * FROM projects")) == 1


@pytest.mark.parametrize("name", ["../escape.txt", "/absolute.txt", "files/sources/../../escape", "files/sources\\escape.txt"])
def test_archive_traversal_rejected(project_store, name):
    payload = rewrite_archive(create_archive("prj_original", project_store), extra=(name, "bad"))
    with pytest.raises(ValueError, match="路径"):
        restore_archive(payload, project_store)
    assert len(project_store.db.all("SELECT * FROM projects")) == 1


def test_unknown_schema_rejected_without_overwriting(project_store):
    payload = create_archive("prj_original", project_store)
    with ZipFile(io.BytesIO(payload)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
    manifest["schema"] = 999
    changed = rewrite_archive(payload, {"manifest.json": json.dumps(manifest).encode()})
    with pytest.raises(ValueError, match="版本"):
        restore_archive(changed, project_store)


def test_linked_project_file_cannot_be_archived(project_store):
    path = project_store.data_dir / "projects/prj_original/sources/private-link"
    path.symlink_to(project_store.data_dir / "outside")
    with pytest.raises(ValueError, match="链接"):
        create_archive("prj_original", project_store)


def test_restoring_running_task_preserves_history_without_dispatch(project_store):
    wf = project_store
    wf.db.execute("UPDATE projects SET status='running',stage='S2' WHERE id='prj_original'")
    wf.db.execute("INSERT INTO runs(id,project_id,mode,status,current_stage,plan_version,started_at,cost_usd,steps,command_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  ("run_original", "prj_original", "demo", "running", "S2", 1, utcnow(), 0, "[]", "original-command"))
    restored = restore_archive(create_archive("prj_original", wf), wf)
    run = dict(wf.db.one("SELECT * FROM runs WHERE project_id=?", (restored["id"],)))
    assert restored["status"] == "paused"
    assert run["status"] == "paused"
    assert run["id"] != "run_original"
    assert wf.db.one("SELECT status FROM runs WHERE id='run_original'")["status"] == "running"
