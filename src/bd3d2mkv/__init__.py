"""Convert Blu-ray 3D (MVC) discs and ISOs to 10-bit HEVC Over-Under MKV."""

from __future__ import annotations

import subprocess
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _normalize_version(raw: str) -> str:
    for line in raw.splitlines():
        text = line.strip()
        if not text:
            continue
        if len(text) >= 2 and text[0] in ("v", "V") and text[1].isdigit():
            return text[1:]
        return text
    return ""


def resolve_version(repo_root: Path | None = None) -> str:
    root = _REPO_ROOT if repo_root is None else repo_root
    version_file = root / "VERSION"
    if version_file.is_file():
        try:
            text = _normalize_version(version_file.read_text(encoding="utf-8"))
        except OSError:
            text = ""
        if text:
            return text

    if (root / ".git").exists():
        try:
            proc = subprocess.run(
                ["git", "-C", str(root), "describe", "--tags", "--always"],
                capture_output=True,
                text=True,
                timeout=2,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return "dev"
        if proc.returncode == 0:
            text = _normalize_version(proc.stdout)
            if text:
                return text

    return "dev"


__version__ = resolve_version()
