"""Container-only execution of one versioned CSV descriptive-statistics recipe."""

from __future__ import annotations

import json
import hashlib
import math
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import time
from typing import Any


RECIPE_VERSION = "csv-descriptive-stats-v1"
DEFAULT_IMAGE = "research-agent-python-stats:2026-09-14"
MAX_INPUT_BYTES = 50 * 1024 * 1024
ALLOWED_OUTPUTS = {"summary.json", "stats.csv", "stats.svg"}

# This source is fixed application code, not user/model supplied code.  The
# image is expected to contain Python plus csv/json/statistics from stdlib.
RECIPE_SCRIPT = r'''
import csv, json, math, pathlib
src = pathlib.Path("/input/data.csv")
out = pathlib.Path("/output")
with src.open(newline="", encoding="utf-8-sig") as f:
    rows = list(csv.DictReader(f))
fields = list(rows[0]) if rows else []
summary = {"recipe": "csv-descriptive-stats-v1", "rows": len(rows), "columns": fields, "numeric": {}}
for field in fields:
    values = []
    missing = 0
    invalid = 0
    for row in rows:
        value = (row.get(field) or "").strip()
        if not value:
            missing += 1
            continue
        try:
            parsed = float(value)
            if math.isfinite(parsed):
                values.append(parsed)
            else:
                invalid += 1
        except ValueError:
            invalid += 1
    if values:
        mean = sum(values) / len(values)
        variance = sum((x - mean) ** 2 for x in values) / len(values)
        summary["numeric"][field] = {"count": len(values), "missing": missing, "invalid_excluded": invalid, "mean": mean,
            "std_population": math.sqrt(variance), "min": min(values), "max": max(values)}
    elif invalid:
        summary["numeric"][field] = {"count": 0, "missing": missing, "invalid_excluded": invalid}
summary["limitations"] = ["non-numeric, NaN, and infinite values are excluded from numeric summaries"]
with (out / "summary.json").open("w", encoding="utf-8") as f:
    json.dump(summary, f, ensure_ascii=False, sort_keys=True, allow_nan=False)
with (out / "stats.csv").open("w", newline="", encoding="utf-8") as f:
    writer = csv.writer(f)
    writer.writerow(["column", "count", "missing", "invalid_excluded", "mean", "std_population", "min", "max"])
    for name, values in summary["numeric"].items():
        writer.writerow([name, values["count"], values["missing"], values["invalid_excluded"], values.get("mean", ""), values.get("std_population", ""), values.get("min", ""), values.get("max", "")])
svg_height = max(120, 75 + 20 * len(summary["numeric"]))
with (out / "stats.svg").open("w", encoding="utf-8") as f:
    import html
    f.write('<svg xmlns="http://www.w3.org/2000/svg" width="900" height="%s"><rect width="100%%" height="100%%" fill="white"/><text x="20" y="25" font-family="sans-serif" font-size="16">CSV descriptive statistics</text>' % svg_height)
    for i, (name, values) in enumerate(summary["numeric"].items()):
        f.write('<text x="20" y="%s" font-family="sans-serif" font-size="13">%s: %s</text>' % (55 + i * 20, html.escape(str(name)), html.escape("count=%s mean=%s" % (values.get("count", 0), values.get("mean", "n/a")))))
    f.write('</svg>')
'''


def _image() -> str:
    return os.environ.get("RESEARCH_AGENT_ANALYSIS_IMAGE", DEFAULT_IMAGE)


def _docker(*args: str, timeout: float = 8.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["docker", *args], text=True, capture_output=True, timeout=timeout, check=False)


def executor_capability() -> dict[str, Any]:
    """Report whether the daemon and fixed recipe image are usable."""

    if shutil.which("docker") is None:
        return {"available": False, "reason": "docker_cli_missing", "recipe": RECIPE_VERSION, "image": _image()}
    try:
        daemon = _docker("info")
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"available": False, "reason": "docker_daemon_unavailable", "detail": str(exc), "recipe": RECIPE_VERSION, "image": _image()}
    if daemon.returncode != 0:
        return {"available": False, "reason": "docker_daemon_unavailable", "detail": daemon.stderr[-500:], "recipe": RECIPE_VERSION, "image": _image()}
    try:
        image = _docker("image", "inspect", _image())
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"available": False, "reason": "analysis_image_unavailable", "detail": str(exc), "recipe": RECIPE_VERSION, "image": _image()}
    if image.returncode != 0:
        return {"available": False, "reason": "analysis_image_unavailable", "detail": image.stderr[-500:], "recipe": RECIPE_VERSION, "image": _image()}
    image_id = None
    try:
        inspected = json.loads(image.stdout)
        if isinstance(inspected, list) and inspected and isinstance(inspected[0], dict):
            image_id = inspected[0].get("Id")
    except (TypeError, json.JSONDecodeError):
        pass
    return {"available": True, "reason": "ready", "recipe": RECIPE_VERSION, "recipe_sha256": hashlib.sha256(RECIPE_SCRIPT.encode()).hexdigest(), "image": _image(), "image_id": image_id, "network": "none", "read_only_input": True}


def _safe_csv(path: Path) -> tuple[Path, str | None]:
    if not path.exists() or not path.is_file():
        raise ValueError("CSV input does not exist or is not a regular file")
    if path.is_symlink() or path.stat().st_nlink != 1:
        raise ValueError("CSV input may not be a symbolic link or hard link")
    for parent in path.absolute().parents:
        # macOS exposes /var and /tmp as stable system aliases; a caller
        # supplied link below those aliases is still rejected.
        if parent.is_symlink() and parent not in {Path("/var"), Path("/tmp")}:
            raise ValueError("CSV input parent may not be a symbolic link")
    if path.stat().st_size > MAX_INPUT_BYTES:
        raise ValueError("CSV input exceeds the size limit")
    return path, None


def _reject_symlink_ancestors(path: Path, *, label: str) -> None:
    for parent in path.absolute().parents:
        if parent.is_symlink() and parent not in {Path("/var"), Path("/tmp")}:
            raise ValueError(f"{label} parent may not be a symbolic link")


def _outputs(output_dir: Path) -> list[str]:
    files: list[str] = []
    for item in output_dir.iterdir():
        if item.is_symlink() or not item.is_file() or item.name not in ALLOWED_OUTPUTS:
            continue
        files.append(item.name)
    return sorted(files)


def _cleanup_outputs(output_dir: Path) -> None:
    for name in ALLOWED_OUTPUTS:
        target = output_dir / name
        if target.exists() and not target.is_symlink() and target.is_file():
            target.unlink()


def _stop_and_confirm(container_id: str | None) -> tuple[bool, str]:
    """Stop a known container and require inspect evidence before cancelling."""
    if not container_id:
        return False, "container identity unavailable"
    try:
        stopped = _docker("stop", "--time", "5", container_id, timeout=8)
        if stopped.returncode != 0:
            killed = _docker("kill", container_id, timeout=8)
            if killed.returncode != 0:
                return False, (killed.stderr or stopped.stderr or "docker stop/kill failed")[-500:]
        inspected = _docker("inspect", "--format={{.State.Running}}", container_id, timeout=8)
        if inspected.returncode == 0:
            running = inspected.stdout.strip().lower()
            if running == "false":
                return True, "container stopped and inspect confirmed Running=false"
            return False, "container inspect still reports Running=true"
        # A removed --rm container is also a positive stop proof, while a
        # daemon error must remain unconfirmed.
        lowered = (inspected.stderr or "").lower()
        if "no such container" in lowered or "no such object" in lowered or "not found" in lowered:
            return True, "container absent after stop"
        return False, (inspected.stderr or "container stop confirmation failed")[-500:]
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)


def _reap_stopped_container(container_id: str | None) -> tuple[bool, str]:
    """Remove a known stopped container if --rm cleanup is still pending."""
    if not container_id:
        return False, "container identity unavailable"
    try:
        inspected = _docker("inspect", "--format={{.State.Running}}", container_id, timeout=8)
        if inspected.returncode != 0:
            lowered = (inspected.stderr or "").lower()
            if "no such" in lowered or "not found" in lowered:
                return True, "container absent after stop"
            return False, (inspected.stderr or "container cleanup confirmation failed")[-500:]
        if inspected.stdout.strip().lower() == "true":
            return False, "container became running during cleanup"
        removed = _docker("rm", container_id, timeout=8)
        if removed.returncode == 0:
            return True, "stopped container removed"
        lowered = (removed.stderr or "").lower()
        if "no such" in lowered or "not found" in lowered:
            return True, "container absent after stop"
        return False, (removed.stderr or "stopped container removal failed")[-500:]
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)


def run_analysis(
    csv_path: str | Path,
    output_dir: str | Path,
    *,
    timeout: int = 60,
    cancel_event=None,
) -> dict[str, Any]:
    """Run the fixed recipe in a network-disabled, read-only container."""

    csv_file = Path(csv_path)
    out = Path(output_dir)
    try:
        _safe_csv(csv_file)
    except (OSError, ValueError) as exc:
        return {"status": "failed", "summary": None, "files": [], "stdout": "", "stderr": str(exc), "exit_code": None, "environment": {"recipe": RECIPE_VERSION}, "container_id": None}
    if cancel_event is not None and cancel_event.is_set():
        return {"status": "cancelled", "summary": None, "files": [], "stdout": "", "stderr": "cancelled before container dispatch", "exit_code": None, "environment": {"recipe": RECIPE_VERSION}, "container_id": None}
    if timeout <= 0:
        raise ValueError("timeout must be positive")
    _reject_symlink_ancestors(out, label="output directory")
    if out.exists() and (out.is_symlink() or not out.is_dir()):
        raise ValueError("output directory must be a regular directory")
    capability = executor_capability()
    if not capability.get("available"):
        return {"status": "waiting_resource", "summary": None, "files": [], "stdout": "", "stderr": capability.get("detail", capability["reason"]), "exit_code": None, "environment": capability, "container_id": None}
    if out.exists():
        if out.is_symlink() or not out.is_dir():
            raise ValueError("output directory must be a regular directory")
        if any(out.iterdir()):
            raise ValueError("output directory must be new or empty")
    else:
        out.mkdir(parents=True, exist_ok=False)
    staging_dir = Path(tempfile.mkdtemp(prefix="research-agent-input-"))
    staged_input = staging_dir / "data.csv"
    try:
        shutil.copyfile(csv_file, staged_input)
        staged_input.chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
    except OSError as exc:
        shutil.rmtree(staging_dir, ignore_errors=True)
        return {"status": "failed", "summary": None, "files": [], "stdout": "", "stderr": f"input snapshot failed: {exc}", "exit_code": None, "environment": capability, "container_id": None}
    cidfile = out / ".container-id"
    if cidfile.exists():
        cidfile.unlink()
    command = [
        "docker", "run", "--rm", "--network=none", "--read-only",
        "--cpus=1", "--memory=512m", "--pids-limit=64", "--cap-drop=ALL",
        "--security-opt=no-new-privileges", "--cidfile", str(cidfile),
        "-v", f"{staged_input.resolve()}:/input/data.csv:ro",
        "-v", f"{out.resolve()}:/output:rw", _image(),
        "python", "-c", RECIPE_SCRIPT,
    ]
    started = time.monotonic()
    process = subprocess.Popen(command, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    container_id = None
    try:
        while process.poll() is None:
            if cidfile.exists():
                container_id = cidfile.read_text(encoding="utf-8").strip() or None
            if cancel_event is not None and cancel_event.is_set():
                confirmed, stop_note = _stop_and_confirm(container_id)
                try:
                    stdout, stderr = process.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    stdout, stderr = process.communicate(timeout=5)
                _cleanup_outputs(out)
                if confirmed:
                    confirmed, reap_note = _reap_stopped_container(container_id)
                    stop_note = stop_note + "; " + reap_note
                    cidfile.unlink(missing_ok=True)
                shutil.rmtree(staging_dir, ignore_errors=True)
                return {"status": "cancelled" if confirmed else "stop_unconfirmed", "summary": None, "files": [], "stdout": stdout or "", "stderr": (stderr or "") + "\n" + stop_note, "exit_code": process.returncode if confirmed else None, "environment": capability, "container_id": container_id}
            if time.monotonic() - started > timeout:
                confirmed, stop_note = _stop_and_confirm(container_id)
                try:
                    stdout, stderr = process.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    stdout, stderr = process.communicate(timeout=5)
                _cleanup_outputs(out)
                if confirmed:
                    confirmed, reap_note = _reap_stopped_container(container_id)
                    stop_note = stop_note + "; " + reap_note
                    cidfile.unlink(missing_ok=True)
                shutil.rmtree(staging_dir, ignore_errors=True)
                return {"status": "cancelled" if confirmed else "stop_unconfirmed", "summary": None, "files": [], "stdout": stdout or "", "stderr": (stderr or "") + "\ntimeout; " + stop_note, "exit_code": process.returncode if confirmed else None, "environment": capability, "container_id": container_id}
            time.sleep(0.05)
        stdout, stderr = process.communicate()
    except Exception:
        if process.poll() is None:
            _stop_and_confirm(container_id)
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise
    shutil.rmtree(staging_dir, ignore_errors=True)
    if cidfile.exists():
        container_id = cidfile.read_text(encoding="utf-8").strip() or container_id
        cidfile.unlink(missing_ok=True)
    files = _outputs(out)
    summary = None
    summary_path = out / "summary.json"
    if summary_path.exists() and summary_path.is_file():
        try:
            summary = json.loads(summary_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            summary = None
    status = "completed" if process.returncode == 0 and "summary.json" in files and summary is not None else "failed"
    return {"status": status, "summary": summary, "files": files, "stdout": stdout or "", "stderr": stderr or "", "exit_code": process.returncode, "environment": capability, "container_id": container_id}
