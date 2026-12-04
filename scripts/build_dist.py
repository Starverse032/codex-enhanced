#!/usr/bin/env python3
"""Validate Codex Enhanced plugin package and build distributable zip + sha256."""
from __future__ import annotations

import hashlib
import json
import sys
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
PLUGIN_DIR = REPO_ROOT / "plugins" / "codex-enhanced"
DIST_DIR = REPO_ROOT / "dist"


def validate_package() -> str:
    manifest_path = PLUGIN_DIR / "plugin.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    version = manifest["version"]
    name = manifest["name"]
    assert name == "codex-enhanced", f"unexpected plugin name: {name}"
    assert (REPO_ROOT / ".agents" / "plugins" / "marketplace.json").is_file()
    assert (PLUGIN_DIR / "hooks" / "hooks.json").is_file()
    assert (PLUGIN_DIR / "config" / "defaults.json").is_file()
    assert (PLUGIN_DIR / "assets" / "icon.png").is_file()
    assert (PLUGIN_DIR / "assets" / "composer-icon.png").is_file()
    assert (PLUGIN_DIR / "scripts" / "ce_hook.py").is_file()
    assert (PLUGIN_DIR / "scripts" / "ce_cli.py").is_file()
    portable = json.loads((PLUGIN_DIR / "mcp.json").read_text(encoding="utf-8"))
    assert set(portable["mcpServers"]) == {"ce_evidence"}
    evidence = portable["mcpServers"]["ce_evidence"]
    assert evidence["type"] == "stdio"
    assert evidence["args"] == ["-I", "-B", "${PLUGIN_ROOT}/scripts/ce_evidence_mcp.py", "--native"]
    assert (PLUGIN_DIR / "scripts" / "ce_evidence_mcp.py").is_file()
    assert (PLUGIN_DIR / "scripts" / "ce" / "evidence_binding.py").is_file()
    assert not (PLUGIN_DIR / "skills").exists(), "automatic CE skill directory"
    assert "onboardingSkill" not in manifest.get("extensions", {}).get("com.openai", {}), "automatic CE onboarding"
    for skill in ("ce-setup", "ce-deliver", "ce-recover", "ce-doctor"):
        assert (PLUGIN_DIR / "manual-skills" / skill / "SKILL.md").is_file(), f"missing skill {skill}"
        assert (PLUGIN_DIR / "manual-skills" / skill / "agents" / "openai.yaml").is_file(), f"missing openai.yaml for {skill}"
    return f"{name}-{version}"


def build_zip() -> Path:
    stem = validate_package()
    DIST_DIR.mkdir(parents=True, exist_ok=True)
    zip_path = DIST_DIR / f"{stem}.zip"
    sha_path = DIST_DIR / f"{stem}.zip.sha256"

    include_roots = [
        REPO_ROOT / ".agents" / "plugins" / "marketplace.json",
        REPO_ROOT / "LICENSE",
        REPO_ROOT / "CHANGELOG.md",
    ]
    include_roots.extend(sorted((REPO_ROOT / "docs").glob("*.md")))
    if (REPO_ROOT / "README.md").is_file():
        include_roots.append(REPO_ROOT / "README.md")

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for file_path in include_roots:
            zf.write(file_path, file_path.relative_to(REPO_ROOT).as_posix())
        for sub_dir in (PLUGIN_DIR, REPO_ROOT / "scripts"):
            for item in sorted(sub_dir.rglob("*")):
                if (
                    item.is_dir()
                    or item.is_symlink()
                    or "__pycache__" in item.parts
                    or item.suffix in {".pyc", ".pyo", ".bak", ".tmp"}
                    or ".sqlite3" in item.name
                ):
                    continue
                zf.write(item, item.relative_to(REPO_ROOT).as_posix())

    digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    sha_path.write_text(f"{digest}  {zip_path.name}\n", encoding="utf-8")
    print(f"Built {zip_path} (sha256: {digest})")
    return zip_path


if __name__ == "__main__":
    build_zip()
