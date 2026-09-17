"""User-attested research effort records with append-only edit history."""
from typing import Literal

from fastapi import Depends
from pydantic import BaseModel, Field

from .db import dumps, new_id, utcnow


class EffortCreate(BaseModel):
    task_label: str = Field(min_length=1, max_length=300)
    stage: Literal["S1", "S2", "S3", "S4", "S5", "S6", "S7"] = "S1"
    method: Literal["platform", "current"] = "platform"
    activity: Literal["prepare", "work", "review", "correct", "maintenance"] = "work"
    seconds: int = Field(ge=1, le=86400)
    notes: str = Field(default="", max_length=2000)
    paired_group: str = Field(default="", max_length=100)


class EffortPatch(BaseModel):
    seconds: int = Field(ge=1, le=86400)
    reason: str = Field(min_length=1, max_length=1000)
    expected_revision: int = Field(ge=1)


def install_metrics_routes(app, wf, write_guard):
    db = wf.db
    with db.lock:
        db.conn.executescript("""
            CREATE TABLE IF NOT EXISTS time_entries (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                task_label TEXT NOT NULL, stage TEXT NOT NULL, method TEXT NOT NULL,
                activity TEXT NOT NULL, seconds INTEGER NOT NULL CHECK(seconds > 0),
                notes TEXT NOT NULL, paired_group TEXT NOT NULL,
                revision INTEGER NOT NULL DEFAULT 1,
                source TEXT NOT NULL DEFAULT 'user_attested',
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS time_entry_revisions (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                entry_id TEXT NOT NULL REFERENCES time_entries(id) ON DELETE CASCADE,
                revision INTEGER NOT NULL, old_seconds INTEGER, new_seconds INTEGER NOT NULL,
                reason TEXT NOT NULL, created_at TEXT NOT NULL,
                UNIQUE(entry_id, revision)
            );
        """)

    @app.get("/api/projects/{project_id}/time-entries")
    def entries(project_id: str):
        wf.require_project(project_id)
        rows = [dict(row) for row in db.all(
            "SELECT * FROM time_entries WHERE project_id=? ORDER BY created_at DESC,id", (project_id,)
        )]
        total = sum(row["seconds"] for row in rows)
        return {
            "entries": rows,
            "total_seconds": total,
            "by_activity": {activity: sum(row["seconds"] for row in rows if row["activity"] == activity)
                            for activity in ("prepare", "work", "review", "correct", "maintenance")},
            "measurement_status": "user_attested",
            "efficiency_conclusion": "not_evaluated",
        }

    @app.post("/api/projects/{project_id}/time-entries", dependencies=[Depends(write_guard)])
    def create_entry(project_id: str, payload: EffortCreate):
        wf.require_project(project_id)
        values = payload.model_dump()
        if not values["task_label"].strip():
            raise ValueError("请填写任务名称")
        entry_id, now = new_id("time_"), utcnow()
        with db.transaction() as conn:
            conn.execute("""INSERT INTO time_entries
                (id,project_id,task_label,stage,method,activity,seconds,notes,paired_group,revision,source,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,1,'user_attested',?,?)""",
                (entry_id, project_id, values["task_label"], values["stage"], values["method"], values["activity"],
                 values["seconds"], values["notes"], values["paired_group"], now, now))
            conn.execute("""INSERT INTO time_entry_revisions
                (id,project_id,entry_id,revision,old_seconds,new_seconds,reason,created_at)
                VALUES(?,?,?,1,NULL,?,'首次人工登记',?)""",
                (new_id("timerev_"), project_id, entry_id, values["seconds"], now))
        db.event(project_id, "effort.recorded", "已记录人工用时。", {"entry_id": entry_id})
        return dict(db.one("SELECT * FROM time_entries WHERE id=?", (entry_id,)))

    @app.patch("/api/time-entries/{entry_id}", dependencies=[Depends(write_guard)])
    def edit_entry(entry_id: str, payload: EffortPatch):
        if not payload.reason.strip():
            raise ValueError("修改用时需要填写原因")
        with db.transaction() as conn:
            row = conn.execute("SELECT * FROM time_entries WHERE id=?", (entry_id,)).fetchone()
            if not row:
                raise KeyError("time entry not found")
            if row["revision"] != payload.expected_revision:
                raise ValueError("time entry version conflict")
            now, revision = utcnow(), row["revision"] + 1
            conn.execute("INSERT INTO time_entry_revisions(id,project_id,entry_id,revision,old_seconds,new_seconds,reason,created_at) VALUES(?,?,?,?,?,?,?,?)",
                         (new_id("timerev_"), row["project_id"], entry_id, revision, row["seconds"], payload.seconds, payload.reason, now))
            conn.execute("UPDATE time_entries SET seconds=?,revision=?,updated_at=? WHERE id=?", (payload.seconds, revision, now, entry_id))
        db.event(row["project_id"], "effort.revised", "人工用时已修订，保留原值与原因。", {"entry_id": entry_id, "revision": revision})
        return dict(db.one("SELECT * FROM time_entries WHERE id=?", (entry_id,)))

    @app.get("/api/time-entries/{entry_id}/history")
    def history(entry_id: str):
        if not db.one("SELECT id FROM time_entries WHERE id=?", (entry_id,)):
            raise KeyError("time entry not found")
        return [dict(row) for row in db.all("SELECT * FROM time_entry_revisions WHERE entry_id=? ORDER BY revision", (entry_id,))]
