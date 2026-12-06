"""Versioned, integrity-checked local project archives.

An archive is data, never an instruction or a request to resume work. Restores
create a new project, preserve history, and leave active operations paused or
awaiting reconciliation. Credentials and global settings are never included.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import stat
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from .db import dumps, new_id, utcnow

SCHEMA_VERSION = 1
MAX_ARCHIVE_BYTES = 100 * 1024 * 1024
MAX_EXPANDED_BYTES = 200 * 1024 * 1024
MAX_MEMBERS = 5000
PROJECT_DIRS = {"sources", "artifacts", "skill_snapshots"}
TABLE_ORDER = (
    "sources", "artifacts", "runs", "inbox", "decisions", "evidence",
    "events", "external_operations", "budget_reservations", "usage_records",
    "commands", "claims", "review_issues", "analysis_contracts", "attempts",
    "plans", "time_entries", "time_entry_revisions", "key_claims", "claim_checks",
    "semantic_prechecks", "coverage_checks", "revision_issues", "issue_checks", "research_memory",
)
JSON_COLUMNS = {"metadata", "dependencies", "steps", "options", "answer", "data", "result"}
ACTIVE_STATES = {"queued", "running", "stopping", "stop_unconfirmed"}


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _encode(value: Any) -> bytes:
    return dumps(value).encode("utf-8")


def _safe_name(name: str) -> PurePosixPath:
    path = PurePosixPath(name)
    if not name or "\\" in name or "\x00" in name or path.is_absolute():
        raise ValueError("备份包含不安全路径")
    if any(part in {"", ".", ".."} or ":" in part for part in name.split("/")):
        raise ValueError("备份包含不安全路径")
    return path


def _tables(db: Any) -> dict[str, list[str]]:
    existing = {row["name"] for row in db.all("SELECT name FROM sqlite_master WHERE type='table'")}
    result = {}
    for table in TABLE_ORDER:
        if table in existing:
            columns = [row["name"] for row in db.all(f'PRAGMA table_info("{table}")')]
            if "project_id" in columns:
                result[table] = columns
    return result


def _regular_files(root: Path):
    if not root.exists():
        return
    if root.is_symlink():
        raise ValueError("项目目录不能是符号链接")
    for child in sorted(root.iterdir()):
        mode = child.lstat().st_mode
        if stat.S_ISLNK(mode) or not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
            raise ValueError("项目包含链接或特殊文件，不能归档")
        if child.is_dir():
            yield from _regular_files(child)
        else:
            if child.stat().st_nlink != 1:
                raise ValueError("项目包含硬链接，不能归档")
            yield child


def create_archive(project_id: str, wf: Any) -> bytes:
    """Capture committed project rows and committed files under one write lock."""
    members: dict[str, bytes] = {}
    with wf._dispatch_lock, wf.db.transaction() as conn:
        project_row = conn.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
        if project_row is None:
            raise KeyError("project not found")
        tables = _tables(wf.db)
        snapshot = {
            "project": dict(project_row),
            "tables": {table: [dict(row) for row in conn.execute(
                f'SELECT * FROM "{table}" WHERE project_id=?', (project_id,)
            ).fetchall()] for table in tables},
        }
        members["snapshot.json"] = _encode(snapshot)
        project_root = Path(wf.data_dir) / "projects" / project_id
        if project_root.is_symlink():
            raise ValueError("项目目录不能是符号链接")
        total = len(members["snapshot.json"])
        for directory in sorted(PROJECT_DIRS):
            for path in _regular_files(project_root / directory):
                relative = path.relative_to(project_root).as_posix()
                _safe_name(relative)
                if path.stat().st_size + total > MAX_EXPANDED_BYTES:
                    raise ValueError("项目超过首版自包含备份大小限制（200 MB）")
                data = path.read_bytes()
                total += len(data)
                members[f"files/{relative}"] = data
                if len(members) >= MAX_MEMBERS:
                    raise ValueError("项目文件数超过首版备份限制")
        manifest = {
            "schema": SCHEMA_VERSION,
            "application_version": "0.1.0",
            "kind": "self-contained",
            "created_at": utcnow(),
            "project_id": project_id,
            "mode": project_row["mode"],
            "contains_credentials": False,
            "resume_policy": "never automatically dispatch restored operations",
            "tables": tables,
            "files": {name: {"sha256": _digest(data), "bytes": len(data)} for name, data in members.items()},
        }
    buffer = io.BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", _encode(manifest))
        for name, data in members.items():
            archive.writestr(name, data)
    payload = buffer.getvalue()
    if len(payload) > MAX_ARCHIVE_BYTES:
        raise ValueError("备份压缩包超过 100 MB 限制")
    return payload


def _read_archive(data: bytes) -> tuple[dict, dict, dict[str, bytes]]:
    if not data or len(data) > MAX_ARCHIVE_BYTES:
        raise ValueError("备份为空或超过 100 MB 限制")
    try:
        with ZipFile(io.BytesIO(data)) as archive:
            infos = archive.infolist()
            if len(infos) > MAX_MEMBERS:
                raise ValueError("备份文件数量超限")
            names: set[str] = set()
            total = 0
            for info in infos:
                path = _safe_name(info.filename)
                file_type = stat.S_IFMT(info.external_attr >> 16)
                if info.is_dir() or file_type not in {0, stat.S_IFREG} or info.flag_bits & 1:
                    raise ValueError("备份包含目录、链接、特殊文件或加密条目")
                if info.filename in names:
                    raise ValueError("备份包含重复文件名")
                if path.parts[0] not in {"manifest.json", "snapshot.json", "files"}:
                    raise ValueError("备份包含未知文件")
                if path.parts[0] == "files" and (len(path.parts) < 3 or path.parts[1] not in PROJECT_DIRS):
                    raise ValueError("备份文件不属于允许的项目目录")
                names.add(info.filename)
                total += info.file_size
                if total > MAX_EXPANDED_BYTES:
                    raise ValueError("备份解压大小超过 200 MB 限制")
                if info.file_size > 1024 * 1024 and info.file_size > max(info.compress_size, 1) * 300:
                    raise ValueError("备份压缩比异常")
            if not {"manifest.json", "snapshot.json"}.issubset(names):
                raise ValueError("备份缺少清单或项目快照")
            manifest = json.loads(archive.read("manifest.json"))
            if not isinstance(manifest, dict) or manifest.get("schema") != SCHEMA_VERSION:
                raise ValueError("备份版本不支持，未修改现有项目")
            if manifest.get("contains_credentials") is not False or manifest.get("kind") != "self-contained":
                raise ValueError("备份类型不支持")
            expected = manifest.get("files")
            if not isinstance(expected, dict) or set(expected) != names - {"manifest.json"}:
                raise ValueError("备份文件与清单不一致")
            members = {}
            for name, entry in expected.items():
                if not isinstance(entry, dict):
                    raise ValueError("备份指纹记录无效")
                value = archive.read(name)
                if entry.get("bytes") != len(value) or entry.get("sha256") != _digest(value):
                    raise ValueError("备份内容指纹不匹配")
                members[name] = value
            snapshot = json.loads(members.pop("snapshot.json"))
            if not isinstance(snapshot, dict) or not isinstance(snapshot.get("project"), dict) or not isinstance(snapshot.get("tables"), dict):
                raise ValueError("项目快照结构错误")
            return manifest, snapshot, members
    except (BadZipFile, UnicodeDecodeError, json.JSONDecodeError, KeyError, RuntimeError) as exc:
        raise ValueError("备份损坏或无法读取") from exc


def _remap(value: Any, mapping: dict[str, str]) -> Any:
    if isinstance(value, str):
        if any(value.startswith(directory + "/") for directory in PROJECT_DIRS):
            return "/".join(mapping.get(part, part) for part in value.split("/"))
        return mapping.get(value, value)
    if isinstance(value, list):
        return [_remap(item, mapping) for item in value]
    if isinstance(value, dict):
        return {key: _remap(item, mapping) for key, item in value.items()}
    return value


def restore_archive(data: bytes, wf: Any) -> dict:
    """Restore into a new ID only after validating every archive member."""
    manifest, snapshot, files = _read_archive(data)
    original = snapshot["project"]
    old_id = original.get("id")
    if not isinstance(old_id, str) or manifest.get("project_id") != old_id:
        raise ValueError("项目标识与清单不一致")
    if original.get("mode") not in {"demo", "live"} or original.get("language") not in {"zh", "en"}:
        raise ValueError("备份项目模式或语言无效")
    if original.get("stage") not in {f"S{i}" for i in range(1, 8)}:
        raise ValueError("备份项目阶段无效")
    if not isinstance(original.get("plan_version"), int) or original["plan_version"] < 1:
        raise ValueError("备份计划版本无效")
    current_tables = _tables(wf.db)
    rows_by_table = snapshot["tables"]
    if not set(rows_by_table).issubset(current_tables):
        raise ValueError("备份包含当前版本不支持的数据表")
    pid = new_id("prj_")
    mapping = {old_id: pid}
    all_ids: set[str] = {old_id}
    for table, rows in rows_by_table.items():
        if not isinstance(rows, list) or len(rows) > 100000:
            raise ValueError("备份记录数量或结构无效")
        for row in rows:
            if not isinstance(row, dict) or row.get("project_id") != old_id:
                raise ValueError("备份包含其他项目记录")
            if not set(row).issubset(current_tables[table]):
                raise ValueError("备份数据字段与当前版本不兼容")
            if table in {"sources", "artifacts"}:
                if not isinstance(row.get("content"), str) or _digest(row["content"].encode()) != row.get("sha256"):
                    raise ValueError("来源或产物内容指纹不匹配")
            value = row.get("id")
            if table != "events" and isinstance(value, str):
                if value in all_ids:
                    raise ValueError("备份含重复记录标识")
                all_ids.add(value)
                mapping[value] = new_id(value.split("_", 1)[0] + "_")
    # Reject dangling typed relationships before writing files or database rows.
    for table, rows in rows_by_table.items():
        for row in rows:
            for field in {"source_id", "run_id", "operation_id", "entry_id", "claim_id", "artifact_id"}:
                if row.get(field) and row[field] not in mapping:
                    raise ValueError("备份存在缺失的记录关系")
            if table == "artifacts":
                try:
                    dependencies = json.loads(row.get("dependencies", "[]"))
                except (TypeError, ValueError) as exc:
                    raise ValueError("产物依赖结构无效") from exc
                if not isinstance(dependencies, list) or any(dep not in mapping for dep in dependencies):
                    raise ValueError("备份产物依赖缺失")
    stage_root = Path(tempfile.mkdtemp(prefix=".restore-", dir=wf.data_dir))
    destination = Path(wf.data_dir) / "projects" / pid
    try:
        for name, content in files.items():
            relative = PurePosixPath(name).relative_to("files")
            new_parts = [mapping.get(part, part) for part in relative.parts]
            target = stage_root.joinpath(*new_parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
        (stage_root / "restore-provenance.json").write_text(dumps({"original_project_id": old_id, "id_map": mapping, "created_at": utcnow()}), encoding="utf-8")
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.parent.is_symlink():
            raise ValueError("项目存储目录不能是符号链接")
        with wf._dispatch_lock, wf.db.transaction() as conn:
            project_columns = {row["name"] for row in conn.execute('PRAGMA table_info("projects")')}
            if not set(original).issubset(project_columns):
                raise ValueError("项目结构与当前版本不兼容")
            project = dict(original)
            project.update(id=pid, title=str(original.get("title", "恢复项目")) + "（恢复副本）", budget_usd=0, updated_at=utcnow())
            if "budget_micros" in project:
                project["budget_micros"] = 0
            if project.get("status") in ACTIVE_STATES:
                project["status"] = "paused"
            _insert(conn, "projects", project)
            for table in TABLE_ORDER:
                for old_row in rows_by_table.get(table, []):
                    row = _remap(dict(old_row), mapping)
                    if table == "events":
                        row.pop("id", None)
                    for key in JSON_COLUMNS.intersection(row):
                        if row[key] is not None:
                            try:
                                parsed = json.loads(row[key])
                            except (TypeError, ValueError):
                                # A decision answer may be ordinary user text.
                                if key != "answer":
                                    raise ValueError(f"备份 {table}.{key} JSON 无效")
                            else:
                                row[key] = dumps(_remap(parsed, mapping))
                    if table == "runs" and row.get("status") in ACTIVE_STATES:
                        row.update(status="paused", error="由备份恢复；尚未恢复任何执行。")
                    if table == "external_operations" and row.get("status") in {"sending", "sent", "pending", "running"}:
                        row["status"] = "unknown"
                    if table == "external_operations":
                        # Restored audit history did not issue a new provider
                        # request and must not count toward current usage or
                        # budget.  The marker is migrated for old archives by
                        # the current database schema.
                        row["imported"] = 1
                    _insert(conn, table, row)
            os.replace(stage_root, destination)
            parent_fd = os.open(destination.parent, os.O_RDONLY)
            try:
                os.fsync(parent_fd)
            finally:
                os.close(parent_fd)
        wf.db.event(pid, "project.restored", "已恢复为新项目；尚未自动恢复执行，预算需要重新设置。", {"original_project_id": old_id})
        result = wf.require_project(pid)
        from .workflow import _public_project
        return _public_project(result)
    except Exception:
        # New UUID only: never touches any pre-existing user project.
        if not wf.db.one("SELECT id FROM projects WHERE id=?", (pid,)) and destination.exists():
            shutil.rmtree(destination)
        raise
    finally:
        if stage_root.exists():
            shutil.rmtree(stage_root)


def _insert(conn: Any, table: str, row: dict) -> None:
    columns = list(row)
    names = ",".join(f'"{name}"' for name in columns)
    placeholders = ",".join("?" for _ in columns)
    conn.execute(f'INSERT INTO "{table}" ({names}) VALUES ({placeholders})', tuple(row[name] for name in columns))
