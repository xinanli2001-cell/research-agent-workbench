#!/usr/bin/env python3
"""Run the seven-stage local workflow acceptance path.

The LLM and literature providers are process-local mocks.  Skill snapshots and
the CSV executor use the real local integrations, and the executor must have a
real Docker daemon and the pinned local image available.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import traceback
from datetime import datetime, timezone
from zipfile import ZipFile


REPO_ROOT = Path(__file__).resolve().parents[1]
REPORT_PATH = REPO_ROOT / "docs" / "implementation" / "local-workflow-validation.json"
SAMPLE = REPO_ROOT / "samples" / "synthetic_linear.csv"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _json_text(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _write_report(report: dict) -> None:
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _wait_for(client, project_id: str, predicate, timeout: float = 120.0) -> dict:
    import time

    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = client.get(f"/api/projects/{project_id}").json()
        runs = last.get("runs", [])
        if runs and runs[0].get("status") in {"failed", "reconciliation", "waiting_resource", "stop_unconfirmed"}:
            raise AssertionError(f"workflow halted in {runs[0].get('status')}: {runs[0].get('error')}")
        if predicate(last):
            return last
        time.sleep(0.1)
    raise AssertionError(f"workflow did not reach expected state within {timeout}s: {last}")


def _assert(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def run_validation() -> dict:
    if not SAMPLE.is_file():
        raise AssertionError(f"missing validation sample: {SAMPLE}")

    # Import after setting the process-local data directory.  server.app also
    # exposes a module-level app, so this prevents that import from touching
    # the repository's default data directory.
    with tempfile.TemporaryDirectory(prefix="research-agent-local-validation-") as temp:
        data_dir = Path(temp) / "data"
        os.environ["RESEARCH_AGENT_DATA_DIR"] = str(data_dir / "module-default")
        from fastapi.testclient import TestClient
        from server.app import create_app
        from server.integrations import executor, literature, llm
        from server.integrations.documents import parse_document

        calls: list[dict] = []
        review_inputs: dict[str, str] = {}
        s5_inputs: list[str] = []
        s6_inputs: list[str] = []

        def mock_search(query: str, limit: int = 5) -> dict:
            return {
                "query": query,
                "sources": [{
                    "title": "Fixed validation source",
                    "doi": "10.0000/local-validation",
                    "url": "https://example.invalid/local-validation",
                    "content": "A fixed synthetic abstract used only by this acceptance script.",
                    "read_scope": "abstract",
                    "kind": "literature_metadata",
                    "metadata": {"provider": "validation-mock", "provider_raw": "fixed synthetic response"},
                }],
                "errors": [],
            }

        def mock_responses_request(settings, input_items, *, instructions="", tools=None, request_id=None):
            input_snapshot = _json_text(input_items)
            call = {"request_id": request_id, "instructions": instructions, "input": input_snapshot}
            calls.append(call)
            if "只解释 execution_record" in instructions:
                s5_inputs.append(input_snapshot)
            if "形成可编辑的研究草稿" in instructions:
                s6_inputs.append(input_snapshot)
            if "审查 A" in instructions:
                review_inputs["A"] = input_snapshot
                text = "审查 A：检查证据支持、方法和统计解释；保留待核对项。"
            elif "审查 B" in instructions:
                review_inputs["B"] = input_snapshot
                text = "审查 B：检查替代解释、遗漏主张、复现和贡献边界；保留待核对项。"
            elif "综合两份" in instructions:
                text = "综合：保留 A/B 分歧并形成返修清单。"
            elif "形成明确" in instructions:
                text = "研究问题：固定合成数据的描述统计边界与可复核性。"
            elif "根据实际检索" in instructions:
                text = "文献与证据：仅使用固定摘要范围来源，全文结论受限。"
            elif "提出可供" in instructions:
                text = "研究设计：使用固定 CSV 描述统计，记录缺失与非数值排除规则。"
            elif "只解释 execution_record" in instructions:
                text = "分析解释：报告实际均值并保留非因果限制。"
            elif "形成可编辑的研究草稿" in instructions:
                text = "研究草稿：引用实际执行摘要和来源范围，保留待核实事项。"
            else:
                text = "阶段输出：保留证据边界与待核验事项。"
            return {
                "id": request_id,
                "status": "completed",
                "text": text,
                "output": [],
                "tool_calls": [],
                "usage": {"input_tokens": 20, "output_tokens": 20},
                "raw": {"id": request_id, "status": "completed", "mock": True},
            }

        original_model = llm.responses_request
        original_search = literature.search_literature
        llm.responses_request = mock_responses_request
        literature.search_literature = mock_search
        try:
            capability = executor.executor_capability()
            _assert(capability.get("available") is True, f"real Docker executor unavailable: {capability}")
            _assert(capability.get("image_id", "").startswith("sha256:"), "executor did not report a pinned image ID")

            app = create_app(data_dir)
            with TestClient(app) as client:
                token_response = client.get("/api/bootstrap")
                _assert(token_response.status_code == 200, f"bootstrap failed: {token_response.text}")
                token = token_response.json()["csrf_token"]
                client.headers.update({"X-CSRF-Token": token})
                settings_response = client.patch("/api/settings", json={
                    "api_key": "dummy-validation-key",
                    "model": "dummy-validation-model",
                    "paid_calls_enabled": True,
                    "input_price_per_million": 1,
                    "output_price_per_million": 1,
                    "budget_limit_usd": 1,
                })
                _assert(settings_response.status_code == 200, f"settings failed: {settings_response.text}")
                project_response = client.post("/api/projects", json={
                    "title": "本地七阶段验收",
                    "goal": "验证固定 CSV 描述统计的全流程衔接",
                    "mode": "live",
                    "language": "zh",
                    "budget_usd": 1,
                })
                _assert(project_response.status_code == 200, f"project creation failed: {project_response.text}")
                project = project_response.json()
                project_id = project["id"]
                with SAMPLE.open("rb") as handle:
                    upload_response = client.post(
                        f"/api/projects/{project_id}/sources",
                        files=[("files", (SAMPLE.name, handle, "text/csv"))],
                    )
                _assert(upload_response.status_code == 200, f"sample upload failed: {upload_response.text}")
                _assert(upload_response.json()[0]["kind"] == "csv", "sample was not parsed as CSV")
                run_response = client.post(f"/api/projects/{project_id}/runs", json={
                    "command_id": "local-validation-run",
                    "plan_version": 1,
                    "max_steps": 7,
                })
                _assert(run_response.status_code == 200, f"run creation failed: {run_response.text}")
                waiting = _wait_for(
                    client,
                    project_id,
                    lambda snap: bool(snap.get("runs"))
                    and snap["runs"][0]["status"] == "waiting_user"
                    and any(item["kind"] == "method_confirmation" and item["status"] == "open" for item in snap["inbox"]),
                )
                confirmation = next(item for item in waiting["inbox"] if item["kind"] == "method_confirmation")
                answer_response = client.post(f"/api/inbox/{confirmation['id']}/answer", json={
                    "value": "confirm",
                    "reason": "S3 design confirmed for this local acceptance run",
                    "plan_version": 1,
                    "command_id": "local-validation-confirm-s3",
                })
                _assert(answer_response.status_code == 200, f"S3 confirmation failed: {answer_response.text}")
                final = _wait_for(client, project_id, lambda snap: bool(snap["runs"]) and snap["runs"][0]["status"] == "completed", timeout=180)
                _assert(len(final["stages"]) == 7 and all(stage["status"] == "completed" for stage in final["stages"]), "not all seven stages completed")
                artifacts = final["artifacts"]
                execution_records = [item for item in artifacts if item["kind"] == "execution_record"]
                _assert(execution_records, "missing S4 execution record")
                execution_summary = json.loads(execution_records[0]["content"])
                _assert(execution_summary["numeric"]["x"]["mean"] == 3.5, "S4 x mean did not equal 3.5")
                _assert(execution_summary["numeric"]["y"]["mean"] == 7.0, "S4 y mean did not equal 7.0")
                _assert(s5_inputs and all(value in s5_inputs[0] for value in ("3.5", "7.0")), "S5 input omitted actual summary means")
                _assert(s6_inputs and all(value in s6_inputs[0] for value in ("3.5", "7.0")), "S6 input omitted actual summary means")
                _assert(set(review_inputs) == {"A", "B"}, "S7 did not produce both isolated reviews")
                _assert(review_inputs["A"] == review_inputs["B"], "S7 A/B did not receive the same frozen input")
                _assert("审查 B：" not in review_inputs["A"] and "审查 A：" not in review_inputs["B"], "S7 isolated inputs contained the other report")
                review_reports = [item for item in artifacts if item["kind"] == "review_report"]
                _assert(len(review_reports) == 2, "S7 did not persist two review reports")
                _assert(any(item["kind"] == "review_synthesis" for item in artifacts), "S7 synthesis is missing")

                docx_response = client.get(f"/api/projects/{project_id}/export", params={"format": "docx", "accepted": "false"})
                _assert(docx_response.status_code == 200, f"DOCX export failed: {docx_response.text}")
                parsed_docx = parse_document(docx_response.content, "local-validation.docx")
                _assert(parsed_docx["kind"] == "docx" and parsed_docx["content"], "DOCX output could not be parsed")

                archive_response = client.get(f"/api/projects/{project_id}/export", params={"format": "zip", "accepted": "false"})
                _assert(archive_response.status_code == 200, f"archive export failed: {archive_response.text}")
                archive_bytes = archive_response.content
                _assert(b"dummy-validation-key" not in archive_bytes, "archive contains the dummy credential")
                with ZipFile(__import__("io").BytesIO(archive_bytes)) as archive:
                    manifest = json.loads(archive.read("manifest.json"))
                    _assert(manifest.get("contains_credentials") is False, "archive manifest does not exclude credentials")
                runs_before_restore = len(final["runs"])
                restore_response = client.post("/api/projects/restore", files={"file": ("validation.zip", archive_bytes, "application/zip")})
                _assert(restore_response.status_code == 200, f"restore failed: {restore_response.text}")
                restored = restore_response.json()
                _assert(restored["id"] != project_id, "restore overwrote the original project")
                restored_snapshot = client.get(f"/api/projects/{restored['id']}")
                _assert(restored_snapshot.status_code == 200, "restored project is not readable")
                restored_data = restored_snapshot.json()
                _assert(len(restored_data["runs"]) == runs_before_restore, "restore dispatched or added a run")
                _assert(all(run["status"] not in {"queued", "running"} for run in restored_data["runs"]), "restore left a dispatchable run")

                report = {
                    "status": "passed",
                    "generated_at": datetime.now(timezone.utc).isoformat(),
                    "project_id": project_id,
                    "restored_project_id": restored["id"],
                    "stages": [stage["id"] for stage in final["stages"]],
                    "real": {
                        "docker": {
                            "available": capability["available"],
                            "image": capability.get("image"),
                            "image_id": capability.get("image_id"),
                            "recipe": capability.get("recipe"),
                            "summary": execution_summary,
                        },
                        "skills": "local complete snapshots and manifest verification",
                        "documents": "DOCX export and parse round trip",
                        "archive": "backup, credential exclusion, restore without dispatch",
                    },
                    "simulated": {
                        "llm": "process-local responses_request patch; no provider request or billing",
                        "literature": "process-local fixed search result; no provider request",
                        "mock_call_count": len(calls),
                    },
                    "checks": {
                        "s5_input_contains_means": True,
                        "s6_input_contains_means": True,
                        "s7_same_frozen_input": True,
                        "s7_reports_isolated": True,
                        "s3_confirmed": True,
                        "docx_parseable": True,
                        "backup_restored": True,
                        "credentials_excluded": True,
                        "restore_did_not_dispatch": True,
                    },
                }
        finally:
            llm.responses_request = original_model
            literature.search_literature = original_search
        return report


def main() -> int:
    try:
        report = run_validation()
    except Exception as exc:
        report = {
            "status": "failed",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "error": {"type": type(exc).__name__, "message": str(exc)},
            "traceback": traceback.format_exc(limit=8),
            "real": {"docker_or_workflow": "validation did not complete"},
            "simulated": {"llm_and_search": "process-local patches were intended; no billing call is made"},
        }
        _write_report(report)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 1
    _write_report(report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
