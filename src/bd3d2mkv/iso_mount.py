from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

_LOOP_RE = re.compile(r"\bas\s+(/dev/loop\d+)\.?$")
_MOUNT_RE = re.compile(r"\bat\s+(.+?)\.?$")


class SourceError(RuntimeError):
    """Raised when a Blu-ray ISO or BDMV directory cannot be opened or mounted."""


def _c_locale_env() -> dict[str, str]:
    env = dict(os.environ)
    env["LC_ALL"] = "C"
    return env


def _validate_bdmv_dir(candidate: Path) -> Path:
    if (candidate / "PLAYLIST").is_dir() and (candidate / "STREAM").is_dir():
        return candidate
    nested = candidate / "BDMV"
    if (nested / "PLAYLIST").is_dir() and (nested / "STREAM").is_dir():
        return nested
    raise SourceError(f"Not a valid Blu-ray structure (missing BDMV/PLAYLIST or STREAM): {candidate}")


def _run_cmd(cmd: list[str], action: str) -> str:
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, check=False, env=_c_locale_env()
        )
    except OSError as exc:
        raise SourceError(f"Failed to {action}: {exc}") from exc
    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or f"exit {proc.returncode}"
        raise SourceError(f"Failed to {action}: {detail}")
    return proc.stdout.strip()


def _cleanup_warn(cmd: list[str], action: str) -> None:
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, check=False, env=_c_locale_env()
        )
    except OSError as exc:
        print(f"Warning: failed to {action}: {exc}", file=sys.stderr)
        return
    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or f"exit {proc.returncode}"
        print(f"Warning: failed to {action}: {detail}", file=sys.stderr)


@contextmanager
def _mount_iso_root(iso_path: Path) -> Iterator[Path]:
    mnt_dir = Path(tempfile.mkdtemp(prefix="bd3d2mkv_mnt_"))
    mounted = False
    try:
        _run_cmd(["mount", "-t", "udf", "-o", "loop,ro", str(iso_path), str(mnt_dir)], "mount ISO")
        mounted = True
        yield _validate_bdmv_dir(mnt_dir)
    finally:
        if mounted:
            _cleanup_warn(["umount", str(mnt_dir)], f"unmount {mnt_dir}")
        try:
            mnt_dir.rmdir()
        except OSError as exc:
            print(f"Warning: failed to remove mount directory {mnt_dir}: {exc}", file=sys.stderr)


@contextmanager
def _mount_iso_udisks(iso_path: Path) -> Iterator[Path]:
    loop_dev: str | None = None
    mounted = False
    try:
        setup_out = _run_cmd(
            ["udisksctl", "loop-setup", "-r", "-f", str(iso_path)],
            "set up loop device via udisksctl",
        )
        loop_match = _LOOP_RE.search(setup_out)
        if not loop_match:
            raise SourceError(f"Could not parse loop device from udisksctl output: {setup_out}")
        loop_dev = loop_match.group(1)

        mount_out = _run_cmd(
            ["udisksctl", "mount", "-b", loop_dev],
            f"mount {loop_dev} via udisksctl",
        )
        mounted = True
        mount_match = _MOUNT_RE.search(mount_out)
        if not mount_match:
            raise SourceError(f"Could not parse mount path from udisksctl output: {mount_out}")
        yield _validate_bdmv_dir(Path(mount_match.group(1).strip()))
    finally:
        if loop_dev is not None:
            if mounted:
                _cleanup_warn(["udisksctl", "unmount", "-b", loop_dev], f"unmount {loop_dev}")
            _cleanup_warn(["udisksctl", "loop-delete", "-b", loop_dev], f"delete {loop_dev}")


@contextmanager
def open_bdmv_source(source: Path) -> Iterator[Path]:
    if not source.exists():
        raise SourceError(f"Input path does not exist: {source}")

    if source.is_dir():
        yield _validate_bdmv_dir(source)
        return

    if not source.is_file():
        raise SourceError(f"Input path is neither a file nor a directory: {source}")

    if os.geteuid() == 0:
        with _mount_iso_root(source) as bdmv_dir:
            yield bdmv_dir
    else:
        with _mount_iso_udisks(source) as bdmv_dir:
            yield bdmv_dir
