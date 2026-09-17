from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Iterable


def utcnow() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def new_id(prefix: str = "") -> str:
    return prefix + uuid.uuid4().hex


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def loads(value: str | None, default: Any = None) -> Any:
    if value is None:
        return default
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return default


class Database:
    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.data_dir / "research_agent.sqlite3"
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=FULL")
        self._init_schema()

    def _init_schema(self) -> None:
        with self.lock:
            self.conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS projects (
                  id TEXT PRIMARY KEY, title TEXT NOT NULL, goal TEXT NOT NULL,
                  mode TEXT NOT NULL CHECK(mode IN ('demo','live')), language TEXT NOT NULL,
                  status TEXT NOT NULL, stage TEXT NOT NULL, plan_version INTEGER NOT NULL,
                  budget_usd REAL NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sources (
                  id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                  title TEXT NOT NULL, filename TEXT, kind TEXT NOT NULL, doi TEXT, url TEXT,
                  content TEXT NOT NULL, read_scope TEXT NOT NULL, sha256 TEXT NOT NULL, version INTEGER NOT NULL,
                  created_at TEXT NOT NULL, metadata TEXT NOT NULL DEFAULT '{}', UNIQUE(project_id, sha256)
                );
                CREATE TABLE IF NOT EXISTS evidence (
                  id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                  source_id TEXT NOT NULL REFERENCES sources(id) ON DELETE CASCADE, claim TEXT NOT NULL,
                  quote TEXT NOT NULL, locator TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS artifacts (
                  id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                  stage TEXT NOT NULL, kind TEXT NOT NULL, title TEXT NOT NULL, content TEXT NOT NULL,
                  version INTEGER NOT NULL, sha256 TEXT NOT NULL, evidence_status TEXT NOT NULL,
                  acceptance_status TEXT NOT NULL, stale INTEGER NOT NULL DEFAULT 0,
                  dependencies TEXT NOT NULL DEFAULT '[]', created_at TEXT NOT NULL, metadata TEXT NOT NULL DEFAULT '{}'
                );
                CREATE TABLE IF NOT EXISTS runs (
                  id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                  mode TEXT NOT NULL, status TEXT NOT NULL, current_stage TEXT NOT NULL,
                  plan_version INTEGER NOT NULL, started_at TEXT, finished_at TEXT, error TEXT,
                  cost_usd REAL NOT NULL DEFAULT 0, steps TEXT NOT NULL DEFAULT '[]', command_id TEXT NOT NULL,
                  UNIQUE(project_id, command_id)
                );
                CREATE TABLE IF NOT EXISTS inbox (
                  id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                  run_id TEXT, plan_version INTEGER NOT NULL, title TEXT NOT NULL, question TEXT NOT NULL,
                  kind TEXT NOT NULL, status TEXT NOT NULL, options TEXT NOT NULL DEFAULT '[]',
                  created_at TEXT NOT NULL, answer TEXT
                );
                CREATE TABLE IF NOT EXISTS decisions (
                  id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                  plan_version INTEGER NOT NULL, source TEXT NOT NULL, question TEXT NOT NULL,
                  answer TEXT NOT NULL, reason TEXT, created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS events (
                  id INTEGER PRIMARY KEY AUTOINCREMENT, project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                  type TEXT NOT NULL, message TEXT NOT NULL, created_at TEXT NOT NULL, data TEXT NOT NULL DEFAULT '{}'
                );
                CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS schema_migrations (name TEXT PRIMARY KEY, applied_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS commands (
                  project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                  command_id TEXT NOT NULL, result TEXT NOT NULL, created_at TEXT NOT NULL,
                  PRIMARY KEY(project_id, command_id)
                );
                CREATE TABLE IF NOT EXISTS external_operations (
                  id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                  run_id TEXT, status TEXT NOT NULL, provider TEXT NOT NULL, request_id TEXT,
                  request_fingerprint TEXT NOT NULL, cost_usd REAL, error TEXT, created_at TEXT NOT NULL,
                  updated_at TEXT NOT NULL, result TEXT NOT NULL DEFAULT '{}',
                  provider_id TEXT NOT NULL DEFAULT 'custom', model TEXT, api_protocol TEXT,
                  input_price_per_million REAL, output_price_per_million REAL,
                  cached_input_price_per_million REAL, cache_creation_price_per_million REAL,
                  reasoning_effort TEXT, timeout_seconds INTEGER, max_tokens_parameter TEXT,
                  price_configured INTEGER NOT NULL DEFAULT 0, imported INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS budget_reservations (
                  id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                  operation_id TEXT NOT NULL UNIQUE, amount_usd REAL NOT NULL, amount_micros INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL,
                  created_at TEXT NOT NULL, settled_usd REAL
                );
                CREATE TABLE IF NOT EXISTS usage_records (
                  id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                  operation_id TEXT, status TEXT NOT NULL, input_tokens INTEGER, output_tokens INTEGER,
                  cost_usd REAL, created_at TEXT NOT NULL, data TEXT NOT NULL DEFAULT '{}',
                  cached_input_tokens INTEGER, cache_creation_tokens INTEGER, reasoning_tokens INTEGER,
                  provider_id TEXT, model TEXT, api_protocol TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_sources_project ON sources(project_id);
                CREATE INDEX IF NOT EXISTS idx_artifacts_project ON artifacts(project_id);
                CREATE INDEX IF NOT EXISTS idx_events_project ON events(project_id,id);
                """
            )
            # Integer micro-dollar columns are the authoritative representation for new accounting.
            for table, column in (("projects", "budget_micros"), ("budget_reservations", "amount_micros"), ("runs", "generation"),
                                  ("external_operations", "provider_id"), ("external_operations", "model"),
                                  ("external_operations", "api_protocol"), ("external_operations", "input_price_per_million"),
                                  ("external_operations", "output_price_per_million"), ("external_operations", "cached_input_price_per_million"),
                                  ("external_operations", "cache_creation_price_per_million"), ("external_operations", "reasoning_effort"),
                                  ("external_operations", "timeout_seconds"), ("external_operations", "max_tokens_parameter"),
                                  ("external_operations", "price_configured"), ("external_operations", "imported"), ("usage_records", "cached_input_tokens"),
                                  ("usage_records", "cache_creation_tokens"),
                                  ("usage_records", "reasoning_tokens"), ("usage_records", "provider_id"),
                                  ("usage_records", "model"), ("usage_records", "api_protocol")):
                try:
                    if column in {"provider_id", "model", "api_protocol", "reasoning_effort", "max_tokens_parameter"}:
                        definition = "TEXT" + (" NOT NULL DEFAULT 'custom'" if column == "provider_id" else "")
                    elif column in {"price_configured", "imported"}:
                        definition = "INTEGER NOT NULL DEFAULT 0"
                    else:
                        definition = "INTEGER NOT NULL DEFAULT 0" if column in {"budget_micros", "amount_micros", "generation"} else "REAL"
                    self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
                except sqlite3.OperationalError:
                    pass
            self.conn.execute("CREATE INDEX IF NOT EXISTS idx_external_operations_created ON external_operations(created_at,id)")
            self.conn.execute("CREATE INDEX IF NOT EXISTS idx_external_operations_project ON external_operations(project_id,created_at)")
            # Older databases stored dollar amounts as REAL only. Backfill once
            # (including databases that received the columns from an earlier
            # startup) and never replace a nonzero authoritative value.
            if not self.conn.execute("SELECT 1 FROM schema_migrations WHERE name='microdollars-v2'").fetchone():
                for row in self.conn.execute("SELECT id,budget_usd,budget_micros FROM projects WHERE COALESCE(budget_micros,0)=0 AND COALESCE(budget_usd,0)>0").fetchall():
                    micros = int((Decimal(str(row["budget_usd"])) * 1_000_000).to_integral_value(rounding=ROUND_HALF_UP))
                    self.conn.execute("UPDATE projects SET budget_micros=? WHERE id=? AND COALESCE(budget_micros,0)=0", (micros, row["id"]))
                for row in self.conn.execute("SELECT id,amount_usd,amount_micros,status,settled_usd FROM budget_reservations WHERE COALESCE(amount_micros,0)=0 AND COALESCE(amount_usd,0)>0").fetchall():
                    source = row["settled_usd"] if row["status"] == "settled" and row["settled_usd"] is not None else row["amount_usd"]
                    micros = int((Decimal(str(source)) * 1_000_000).to_integral_value(rounding=ROUND_CEILING))
                    self.conn.execute("UPDATE budget_reservations SET amount_micros=? WHERE id=? AND COALESCE(amount_micros,0)=0", (micros, row["id"]))
                self.conn.execute("INSERT INTO schema_migrations(name,applied_at) VALUES('microdollars-v2',?)", (utcnow(),))

    def close(self) -> None:
        with self.lock:
            self.conn.close()

    def execute(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        with self.lock:
            return self.conn.execute(sql, tuple(params))

    def one(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Row | None:
        with self.lock:
            return self.conn.execute(sql, tuple(params)).fetchone()

    def all(self, sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
        with self.lock:
            return self.conn.execute(sql, tuple(params)).fetchall()

    def transaction(self):
        return _Transaction(self)

    def event(self, project_id: str, typ: str, message: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
        ts = utcnow()
        with self.transaction():
            cur = self.conn.execute("INSERT INTO events(project_id,type,message,created_at,data) VALUES(?,?,?,?,?)", (project_id, typ, message, ts, dumps(data or {})))
            event_id = cur.lastrowid
        return {"id": event_id, "project_id": project_id, "type": typ, "message": message, "created_at": ts, "data": data or {}}

    @staticmethod
    def row(row: sqlite3.Row | None) -> dict[str, Any] | None:
        return dict(row) if row else None


class _Transaction:
    def __init__(self, db: Database):
        self.db = db

    def __enter__(self):
        self.db.lock.acquire()
        self.savepoint = new_id('sp_') if self.db.conn.in_transaction else None
        try:
            self.db.conn.execute(f'SAVEPOINT {self.savepoint}' if self.savepoint else "BEGIN IMMEDIATE")
        except Exception:
            self.db.lock.release()
            raise
        return self.db.conn

    def __exit__(self, typ, value, tb):
        try:
            if self.savepoint:
                if typ:
                    self.db.conn.execute(f'ROLLBACK TO {self.savepoint}')
                self.db.conn.execute(f'RELEASE {self.savepoint}')
            else:
                self.db.conn.execute("ROLLBACK" if typ else "COMMIT")
        finally:
            self.db.lock.release()
        return False
