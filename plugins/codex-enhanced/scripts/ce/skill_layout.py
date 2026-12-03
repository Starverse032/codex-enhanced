"""Conservative inventory of fully stock skills left by older CE installs.

No source, personal skills, other plugins, or separately copied workflows are
modified. Changed/ambiguous trees are reported for the operator to review.
"""
from __future__ import annotations

import hashlib
import re
import stat
from pathlib import Path

from . import MARKETPLACE_NAME, PLUGIN_NAME

# Exact bytes circulated by the v1.0.2 public/optimized snapshots. Normalize
# Windows checkout newlines, but never fuzzy-match contents or tree structure.
_STOCK = {
    "ce-deliver": (
        "714050ce0029d924f173965c35869c76276ffb26721551f36a8e9b78d40dcbc5",
        "26b114a830d08b44a84b953a62f547aa9517d63b535539e0432b1b0a5fa9939d",
    ),
    "ce-doctor": (
        "5759a232324704c6119fe074d2d44fc394ef5e1bb08efbef4b4be8d4f8067f78",
        "4f65fbb47ee507c3c3b166dc4d224b3b6fafa8d59d0af7175b20be02fdd40e8c",
    ),
    "ce-recover": (
        "a9166795b182439b1e8e90a833a9a3368efb1253615067ea59b04f02e5da3d7e",
        "cbfc09e62fbf51b0d8ed2e8bb969a30ee7e84a45b636dafd34179d37e6d71df3",
    ),
    "ce-setup": (
        "451f344049188089a4c43a1b6d7bd2df4c5c07e2c9fc270a3e6dd25f0fb4ae48",
        "1521cb56295f18217c327b4b45aaa0c742a9d7efa5448ecdcce655de11cc5a67",
    ),
}
CE_SKILLS = tuple(sorted(_STOCK))
_CACHE = Path("plugins", "cache", MARKETPLACE_NAME, PLUGIN_NAME)
_VERSION_DIR = re.compile(r"\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.+-]+)?")


def _safe_info(path: Path):
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or (
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    ):
        raise ValueError("link or reparse point")
    return info


def _stock_files(skill: Path) -> list[Path] | None:
    if tuple(sorted(p.name for p in skill.iterdir())) != ("SKILL.md", "agents"):
        return None
    agents = skill / "agents"
    if not stat.S_ISDIR(_safe_info(agents).st_mode):
        return None
    if tuple(p.name for p in agents.iterdir()) != ("openai.yaml",):
        return None
    files = [skill / "SKILL.md", agents / "openai.yaml"]
    for path, expected in zip(files, _STOCK[skill.name]):
        info = _safe_info(path)
        if not stat.S_ISREG(info.st_mode) or info.st_size > 16 * 1024:
            return None
        if hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest() != expected:
            return None
    return files


def inspect_cached_skills(home: Path) -> dict:
    """Read only this marketplace/plugin cache, and never follow a linked segment."""
    result = {"stock": [], "retained": []}
    cur = home

    def retain(path: Path, reason: str):
        result["retained"].append({"path": path.relative_to(home).as_posix(), "reason": reason})

    try:
        for part in _CACHE.parts:
            cur = cur / part
            if not stat.S_ISDIR(_safe_info(cur).st_mode):
                retain(cur, "linked_or_inaccessible")
                return result
        versions = sorted(cur.iterdir())
    except FileNotFoundError:
        return result
    except (OSError, ValueError):
        retain(cur, "linked_or_inaccessible")
        return result

    for version in versions:
        if not _VERSION_DIR.fullmatch(version.name):
            continue
        skills = version / "skills"
        try:
            if not stat.S_ISDIR(_safe_info(version).st_mode):
                continue
            if not stat.S_ISDIR(_safe_info(skills).st_mode):
                retain(skills, "linked_or_inaccessible")
                continue
            children = sorted(skills.iterdir())
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            retain(skills, "linked_or_inaccessible")
            continue
        for skill in children:
            if skill.name not in _STOCK:
                retain(skill, "not_stock_ce_skill")
                continue
            try:
                if not stat.S_ISDIR(_safe_info(skill).st_mode):
                    retain(skill, "linked_or_inaccessible")
                    continue
                files = _stock_files(skill)
            except (OSError, ValueError):
                retain(skill, "linked_or_inaccessible")
                continue
            if files is None:
                retain(skill, "modified_or_has_extra_files")
            else:
                result["stock"].extend(path.relative_to(home).as_posix() for path in files)
    return result
