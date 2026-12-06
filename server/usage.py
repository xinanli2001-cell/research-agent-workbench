"""Usage, pricing, and settings helpers for local model operations.

This module deliberately treats a missing price or provider usage as unknown.  A
zero input/output price is the legacy UI representation for "not configured";
it is therefore never used to make an unpriced call look free.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_CEILING
from pathlib import Path
from typing import Any

from .db import loads, utcnow


DEFAULT_SETTINGS: dict[str, Any] = {
    "api_base": "https://api.openai.com/v1",
    "provider_id": "custom",
    "api_protocol": "auto",
    "model": "",
    "input_price_per_million": 0,
    "output_price_per_million": 0,
    "cached_input_price_per_million": None,
    "cache_creation_price_per_million": None,
    "reasoning_effort": "default",
    "timeout_seconds": 180,
    "max_tokens_parameter": "auto",
    "max_output_tokens": 8192,
    "budget_limit_usd": 0,
    "budget_mode": "monitor",
    "paid_calls_enabled": False,
    "execution_timeout_seconds": 600,
    "max_code_attempts": 4,
    "reviewer_enabled": False,
    "reviewer_required": False,
    "reviewer_provider_id": "custom",
    "reviewer_api_base": "",
    "reviewer_api_protocol": "auto",
    "reviewer_model": "",
    "reviewer_reasoning_effort": "high",
    "reviewer_input_price_per_million": None,
    "reviewer_output_price_per_million": None,
    "experiment_audit_enabled": True,
    "result_claim_gate_enabled": True,
    "novelty_check_enabled": True,
    "manuscript_audit_enabled": True,
    "kill_argument_enabled": True,
    "max_review_rounds": 2,
    "oa_fulltext_enabled": True,
}


def effective_budget_mode(settings: dict[str, Any]) -> str:
    """Resolve old databases without silently removing their old limits."""
    mode = settings.get("budget_mode") if settings.get("_budget_mode_present", True) else None
    if mode in {"monitor", "enforced"}:
        return mode
    positive = any(_positive(settings.get(key)) for key in ("budget_limit_usd", "input_price_per_million", "output_price_per_million"))
    return "enforced" if positive else "monitor"


def _positive(value: Any) -> bool:
    try:
        return float(value or 0) > 0
    except (TypeError, ValueError):
        return False


def is_configured_price(value: Any) -> bool:
    """Input/output 0 means unconfigured; nullable cache prices may be 0."""
    try:
        return value is not None and float(value) > 0
    except (TypeError, ValueError):
        return False


def setting_snapshot(settings: dict[str, Any]) -> dict[str, Any]:
    keys = ("provider_id", "model", "api_base", "api_protocol", "reasoning_effort", "timeout_seconds",
            "max_tokens_parameter", "max_output_tokens", "input_price_per_million", "output_price_per_million",
            "cached_input_price_per_million", "cache_creation_price_per_million", "budget_mode")
    return {key: settings.get(key) for key in keys}


def protocol_for(settings: dict[str, Any]) -> str:
    try:
        from .integrations.providers import resolve_protocol
        value = resolve_protocol(settings)
        if isinstance(value, str):
            return value
        if isinstance(value, dict):
            candidate = value.get("api_protocol") or value.get("protocol")
            if isinstance(candidate, str):
                return candidate
    except (ImportError, AttributeError, TypeError, ValueError):
        pass
    requested = settings.get("api_protocol", "auto")
    if requested != "auto":
        return requested
    provider = str(settings.get("provider_id") or "custom").lower()
    if provider in {"anthropic", "claude"}:
        return "anthropic"
    if provider in {"gemini", "google", "google_gemini"}:
        return "gemini"
    return "responses"


def provider_snapshot(settings: dict[str, Any]) -> dict[str, Any]:
    provider = str(settings.get("provider_id") or "custom")
    if provider == "custom":
        try:
            from .integrations.providers import infer_provider_id
            inferred = infer_provider_id(settings.get("api_base"))
            if inferred:
                provider = str(inferred)
        except (ImportError, AttributeError, TypeError, ValueError):
            pass
    return {"provider_id": provider, "model": settings.get("model") or None,
            "api_protocol": protocol_for(settings)}


def normalize_usage(raw: Any) -> dict[str, Any] | None:
    """Normalize provider usage while preserving the original payload separately."""
    if not isinstance(raw, dict):
        return None
    input_tokens = raw.get("input_tokens", raw.get("prompt_tokens"))
    output_tokens = raw.get("output_tokens", raw.get("completion_tokens"))
    input_details = raw.get("input_tokens_details") or raw.get("input_token_details") or raw.get("prompt_tokens_details") or {}
    output_details = raw.get("output_tokens_details") or raw.get("output_token_details") or raw.get("completion_tokens_details") or {}
    cached = raw.get("cached_input_tokens", input_details.get("cached_tokens", input_details.get("cached_input_tokens")))
    creation = raw.get("cache_creation_tokens", raw.get("cache_creation_input_tokens", input_details.get("cache_creation_tokens", input_details.get("cache_creation_input_tokens"))))
    reasoning = raw.get("reasoning_tokens", output_details.get("reasoning_tokens"))
    fields: dict[str, Any] = {"input_tokens": input_tokens, "output_tokens": output_tokens,
                              "cached_input_tokens": cached, "cache_creation_tokens": creation,
                              "reasoning_tokens": reasoning}
    for key, value in fields.items():
        if value is None and key in {"cached_input_tokens", "cache_creation_tokens", "reasoning_tokens"}:
            continue
        if type(value) is not int or value < 0:
            return None
    if (cached or 0) + (creation or 0) > input_tokens:
        return None
    return fields


def estimate_cost(usage: dict[str, Any] | None, settings: dict[str, Any]) -> Decimal | None:
    if not usage:
        return None
    if not is_configured_price(settings.get("input_price_per_million")) or not is_configured_price(settings.get("output_price_per_million")):
        return None
    try:
        input_tokens = Decimal(int(usage["input_tokens"]))
        output_tokens = Decimal(int(usage["output_tokens"]))
        input_price = Decimal(str(settings["input_price_per_million"]))
        output_price = Decimal(str(settings["output_price_per_million"]))
        cached = Decimal(int(usage.get("cached_input_tokens") or 0))
        creation = Decimal(int(usage.get("cache_creation_tokens") or 0))
        cached_price = settings.get("cached_input_price_per_million")
        creation_price = settings.get("cache_creation_price_per_million")
        # Missing cache prices use the configured normal input price as an
        # approximation. This estimate is not a provider billing quote.
        cached_unit = Decimal(str(cached_price)) if cached_price is not None else input_price
        creation_unit = Decimal(str(creation_price)) if creation_price is not None else input_price
        # Provider input_tokens usually already includes cache read and cache
        # creation tokens (notably Anthropic), so subtract both before applying
        # the normal input price.
        uncached = max(Decimal(0), input_tokens - cached - creation)
        return (uncached * input_price + cached * cached_unit + creation * creation_unit + output_tokens * output_price) / Decimal(1_000_000)
    except (KeyError, TypeError, ValueError, InvalidOperation):
        return None


def _as_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _operation_rows(db, project_id: str | None = None):
    where = "WHERE o.run_id IS NOT NULL AND COALESCE(o.imported,0)=0"
    params: list[Any] = []
    if project_id is not None:
        where += " AND o.project_id=?"
        params.append(project_id)
    return db.all(f"SELECT o.*,p.title AS project_title FROM external_operations o JOIN projects p ON p.id=o.project_id {where} ORDER BY o.created_at DESC,o.id DESC", params)


_PROTOCOL_NAMES = {"responses", "chat_completions", "anthropic", "gemini", "openai"}


def operation_identity(op: Any) -> tuple[str, str | None, str]:
    """Resolve snapshots for both new operations and pre-migration rows."""
    result = loads(op["result"], {}) if op["result"] else {}
    configuration = result.get("configuration") if isinstance(result, dict) else {}
    configuration = configuration if isinstance(configuration, dict) else {}
    provider = str(op["provider_id"] or "custom")
    model = op["model"] or configuration.get("model")
    protocol = str(op["api_protocol"] or "")
    # Old rows were given provider_id=custom by the additive migration.  Use
    # the frozen API base when available, then retain a non-protocol legacy
    # provider label as a last resort.
    if provider == "custom":
        base = configuration.get("api_base")
        try:
            from .integrations.providers import infer_provider_id
            inferred = infer_provider_id(base)
        except (ImportError, AttributeError, TypeError, ValueError):
            inferred = "custom"
        if inferred and inferred != "custom":
            provider = str(inferred)
        elif op["provider"] and str(op["provider"]) not in _PROTOCOL_NAMES:
            provider = str(op["provider"])
    if protocol not in _PROTOCOL_NAMES:
        if configuration.get("api_protocol") in _PROTOCOL_NAMES:
            protocol = str(configuration["api_protocol"])
        elif op["provider"] in {"responses", "chat_completions", "anthropic", "gemini"}:
            protocol = str(op["provider"])
        else:
            protocol = "responses"
    return provider, model, protocol


def operation_priced(op: Any) -> bool:
    if bool(op["price_configured"]):
        return True
    if op["cost_usd"] is None:
        return False
    result = loads(op["result"], {}) if op["result"] else {}
    if isinstance(result, dict) and result.get("price_source") == "user_configured":
        return True
    config = result.get("configuration", {}) if isinstance(result, dict) else {}
    return is_configured_price(config.get("input_price_per_million")) and is_configured_price(config.get("output_price_per_million"))


def budget_state(connection, project_id: str | None = None) -> tuple[int, bool]:
    """Shared ledger for dispatch checks and the displayed remaining budget.

    Priced monitor calls have no reservation but consume a later budget. Known
    outcomes replace holds; unresolved outcomes never become free calls. Call
    inside the dispatch transaction when authorizing a new operation.
    """
    where = "COALESCE(imported,0)=0"
    params: list[Any] = []
    if project_id is not None:
        where += " AND project_id=?"
        params.append(project_id)
    operations = connection.execute(f"SELECT * FROM external_operations WHERE {where}", params).fetchall()
    settled_ids: set[str] = set()
    used_micros = 0
    uncertain = False
    for op in operations:
        definitive_zero = op["status"] == "failed" and op["cost_usd"] == 0
        priced_result = op["status"] in {"known", "failed"} and op["cost_usd"] is not None and operation_priced(op)
        if definitive_zero or priced_result:
            settled_ids.add(op["id"])
            used_micros += int((Decimal(str(op["cost_usd"])) * 1_000_000).to_integral_value(rounding=ROUND_CEILING))
        else:
            uncertain = True
    hold_where = "r.status IN ('reserved','settled') AND COALESCE(o.imported,0)=0"
    hold_params: list[Any] = []
    if project_id is not None:
        hold_where += " AND r.project_id=?"
        hold_params.append(project_id)
    holds = connection.execute(f"SELECT r.operation_id,r.amount_micros FROM budget_reservations r LEFT JOIN external_operations o ON o.id=r.operation_id WHERE {hold_where}", hold_params).fetchall()
    used_micros += sum(int(row["amount_micros"] or 0) for row in holds if row["operation_id"] not in settled_ids)
    return used_micros, uncertain


def usage_report(db, project_id: str | None = None, data_dir: str | Path | None = None) -> dict[str, Any]:
    rows = _operation_rows(db, project_id)
    imported_ids: set[str] = set()
    if data_dir is not None:
        projects = {row["project_id"] for row in rows}
        for pid in projects:
            provenance = Path(data_dir) / "projects" / pid / "restore-provenance.json"
            try:
                payload = loads(provenance.read_text(encoding="utf-8"), {})
                imported_ids.update(value for key, value in (payload.get("id_map", {}) if isinstance(payload, dict) else {}).items() if str(key).startswith("op_") and isinstance(value, str))
            except (OSError, TypeError, ValueError):
                pass
    rows = [row for row in rows if row["id"] not in imported_ids]
    # Use operation id as the accounting grain.  A repeated usage row cannot
    # inflate totals, even if a recovery path wrote it twice.
    seen: set[str] = set()
    operations = []
    for row in rows:
        if row["id"] in seen:
            continue
        seen.add(row["id"])
        operations.append(row)
    usage_by_op: dict[str, Any] = {}
    for row in db.all("SELECT * FROM usage_records ORDER BY created_at,id"):
        if row["operation_id"] and row["operation_id"] not in usage_by_op:
            usage_by_op[row["operation_id"]] = row
    total = known = failed = uncertain = 0
    input_tokens = output_tokens = cached_tokens = reasoning_tokens = 0
    usage_missing = unpriced = 0
    priced_costs: list[float] = []
    for op in operations:
        total += 1
        status = str(op["status"])
        if status == "known":
            known += 1
        elif status == "failed":
            failed += 1
        elif status in {"unknown", "sending", "billingpending", "billing_pending", "pending"}:
            uncertain += 1
        usage = usage_by_op.get(op["id"])
        if usage:
            input_tokens += int(usage["input_tokens"] or 0)
            output_tokens += int(usage["output_tokens"] or 0)
            cached_tokens += int(usage["cached_input_tokens"] or 0)
            reasoning_tokens += int(usage["reasoning_tokens"] or 0)
        elif status in {"known", "unknown", "sending", "billingpending", "billing_pending", "pending"}:
            usage_missing += 1
        cost = _as_float(op["cost_usd"])
        configured = operation_priced(op)
        if status == "failed" and cost is None:
            # A failed operation with no explicit zero charge is still
            # financially unresolved; a recorded cost=0 is a known zero.
            usage_missing += 1
        if status == "known" and (cost is None or not configured):
            unpriced += 1
        elif status == "known" and cost is not None:
            priced_costs.append(cost)
    summary_cost = None if unpriced or uncertain or usage_missing else round(sum(priced_costs), 8)
    # If there are no operations, an empty panel is represented by 0 rather
    # than an artificial null total.
    if not operations:
        summary_cost = 0.0

    daily_map: dict[str, dict[str, Any]] = defaultdict(lambda: {"calls": 0, "input_tokens": 0, "output_tokens": 0, "costs": [], "unpriced": False, "uncertain": False})
    by_model_map: dict[tuple[str, str | None, str], dict[str, Any]] = {}
    recent = []
    for op in operations:
        date = str(op["created_at"] or "")[:10]
        bucket = daily_map[date]
        bucket["calls"] += 1
        usage = usage_by_op.get(op["id"])
        if usage:
            bucket["input_tokens"] += int(usage["input_tokens"] or 0)
            bucket["output_tokens"] += int(usage["output_tokens"] or 0)
        cost = _as_float(op["cost_usd"])
        if op["status"] == "known" and cost is not None and operation_priced(op):
            bucket["costs"].append(cost)
        elif op["status"] == "known":
            bucket["unpriced"] = True
        if op["status"] in {"unknown", "sending", "billingpending", "billing_pending", "pending"} or (op["status"] == "failed" and cost is None):
            bucket["uncertain"] = True
        provider_id, model, api_protocol = operation_identity(op)
        key = (provider_id, model, api_protocol)
        group = by_model_map.setdefault(key, {"provider_id": key[0], "model": key[1], "api_protocol": key[2], "calls": 0, "input_tokens": 0, "output_tokens": 0, "costs": [], "unpriced": False, "uncertain": False})
        group["calls"] += 1
        if usage:
            group["input_tokens"] += int(usage["input_tokens"] or 0)
            group["output_tokens"] += int(usage["output_tokens"] or 0)
        if op["status"] == "known" and cost is not None and operation_priced(op):
            group["costs"].append(cost)
        elif op["status"] == "known":
            group["unpriced"] = True
        if op["status"] in {"unknown", "sending", "billingpending", "billing_pending", "pending"} or (op["status"] == "failed" and cost is None):
            group["uncertain"] = True
        if len(recent) < 50:
            reconcilable = op["status"] in {"unknown", "sending", "billingpending", "billing_pending", "pending"} or (op["status"] == "failed" and cost is None)
            recent.append({"id": op["id"], "project_id": op["project_id"], "project_title": op["project_title"],
                           "run_id": op["run_id"], "error": op["error"], "reconcilable": reconcilable,
                           "provider_id": key[0], "model": key[1], "api_protocol": key[2], "status": op["status"],
                           "input_tokens": int(usage["input_tokens"]) if usage and usage["input_tokens"] is not None else None,
                           "output_tokens": int(usage["output_tokens"]) if usage and usage["output_tokens"] is not None else None,
                           "estimated_cost_usd": cost if (op["status"] == "known" and cost is not None and operation_priced(op)) or (op["status"] == "failed" and cost == 0) else None,
                           "created_at": op["created_at"]})

    today = datetime.now(timezone.utc).date()
    daily = []
    for offset in range(29, -1, -1):
        date = (today - timedelta(days=offset)).isoformat()
        bucket = daily_map[date]
        daily.append({"date": date, "calls": bucket["calls"], "input_tokens": bucket["input_tokens"], "output_tokens": bucket["output_tokens"],
                      "estimated_cost_usd": None if bucket["unpriced"] or bucket["uncertain"] else round(sum(bucket["costs"]), 8)})
    by_model = [{"provider_id": group["provider_id"], "model": group["model"], "api_protocol": group["api_protocol"], "calls": group["calls"],
                 "input_tokens": group["input_tokens"], "output_tokens": group["output_tokens"],
                 "estimated_cost_usd": None if group["unpriced"] or group["uncertain"] else round(sum(group["costs"]), 8)} for group in by_model_map.values()]
    by_model.sort(key=lambda item: (item["provider_id"], item["model"] or "", item["api_protocol"]))

    settings_rows = {row["key"]: loads(row["value"], row["value"]) for row in db.all("SELECT key,value FROM settings")}
    settings = dict(DEFAULT_SETTINGS); settings.update(settings_rows); settings["_budget_mode_present"] = "budget_mode" in settings_rows
    mode = effective_budget_mode(settings)
    limit = _as_float(settings.get("budget_limit_usd"))
    project_limit = None
    if project_id is not None:
        project = db.one("SELECT budget_usd FROM projects WHERE id=?", (project_id,))
        if project:
            project_limit = _as_float(project["budget_usd"])
    with db.lock:
        global_used, global_uncertain = budget_state(db.conn)
        project_used, project_uncertain = budget_state(db.conn, project_id) if project_id is not None else (0, False)
    limits_missing = limit is None or limit <= 0 or (project_id is not None and (project_limit is None or project_limit <= 0))
    remaining = None
    if not limits_missing and not global_uncertain and not project_uncertain:
        remaining = limit - global_used / 1_000_000
        if project_id is not None:
            remaining = min(remaining, project_limit - project_used / 1_000_000)
        remaining = round(remaining, 8)
    reserved_sql = "SELECT COALESCE(SUM(r.amount_micros),0)/1000000.0 AS n FROM budget_reservations r LEFT JOIN external_operations o ON o.id=r.operation_id WHERE r.status='reserved' AND COALESCE(o.imported,0)=0"
    reserved_params: list[Any] = []
    if project_id is not None:
        reserved_sql += " AND r.project_id=?"; reserved_params.append(project_id)
    reserved = float(db.one(reserved_sql, reserved_params)["n"] or 0)
    return {"scope": "project" if project_id is not None else "all", "project_id": project_id,
            "summary": {"total_calls": total, "known_calls": known, "failed_calls": failed, "uncertain_calls": uncertain,
                         "input_tokens": input_tokens, "output_tokens": output_tokens, "cached_input_tokens": cached_tokens,
                         "reasoning_tokens": reasoning_tokens, "usage_missing_calls": usage_missing,
                         "estimated_cost_usd": summary_cost, "unpriced_calls": unpriced, "reserved_usd": round(reserved, 8)},
            "daily": daily, "by_model": by_model, "recent": recent,
            "budget": {"mode": mode, "limit_usd": limit, "project_limit_usd": project_limit, "remaining_usd": remaining}, "currency": "USD"}
