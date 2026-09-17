"""Deterministic, local data profiles used to ground analysis-code drafting.

The profile is computed by application code (not the model) so the model sees
real column names, inferred types, missingness and a few sample rows.
"""

from __future__ import annotations

import csv
import io
import json
import math
from pathlib import Path
from typing import Any

DATA_KINDS = {"csv", "tsv", "xlsx", "json"}
MAX_PROFILE_ROWS = 20_000
SAMPLE_ROWS = 5


def _number(value: str) -> float | None:
    try:
        parsed = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _profile_rows(header: list[str], rows: list[list[Any]], truncated: bool) -> dict[str, Any]:
    columns = []
    for index, name in enumerate(header):
        values = [row[index] if index < len(row) else None for row in rows]
        present = [v for v in values if v not in (None, "") and str(v).strip() != ""]
        numeric = [n for n in (_number(v) for v in present) if n is not None]
        distinct = {str(v) for v in present}
        kind = "numeric" if present and len(numeric) >= 0.95 * len(present) else "categorical" if len(distinct) <= max(20, len(present) // 20) else "text"
        column: dict[str, Any] = {"name": str(name), "inferred_type": kind, "non_missing": len(present), "missing": len(values) - len(present), "distinct": len(distinct)}
        if kind == "numeric" and numeric:
            column.update({"min": min(numeric), "max": max(numeric), "mean": sum(numeric) / len(numeric)})
        elif distinct:
            column["examples"] = sorted(distinct)[:8]
        columns.append(column)
    return {"row_count": len(rows), "rows_profiled_truncated": truncated, "columns": columns,
            "sample_rows": [dict(zip([str(h) for h in header], [str(v) if v is not None else "" for v in row])) for row in rows[:SAMPLE_ROWS]]}


def profile_file(path: Path, kind: str) -> dict[str, Any]:
    path = Path(path)
    try:
        if kind in {"csv", "tsv"}:
            text = path.read_bytes().decode("utf-8-sig", errors="replace")
            reader = csv.reader(io.StringIO(text), delimiter="\t" if kind == "tsv" else ",")
            header = next(reader, [])
            rows, truncated = [], False
            for row in reader:
                if len(rows) >= MAX_PROFILE_ROWS:
                    truncated = True
                    break
                rows.append(row)
            return {"format": kind, **_profile_rows(header, rows, truncated)}
        if kind == "xlsx":
            from openpyxl import load_workbook
            workbook = load_workbook(path, read_only=True, data_only=True)
            sheets = {}
            for sheet in workbook.worksheets[:5]:
                iterator = sheet.iter_rows(values_only=True)
                header = [str(v) if v is not None else f"column_{i + 1}" for i, v in enumerate(next(iterator, []) or [])]
                rows, truncated = [], False
                for row in iterator:
                    if len(rows) >= MAX_PROFILE_ROWS:
                        truncated = True
                        break
                    rows.append(list(row))
                sheets[sheet.title] = _profile_rows(header, rows, truncated)
            return {"format": "xlsx", "sheets": sheets}
        if kind == "json":
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, list) and data and all(isinstance(item, dict) for item in data[:50]):
                header = sorted({key for item in data[:MAX_PROFILE_ROWS] for key in item})
                rows = [[item.get(key) for key in header] for item in data[:MAX_PROFILE_ROWS]]
                return {"format": "json_records", **_profile_rows(header, rows, len(data) > MAX_PROFILE_ROWS)}
            return {"format": "json", "top_level_type": type(data).__name__, "top_level_keys": sorted(data)[:50] if isinstance(data, dict) else None}
    except Exception as exc:  # profile is advisory; report the problem instead of failing the run
        return {"format": kind, "error": f"无法生成数据概况：{exc}"}
    return {"format": kind, "error": "不支持的数据类型"}
