"""Container execution of approved, model-drafted Python analysis scripts.

Design borrowed conceptually from DeepAnalyze (code/execute loop), AIDE /
AI-Scientist-v2 (bounded debug depth) and Agent Laboratory (mle-solver).  No
code is copied from those projects.  The script never runs on the host: it
runs in a network-disabled, read-only container with only the selected input
copies mounted read-only and one fresh output directory writable.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from . import executor

DEFAULT_IMAGE = "research-agent-python-sci:2026-09-15"
MAX_SCRIPT_BYTES = 200_000
MAX_INPUT_BYTES = 200 * 1024 * 1024
MAX_OUTPUT_FILES = 40
MAX_OUTPUT_FILE_BYTES = 20 * 1024 * 1024
LOG_TAIL = 12_000
OUTPUT_SUFFIXES = {".json", ".csv", ".tsv", ".txt", ".md", ".png", ".svg", ".pdf", ".html"}
# Imports that cannot work without network or that spawn host-like processes.
# The container is the security boundary; this list only catches obvious drafts
# that would violate the analysis contract before spending a container run.
BLOCKED_IMPORTS = {"socket", "subprocess", "requests", "urllib", "urllib3", "httpx", "http", "ftplib", "smtplib",
                   "paramiko", "multiprocessing", "ctypes", "pty", "webbrowser", "asyncio"}
BLOCKED_CALLS = {("os", "system"), ("os", "popen"), ("os", "execv"), ("os", "execvp"), ("os", "fork"), ("shutil", "rmtree")}
SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


def image() -> str:
    return os.environ.get("RESEARCH_AGENT_SCIENCE_IMAGE", DEFAULT_IMAGE)


def capability() -> dict[str, Any]:
    if shutil.which("docker") is None:
        return {"available": False, "reason": "docker_cli_missing", "image": image()}
    try:
        daemon = executor._docker("info")
        if daemon.returncode != 0:
            return {"available": False, "reason": "docker_daemon_unavailable", "image": image()}
        inspected = executor._docker("image", "inspect", image())
        if inspected.returncode != 0:
            # Docker Desktop's containerd store can transiently miss tag lookups; resolve via the listing.
            listed = executor._docker("image", "ls", "--no-trunc", "--format", "{{.ID}}", "--filter", f"reference={image()}")
            image_ref = listed.stdout.strip().splitlines()[0] if listed.returncode == 0 and listed.stdout.strip() else None
            if image_ref:
                inspected = executor._docker("image", "inspect", image_ref)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"available": False, "reason": "docker_unavailable", "detail": str(exc), "image": image()}
    if inspected.returncode != 0:
        return {"available": False, "reason": "science_image_unavailable", "image": image(),
                "detail": "运行 scripts/prepare-executor.sh 构建科学计算镜像"}
    image_id = None
    try:
        image_id = json.loads(inspected.stdout)[0].get("Id")
    except (ValueError, IndexError, AttributeError, TypeError):
        pass
    return {"available": True, "reason": "ready", "image": image(), "image_id": image_id, "network": "none",
            "read_only_input": True, "packages": ["numpy", "pandas", "scipy", "statsmodels", "scikit-learn", "matplotlib", "openpyxl"]}


def safe_input_name(filename: str, used: set[str]) -> str:
    base = SAFE_NAME.sub("_", Path(filename).name).strip("._") or "input"
    name, index = base, 2
    while name in used:
        stem, suffix = os.path.splitext(base)
        name = f"{stem}_{index}{suffix}"
        index += 1
    used.add(name)
    return name


def extract_code(text: str) -> str | None:
    """Return the single python fenced block, or the longest one if several."""
    blocks = re.findall(r"```(?:python|py)\s*\n(.*?)```", text or "", flags=re.S | re.I)
    if not blocks:
        return None
    return max(blocks, key=len).strip() + "\n"


def preflight(code: str) -> list[str]:
    """Static checks before a container run.  Returns human-readable problems."""
    problems: list[str] = []
    if not code or not code.strip():
        return ["代码为空"]
    if len(code.encode("utf-8")) > MAX_SCRIPT_BYTES:
        problems.append("代码超过 200 KB 上限")
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return [f"语法错误：第 {exc.lineno} 行 {exc.msg}"]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] in BLOCKED_IMPORTS:
                    problems.append(f"不允许导入 {alias.name}（运行环境无网络且禁止子进程）")
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.module.split(".")[0] in BLOCKED_IMPORTS:
                problems.append(f"不允许导入 {node.module}（运行环境无网络且禁止子进程）")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
            if (node.func.value.id, node.func.attr) in BLOCKED_CALLS:
                problems.append(f"不允许调用 {node.func.value.id}.{node.func.attr}")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {"eval", "exec", "__import__"}:
            problems.append(f"不允许调用 {node.func.id}")
    if "/output" not in code:
        problems.append("代码没有写入 /output；结果必须保存为文件而不是只打印")
    if "results.json" not in code:
        problems.append("代码没有生成 /output/results.json")
    return sorted(set(problems))


def _collect(out: Path) -> tuple[list[dict[str, Any]], list[str]]:
    files, notes = [], []
    for item in sorted(out.rglob("*")):
        if item.is_dir():
            continue
        relative = item.relative_to(out).as_posix()
        if item.is_symlink() or not item.is_file():
            notes.append(f"忽略非常规文件 {relative}")
            continue
        if item.suffix.lower() not in OUTPUT_SUFFIXES or relative.startswith("."):
            notes.append(f"忽略不在允许类型内的输出 {relative}")
            continue
        size = item.stat().st_size
        if size > MAX_OUTPUT_FILE_BYTES:
            notes.append(f"忽略超过 20 MB 的输出 {relative}")
            continue
        if len(files) >= MAX_OUTPUT_FILES:
            notes.append("输出文件超过 40 个，其余已忽略")
            break
        files.append({"name": relative, "size": size, "sha256": hashlib.sha256(item.read_bytes()).hexdigest()})
    return files, notes


def run_script(code: str, inputs: list[tuple[Path, str]], output_dir: str | Path, *, timeout: int = 300,
               cancel_event=None, memory: str = "2g", cpus: str = "2") -> dict[str, Any]:
    """Run ``code`` with ``inputs`` ([(host_path, container_name)]) mounted under /input."""
    out = Path(output_dir)
    base = {"files": [], "stdout": "", "stderr": "", "exit_code": None, "container_id": None, "results": None}
    problems = preflight(code)
    if problems:
        return {**base, "status": "failed", "stderr": "预检未通过：\n" + "\n".join(problems), "preflight": problems}
    cap = capability()
    if not cap.get("available"):
        return {**base, "status": "waiting_resource", "stderr": cap.get("detail") or cap["reason"], "environment": cap}
    if cancel_event is not None and cancel_event.is_set():
        return {**base, "status": "cancelled", "stderr": "cancelled before container dispatch", "environment": cap}
    executor._reject_symlink_ancestors(out, label="output directory")
    if out.exists() and (out.is_symlink() or not out.is_dir() or any(out.iterdir())):
        raise ValueError("output directory must be new or empty")
    out.mkdir(parents=True, exist_ok=True)
    os.chmod(out, 0o777)  # the container user is unprivileged; directory lives in a private staging area
    staging = Path(tempfile.mkdtemp(prefix="research-agent-script-"))
    mounts: list[str] = []
    try:
        (staging / "main.py").write_text(code, encoding="utf-8")
        (staging / "main.py").chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
        input_dir = staging / "input"
        input_dir.mkdir()
        for host_path, name in inputs:
            host_path = Path(host_path)
            if host_path.is_symlink() or not host_path.is_file() or host_path.stat().st_size > MAX_INPUT_BYTES:
                raise ValueError(f"输入文件不可用或超过限制：{name}")
            target = input_dir / name
            shutil.copyfile(host_path, target)
            target.chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
        os.chmod(staging, 0o755); os.chmod(input_dir, 0o755)
        mounts = ["-v", f"{(staging / 'main.py').resolve()}:/work/main.py:ro", "-v", f"{input_dir.resolve()}:/input:ro", "-v", f"{out.resolve()}:/output:rw"]
    except (OSError, ValueError) as exc:
        shutil.rmtree(staging, ignore_errors=True)
        return {**base, "status": "failed", "stderr": f"输入准备失败：{exc}", "environment": cap}
    cidfile = staging / "container.id"
    command = ["docker", "run", "--rm", "--network=none", "--read-only", f"--cpus={cpus}", f"--memory={memory}",
               "--pids-limit=256", "--cap-drop=ALL", "--security-opt=no-new-privileges",
               "--tmpfs", "/tmp:rw,size=256m", "--cidfile", str(cidfile), *mounts, image(), "python", "/work/main.py"]
    started = time.monotonic()
    process = subprocess.Popen(command, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    container_id = None
    status = None
    note = ""
    try:
        while process.poll() is None:
            if cidfile.exists():
                container_id = cidfile.read_text(encoding="utf-8").strip() or None
            timed_out = time.monotonic() - started > timeout
            if (cancel_event is not None and cancel_event.is_set()) or timed_out:
                confirmed, note = executor._stop_and_confirm(container_id)
                if confirmed:
                    confirmed, reap = executor._reap_stopped_container(container_id)
                    note += "; " + reap
                status = ("failed" if timed_out else "cancelled") if confirmed else "stop_unconfirmed"
                note = ("timeout after %ss; " % timeout if timed_out else "") + note
                break
            time.sleep(0.1)
        try:
            stdout, stderr = process.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            stdout, stderr = process.communicate(timeout=5)
    except Exception:
        if process.poll() is None:
            executor._stop_and_confirm(container_id)
        shutil.rmtree(staging, ignore_errors=True)
        raise
    if cidfile.exists():
        container_id = cidfile.read_text(encoding="utf-8").strip() or container_id
    shutil.rmtree(staging, ignore_errors=True)
    files, notes = _collect(out)
    results = None
    results_path = out / "results.json"
    if status is None:
        if process.returncode == 0 and results_path.is_file() and not results_path.is_symlink():
            try:
                results = json.loads(results_path.read_text(encoding="utf-8"))
                status = "completed"
            except (OSError, ValueError) as exc:
                status, note = "failed", f"results.json 不是有效 JSON：{exc}"
        else:
            status = "failed"
            if process.returncode == 0:
                note = "脚本正常退出但没有生成 /output/results.json"
    return {"status": status, "results": results, "files": files if status == "completed" else [], "output_notes": notes,
            "stdout": (stdout or "")[-LOG_TAIL:], "stderr": ((stderr or "") + ("\n" + note if note else ""))[-LOG_TAIL:],
            "exit_code": process.returncode, "container_id": container_id, "duration_seconds": round(time.monotonic() - started, 3),
            "environment": {**cap, "limits": {"cpus": cpus, "memory": memory, "timeout_seconds": timeout, "network": "none"}},
            "code_sha256": hashlib.sha256(code.encode("utf-8")).hexdigest()}
