"""Registration and immutable snapshots for the local ARS and Nature skills."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
from typing import Any


SKILL_ROOTS = (
    Path("/Users/lixinan/.codex/skills"),
    Path("/Users/lixinan/.agents/skills"),
)
ARS_NAME = "academic-research-suite"
NATURE_PREFIX = "nature-"
NATURE_STAGE_NAMES = {
    "nature-academic-search", "nature-literature-pipeline", "nature-reader", "nature-paper-card",
    "nature-ref-verifier", "nature-statistics", "nature-figure", "nature-writing", "nature-polishing",
    "nature-data", "nature-reviewer", "nature-response", "nature-shared",
}
# Keep the snapshot metadata name distinct from source packages' ordinary
# ``manifest.json`` files on case-insensitive filesystems (notably macOS).
SNAPSHOT_MANIFEST = ".research-agent-snapshot.json"
STAGE_SKILLS = {
    "S1": [ARS_NAME],
    "S2": ["nature-academic-search", "nature-reader", "nature-paper-card", "nature-ref-verifier"],
    "S3": [ARS_NAME, "nature-statistics"],
    "S4": [ARS_NAME],
    "S5": ["nature-statistics", "nature-figure"],
    "S6": ["nature-writing", "nature-polishing", "nature-data"],
    "S7": ["nature-reviewer", "nature-response", "nature-ref-verifier"],
}


def _skill_dirs() -> list[Path]:
    found: dict[str, Path] = {}
    for root in SKILL_ROOTS:
        if not root.is_dir():
            continue
        for directory in root.iterdir():
            if not directory.is_dir() or directory.is_symlink() or not (directory / "SKILL.md").is_file():
                continue
            if directory.name == ARS_NAME or directory.name in NATURE_STAGE_NAMES:
                found.setdefault(directory.name, directory)
    return sorted(found.values(), key=lambda path: path.name)


def _manifest(root: Path) -> tuple[list[dict[str, Any]], str]:
    entries: list[dict[str, Any]] = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError(f"skill package contains symbolic link: {path}")
        if path.is_dir():
            continue
        if path == root / SNAPSHOT_MANIFEST:
            continue
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError(f"skill package contains a non-regular or multiply linked file: {path}")
        relative = path.relative_to(root).as_posix()
        data = path.read_bytes()
        entries.append({"path": relative, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    encoded = json.dumps(entries, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return entries, hashlib.sha256(encoded).hexdigest()


def list_skills() -> list[dict[str, Any]]:
    """List only the allowlisted local skill packages."""

    result = []
    for directory in _skill_dirs():
        files, package_hash = _manifest(directory)
        licenses = [entry["path"] for entry in files if Path(entry["path"]).name.lower().startswith(("license", "copying", "notice"))]
        result.append({
            "name": directory.name,
            "root": str(directory),
            "entrypoint": str(directory / "SKILL.md"),
            "file_count": len(files),
            "sha256": package_hash,
            "license_files": licenses,
            "complete_package": True,
            "shared_dependencies": ["nature-shared"] if directory.name.startswith(NATURE_PREFIX) and directory.name != "nature-shared" and any(p.name == "nature-shared" for p in _skill_dirs()) else [],
        })
    return result


def _safe_destination(destination: str | Path) -> Path:
    path = Path(destination).expanduser()
    if path.is_symlink():
        raise ValueError("snapshot destination may not be a symbolic link")
    for parent in path.absolute().parents:
        if parent.is_symlink() and parent not in {Path("/var"), Path("/tmp")}:
            raise ValueError("snapshot destination parent may not be a symbolic link")
    if path.exists() and not path.is_dir():
        raise ValueError("snapshot destination must be a directory")
    return path


def _snapshot_target(name: str, destination: Path) -> Path:
    """Resolve either a bundle path or a snapshot-root path."""
    if destination.name == name:
        return destination
    return destination / name


def snapshot_skill(name: str, destination: str | Path) -> dict[str, Any]:
    """Copy a complete allowlisted package into a create-once snapshot."""

    source = next((path for path in _skill_dirs() if path.name == name), None)
    if source is None:
        raise ValueError(f"skill is not allowlisted or not installed: {name}")
    _manifest(source)  # reject symlinks and other non-file package members early
    destination_path = _safe_destination(destination)
    target = _snapshot_target(name, destination_path)
    if target.exists():
        if not target.is_dir() or any(target.iterdir()):
            raise FileExistsError("snapshot destination must be empty for immutability")
        target.rmdir()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix="skill-snapshot-", dir=str(target.parent)))
    try:
        package = temporary / name
        shutil.copytree(source, package, symlinks=False)
        shared_source = next((item for item in _skill_dirs() if item.name == "nature-shared"), None)
        if name.startswith(NATURE_PREFIX) and name != "nature-shared" and shared_source is not None:
            shutil.copytree(shared_source, package / ".shared" / "nature-shared", symlinks=False)
        files, package_hash = _manifest(package)
        complete = not name.startswith(NATURE_PREFIX) or name == "nature-shared" or (package / ".shared" / "nature-shared" / "SKILL.md").is_file()
        manifest = {
            "schema": "skill-snapshot-v1",
            "name": name,
            "source": str(source),
            "package_sha256": package_hash,
            "files": files,
            "complete_package": complete,
            "shared_dependencies": ["nature-shared"] if name.startswith(NATURE_PREFIX) and name != "nature-shared" else [],
            "shared_package_sha256": _manifest(package / ".shared" / "nature-shared")[1] if complete and (package / ".shared" / "nature-shared").is_dir() else None,
        }
        (package / SNAPSHOT_MANIFEST).write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        # One rename publishes the full bundle, including shared dependencies.
        os.replace(package, target)
        return {"name": name, "destination": str(target), "manifest": manifest, "sha256": package_hash}
    finally:
        shutil.rmtree(temporary, ignore_errors=True)


def _find_snapshot_skill(root: Path, name: str) -> tuple[Path, Path] | None:
    candidate = root / name
    if (candidate / "SKILL.md").is_file():
        return candidate, candidate
    nested = candidate / "skill"
    if (nested / "SKILL.md").is_file():
        return candidate, nested
    return None


def _verify_snapshot(bundle: Path, skill_dir: Path, name: str) -> tuple[bool, str | None, str | None]:
    manifest_path = bundle / SNAPSHOT_MANIFEST
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        files, package_hash = _manifest(bundle)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        return False, f"tampered snapshot {name}: {exc}", None
    if manifest.get("name") != name or manifest.get("package_sha256") != package_hash or manifest.get("files") != files:
        return False, f"tampered snapshot {name}: manifest hash or file list mismatch", None
    if manifest.get("shared_dependencies"):
        shared = bundle / ".shared" / "nature-shared"
        if not shared.is_dir() or not (shared / "SKILL.md").is_file():
            return False, f"incomplete snapshot {name}: missing nature-shared", None
        if manifest.get("shared_package_sha256") != _manifest(shared)[1]:
            return False, f"tampered shared dependency for {name}", None
    return True, None, package_hash


def stage_instructions(stage: str, snapshot_root: str | Path) -> dict[str, Any]:
    """Assemble bounded stage guidance from actual snapshotted skill packages."""

    if stage not in STAGE_SKILLS:
        raise ValueError(f"unknown stage: {stage}")
    root = Path(snapshot_root).expanduser().resolve()
    if not root.is_dir():
        raise ValueError("snapshot root is not a directory")
    selected = []
    warnings: list[str] = ["instructions_only: this function does not execute skill tools or grant permissions"]
    fragments: list[str] = []
    for name in STAGE_SKILLS[stage]:
        found = _find_snapshot_skill(root, name)
        if found is None:
            warnings.append(f"missing snapshot dependency: {name}")
            continue
        bundle, package = found
        verified, issue, package_hash = _verify_snapshot(bundle, package, name)
        if not verified:
            warnings.append(issue or f"unavailable snapshot: {name}")
            continue
        skill_path = package / "SKILL.md"
        try:
            skill_text = skill_path.read_text(encoding="utf-8")
        except OSError as exc:
            warnings.append(f"unreadable skill package {name}: {exc}")
            continue
        files, _ = _manifest(bundle)
        selected.append({"name": name, "path": str(package), "sha256": package_hash, "file_count": len(files), "bundle": str(bundle)})
        # Keep actual method/template text available to the scheduler without
        # claiming that the skill's external tools have run.
        fragments.append(f"## {name}\n{skill_text}")
    if not selected:
        warnings.append("no stage skill package is available")
    return {
        "instructions": "\n\n".join(fragments),
        "skills": selected,
        "warnings": warnings,
        "stage": stage,
        "execution_mode": "instructions_only",
    }
