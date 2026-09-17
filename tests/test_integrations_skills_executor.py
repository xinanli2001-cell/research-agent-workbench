from __future__ import annotations

import json
from pathlib import Path
import subprocess
import threading

import pytest

from server.integrations import executor, skills


def test_skill_snapshot_is_complete_and_hash_changes_on_source_change(tmp_path, monkeypatch):
    root = tmp_path / "skills"
    package = root / "academic-research-suite"
    (package / "references").mkdir(parents=True)
    (package / "SKILL.md").write_text("# ARS\nmethod", encoding="utf-8")
    (package / "references" / "method.md").write_text("template", encoding="utf-8")
    monkeypatch.setattr(skills, "SKILL_ROOTS", (root,))
    listed = skills.list_skills()
    assert listed[0]["complete_package"] is True
    destination = tmp_path / "snapshot"
    result = skills.snapshot_skill("academic-research-suite", destination)
    assert (destination / "academic-research-suite" / "references" / "method.md").exists()
    manifest = json.loads((destination / "academic-research-suite" / skills.SNAPSHOT_MANIFEST).read_text(encoding="utf-8"))
    assert manifest["package_sha256"] == result["sha256"]
    before = result["sha256"]
    (package / "references" / "method.md").write_text("changed", encoding="utf-8")
    assert skills.list_skills()[0]["sha256"] != before
    stage = skills.stage_instructions("S1", destination)
    assert "# ARS" in stage["instructions"]
    assert stage["execution_mode"] == "instructions_only"


def test_skill_snapshot_rejects_overwrite(tmp_path, monkeypatch):
    root = tmp_path / "skills"
    package = root / "academic-research-suite"
    package.mkdir(parents=True)
    (package / "SKILL.md").write_text("x", encoding="utf-8")
    monkeypatch.setattr(skills, "SKILL_ROOTS", (root,))
    destination = tmp_path / "snapshot"
    (destination / "academic-research-suite").mkdir(parents=True)
    (destination / "academic-research-suite" / "existing").write_text("x")
    with pytest.raises(FileExistsError):
        skills.snapshot_skill("academic-research-suite", destination)


def test_skill_snapshot_rejects_symlinked_ancestor(tmp_path, monkeypatch):
    root = tmp_path / "skills"
    package = root / "academic-research-suite"
    package.mkdir(parents=True)
    (package / "SKILL.md").write_text("x", encoding="utf-8")
    monkeypatch.setattr(skills, "SKILL_ROOTS", (root,))
    real = tmp_path / "real-destination"
    real.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(real, target_is_directory=True)
    with pytest.raises(ValueError, match="parent may not be a symbolic link"):
        skills.snapshot_skill("academic-research-suite", alias / "snapshots")


def test_nature_shared_dependency_is_in_bundle_and_tamper_blocks_stage(tmp_path, monkeypatch):
    root = tmp_path / "skills"
    nature = root / "nature-reader"
    shared = root / "nature-shared"
    nature.mkdir(parents=True)
    shared.mkdir(parents=True)
    (nature / "SKILL.md").write_text("reader method", encoding="utf-8")
    (shared / "SKILL.md").write_text("shared rules", encoding="utf-8")
    monkeypatch.setattr(skills, "SKILL_ROOTS", (root,))
    destination = tmp_path / "snapshots"
    result = skills.snapshot_skill("nature-reader", destination)
    bundle = destination / "nature-reader"
    assert result["manifest"]["complete_package"] is True
    assert (bundle / ".shared" / "nature-shared" / "SKILL.md").exists()
    (bundle / ".shared" / "nature-shared" / "SKILL.md").write_text("tampered", encoding="utf-8")
    stage = skills.stage_instructions("S2", destination)
    assert any("tampered" in warning for warning in stage["warnings"])
    assert not any(item["name"] == "nature-reader" for item in stage["skills"])


def test_executor_never_falls_back_when_docker_unavailable(tmp_path, monkeypatch):
    source = tmp_path / "x.csv"
    source.write_text("x,y\n1,2\n", encoding="utf-8")
    monkeypatch.setattr(executor.shutil, "which", lambda _: None)
    result = executor.run_analysis(source, tmp_path / "out")
    assert result["status"] == "waiting_resource"
    assert result["environment"]["reason"] == "docker_cli_missing"


def test_executor_rejects_hardlink_and_reused_output(tmp_path, monkeypatch):
    source = tmp_path / "x.csv"
    source.write_text("x\n1\n", encoding="utf-8")
    hardlink = tmp_path / "hard.csv"
    hardlink.hardlink_to(source)
    monkeypatch.setattr(executor, "executor_capability", lambda: {"available": True, "reason": "ready"})
    result = executor.run_analysis(hardlink, tmp_path / "out")
    assert result["status"] == "failed"
    hardlink.unlink()
    out = tmp_path / "out2"
    out.mkdir()
    (out / "old.txt").write_text("old")
    with pytest.raises(ValueError, match="new or empty"):
        executor.run_analysis(source, out)


def test_executor_unknown_container_stop_is_not_reported_cancelled(tmp_path, monkeypatch):
    source = tmp_path / "x.csv"
    source.write_text("x\n1\n", encoding="utf-8")

    class Process:
        returncode = None
        def poll(self): return None
        def communicate(self, timeout=None): return "", ""
        def kill(self): self.returncode = -9

    monkeypatch.setattr(executor, "executor_capability", lambda: {"available": True, "reason": "ready"})
    monkeypatch.setattr(executor.subprocess, "Popen", lambda *a, **k: Process())
    monkeypatch.setattr(executor, "_docker", lambda *a, **k: subprocess.CompletedProcess(a, 1, "", "identity unknown"))
    class AfterDispatchEvent:
        calls = 0
        def is_set(self):
            self.calls += 1
            return self.calls > 1
    event = AfterDispatchEvent()
    result = executor.run_analysis(source, tmp_path / "out", cancel_event=event)
    assert result["status"] == "stop_unconfirmed"


def test_executor_pre_cancel_does_not_dispatch_container(tmp_path, monkeypatch):
    source = tmp_path / "x.csv"
    source.write_text("x\n1\n", encoding="utf-8")
    event = threading.Event()
    event.set()
    monkeypatch.setattr(executor, "executor_capability", lambda: (_ for _ in ()).throw(AssertionError("must not probe or dispatch")))
    result = executor.run_analysis(source, tmp_path / "out", cancel_event=event)
    assert result["status"] == "cancelled"
    assert not (tmp_path / "out").exists()


def test_executor_recipe_scales_svg_height_for_columns():
    assert "svg_height = max(120, 75 + 20 * len(summary[\"numeric\"]))" in executor.RECIPE_SCRIPT


def test_executor_rejects_symlinked_output_ancestor(tmp_path, monkeypatch):
    source = tmp_path / "x.csv"
    source.write_text("x\n1\n", encoding="utf-8")
    real = tmp_path / "real-output"
    real.mkdir()
    alias = tmp_path / "alias-output"
    alias.symlink_to(real, target_is_directory=True)
    monkeypatch.setattr(executor, "executor_capability", lambda: (_ for _ in ()).throw(AssertionError("must reject path before probing Docker")))
    with pytest.raises(ValueError, match="parent may not be a symbolic link"):
        executor.run_analysis(source, alias / "new-output")
