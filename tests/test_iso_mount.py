from __future__ import annotations

import contextlib
import io
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bd3d2mkv.iso_mount import SourceError, open_bdmv_source


def _make_bdmv(root: Path) -> Path:
    bdmv = root / "BDMV"
    (bdmv / "PLAYLIST").mkdir(parents=True)
    (bdmv / "STREAM").mkdir(parents=True)
    return bdmv


class IsoMountTests(unittest.TestCase):
    def test_accepts_disc_root_and_direct_bdmv_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bdmv = _make_bdmv(root)
            with open_bdmv_source(root) as resolved:
                self.assertEqual(resolved, bdmv)
            with open_bdmv_source(bdmv) as resolved:
                self.assertEqual(resolved, bdmv)

    def test_rejects_missing_and_invalid_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.iso"
            with self.assertRaises(SourceError):
                with open_bdmv_source(missing):
                    pass
            with self.assertRaises(SourceError):
                with open_bdmv_source(Path(tmp)):
                    pass

    def test_rootless_udisksctl_uses_c_locale_and_handles_path_with_at(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            iso = Path(tmp) / "movie.iso"
            iso.write_bytes(b"iso")
            mnt_dir = Path(tmp) / "media at home"
            _make_bdmv(mnt_dir)

            calls: list[list[str]] = []
            envs: list[dict[str, str]] = []

            def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
                calls.append(cmd)
                env = kwargs.get("env")
                assert isinstance(env, dict)
                envs.append(env)
                if cmd[:2] == ["udisksctl", "loop-setup"]:
                    return subprocess.CompletedProcess(
                        cmd, 0, f"Mapped file {iso} as /dev/loop7.\n", ""
                    )
                if cmd[:2] == ["udisksctl", "mount"]:
                    return subprocess.CompletedProcess(
                        cmd, 0, f"Mounted /dev/loop7 at {mnt_dir}\n", ""
                    )
                return subprocess.CompletedProcess(cmd, 0, "", "")

            with (
                mock.patch("bd3d2mkv.iso_mount.os.geteuid", return_value=1000),
                mock.patch("bd3d2mkv.iso_mount.subprocess.run", side_effect=fake_run),
            ):
                with open_bdmv_source(iso) as resolved:
                    self.assertEqual(resolved, mnt_dir / "BDMV")

            self.assertTrue(all(e.get("LC_ALL") == "C" for e in envs))
            self.assertEqual(
                calls,
                [
                    ["udisksctl", "loop-setup", "-r", "-f", str(iso)],
                    ["udisksctl", "mount", "-b", "/dev/loop7"],
                    ["udisksctl", "unmount", "-b", "/dev/loop7"],
                    ["udisksctl", "loop-delete", "-b", "/dev/loop7"],
                ],
            )

    def test_rootless_udisksctl_warns_on_cleanup_failure_and_deletes_loop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            iso = Path(tmp) / "movie.iso"
            iso.write_bytes(b"iso")
            stderr = io.StringIO()

            def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
                if cmd[:2] == ["udisksctl", "loop-setup"]:
                    return subprocess.CompletedProcess(
                        cmd, 0, f"Mapped file {iso} as /dev/loop9.\n", ""
                    )
                if cmd[:2] == ["udisksctl", "mount"]:
                    return subprocess.CompletedProcess(cmd, 1, "", "permission denied")
                if cmd[:2] == ["udisksctl", "loop-delete"]:
                    return subprocess.CompletedProcess(cmd, 1, "", "device busy")
                return subprocess.CompletedProcess(cmd, 0, "", "")

            with (
                mock.patch("bd3d2mkv.iso_mount.os.geteuid", return_value=1000),
                mock.patch("bd3d2mkv.iso_mount.subprocess.run", side_effect=fake_run),
                contextlib.redirect_stderr(stderr),
            ):
                with self.assertRaises(SourceError):
                    with open_bdmv_source(iso):
                        pass

            self.assertIn("device busy", stderr.getvalue())

    def test_rootless_udisksctl_handles_missing_binary_and_bad_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            iso = Path(tmp) / "movie.iso"
            iso.write_bytes(b"iso")
            with (
                mock.patch("bd3d2mkv.iso_mount.os.geteuid", return_value=1000),
                mock.patch("bd3d2mkv.iso_mount.subprocess.run", side_effect=FileNotFoundError("no udisksctl")),
            ):
                with self.assertRaises(SourceError):
                    with open_bdmv_source(iso):
                        pass

            bad = subprocess.CompletedProcess(["udisksctl"], 0, "unexpected text", "")
            with (
                mock.patch("bd3d2mkv.iso_mount.os.geteuid", return_value=1000),
                mock.patch("bd3d2mkv.iso_mount.subprocess.run", return_value=bad),
            ):
                with self.assertRaises(SourceError):
                    with open_bdmv_source(iso):
                        pass

    def test_root_mount_and_unmount_cleans_up_temp_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            iso = Path(tmp) / "movie.iso"
            iso.write_bytes(b"iso")
            calls: list[list[str]] = []
            created_mnt: Path | None = None

            def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
                nonlocal created_mnt
                calls.append(cmd)
                if cmd[0] == "mount":
                    created_mnt = Path(cmd[-1])
                    _make_bdmv(created_mnt)
                elif cmd[0] == "umount" and created_mnt is not None:
                    (created_mnt / "BDMV" / "PLAYLIST").rmdir()
                    (created_mnt / "BDMV" / "STREAM").rmdir()
                    (created_mnt / "BDMV").rmdir()
                return subprocess.CompletedProcess(cmd, 0, "", "")

            with (
                mock.patch("bd3d2mkv.iso_mount.os.geteuid", return_value=0),
                mock.patch("bd3d2mkv.iso_mount.subprocess.run", side_effect=fake_run),
            ):
                with open_bdmv_source(iso) as resolved:
                    assert created_mnt is not None
                    self.assertEqual(resolved, created_mnt / "BDMV")

            assert created_mnt is not None
            self.assertFalse(created_mnt.exists())
            self.assertEqual(calls[0][:4], ["mount", "-t", "udf", "-o"])
            self.assertEqual(calls[1], ["umount", str(created_mnt)])

    def test_rootless_udisksctl_unmounts_and_deletes_on_unparseable_mount_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            iso = Path(tmp) / "movie.iso"
            iso.write_bytes(b"iso")
            calls: list[list[str]] = []

            def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
                calls.append(cmd)
                if cmd[:2] == ["udisksctl", "loop-setup"]:
                    return subprocess.CompletedProcess(
                        cmd, 0, f"Mapped file {iso} as /dev/loop5.\n", ""
                    )
                if cmd[:2] == ["udisksctl", "mount"]:
                    return subprocess.CompletedProcess(cmd, 0, "unexpected mount output", "")
                return subprocess.CompletedProcess(cmd, 0, "", "")

            with (
                mock.patch("bd3d2mkv.iso_mount.os.geteuid", return_value=1000),
                mock.patch("bd3d2mkv.iso_mount.subprocess.run", side_effect=fake_run),
            ):
                with self.assertRaises(SourceError):
                    with open_bdmv_source(iso):
                        pass

            self.assertEqual(calls[-2], ["udisksctl", "unmount", "-b", "/dev/loop5"])
            self.assertEqual(calls[-1], ["udisksctl", "loop-delete", "-b", "/dev/loop5"])

    def test_rootless_udisksctl_anchors_loop_device_regex_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            iso = Path(tmp) / "movie.iso"
            iso.write_bytes(b"iso")
            mnt_dir = Path(tmp) / "mnt"
            _make_bdmv(mnt_dir)
            calls: list[list[str]] = []

            def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
                calls.append(cmd)
                if cmd[:2] == ["udisksctl", "loop-setup"]:
                    return subprocess.CompletedProcess(
                        cmd,
                        0,
                        "Mapped file /tmp/foo as /dev/loop99.iso as /dev/loop7.\n",
                        "",
                    )
                if cmd[:2] == ["udisksctl", "mount"]:
                    return subprocess.CompletedProcess(cmd, 0, f"Mounted /dev/loop7 at {mnt_dir}\n", "")
                return subprocess.CompletedProcess(cmd, 0, "", "")

            with (
                mock.patch("bd3d2mkv.iso_mount.os.geteuid", return_value=1000),
                mock.patch("bd3d2mkv.iso_mount.subprocess.run", side_effect=fake_run),
            ):
                with open_bdmv_source(iso) as resolved:
                    self.assertEqual(resolved, mnt_dir / "BDMV")

            self.assertEqual(calls[1], ["udisksctl", "mount", "-b", "/dev/loop7"])


if __name__ == "__main__":
    unittest.main()
