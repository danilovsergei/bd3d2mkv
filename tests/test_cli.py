from __future__ import annotations

import contextlib
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bd3d2mkv import resolve_version
from bd3d2mkv.cli import _is_executable_file, default_output_path, main
from bd3d2mkv.mpls import Chapter, PlayItem, Playlist3D, StreamInfo


def _pl() -> Playlist3D:
    return Playlist3D(
        name="00000.mpls",
        mvc_base_view_r=False,
        play_items=(
            PlayItem(
                "00000.m2ts",
                "00001.m2ts",
                0,
                90000,
                (StreamInfo(0x1100, 0x81, "rus"),),
                (StreamInfo(0x1200, 0x90, "rus"),),
            ),
        ),
        chapters=(Chapter(1, 0, 90000),),
    )


class CliTests(unittest.TestCase):
    def test_default_output_path_reflects_mode_and_bdmv_parent(self) -> None:
        src = Path("/movies/Ralph.iso")
        self.assertEqual(default_output_path(src, "full-ou"), Path("/movies/Ralph.3D-OU-4K.mkv"))
        self.assertEqual(default_output_path(src, "half-ou"), Path("/movies/Ralph.3D-hOU.mkv"))
        bdmv = Path("/movies/RalphDisc/BDMV")
        self.assertEqual(
            default_output_path(bdmv, "full-ou"), Path("/movies/RalphDisc.3D-OU-4K.mkv")
        )

    def test_rejects_out_of_range_cq(self) -> None:
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            rc = main(["/movies/Ralph.iso", "--cq", "60"])
        self.assertEqual(rc, 2)
        self.assertIn("0 and 51", stderr.getvalue())

    def test_is_executable_file_requires_exec_bit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "helper"
            p.write_bytes(b"#!/bin/sh\n")
            p.chmod(0o644)
            self.assertFalse(_is_executable_file(p))
            p.chmod(0o755)
            self.assertTrue(_is_executable_file(p))

    def test_info_prints_playlist_details_without_converting(self) -> None:
        stdout = io.StringIO()
        with (
            mock.patch("bd3d2mkv.cli.open_bdmv_source") as fake_open,
            mock.patch("bd3d2mkv.cli.find_3d_playlists", return_value=[_pl()]),
            mock.patch("bd3d2mkv.cli.convert_playlist") as fake_convert,
            contextlib.redirect_stdout(stdout),
        ):
            fake_open.return_value.__enter__.return_value = Path("/disc/BDMV")
            rc = main(["/movies/Ralph.iso", "--info"])

        self.assertEqual(rc, 0)
        fake_convert.assert_not_called()
        out = stdout.getvalue()
        self.assertIn("00000.mpls", out)
        self.assertIn("left-is-base", out)
        self.assertIn("rus", out)

    def test_refuses_to_overwrite_existing_output_without_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_file = Path(tmp) / "out.mkv"
            out_file.write_bytes(b"existing")
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                rc = main(["/movies/Ralph.iso", "-o", str(out_file)])
        self.assertEqual(rc, 1)
        self.assertIn("--overwrite", stderr.getvalue())

    def test_reports_actionable_hint_when_helper_binary_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_file = Path(tmp) / "out.mkv"
            stderr = io.StringIO()
            with (
                mock.patch("bd3d2mkv.cli._resolve_pipe_bin", return_value=None),
                contextlib.redirect_stderr(stderr),
            ):
                rc = main(["/movies/Ralph.iso", "-o", str(out_file)])
        self.assertEqual(rc, 1)
        self.assertIn("make", stderr.getvalue())

    def test_default_output_path_resolves_relative_bdmv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            disc = Path(tmp).resolve() / "RalphDisc"
            (disc / "BDMV").mkdir(parents=True)
            prev = Path.cwd()
            os.chdir(disc)
            try:
                got = default_output_path(Path("BDMV"), "full-ou")
            finally:
                os.chdir(prev)
            self.assertEqual(got, disc.parent / "RalphDisc.3D-OU-4K.mkv")

    def test_rejects_directory_output_even_with_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                rc = main(["/movies/Ralph.iso", "-o", tmp, "--overwrite"])
            self.assertEqual(rc, 1)
            self.assertIn("directory", stderr.getvalue())

    def test_reports_missing_decoder_hint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_file = Path(tmp) / "out.mkv"
            stderr = io.StringIO()
            with (
                mock.patch("bd3d2mkv.cli._resolve_pipe_bin", return_value=Path("/bin/pipe")),
                mock.patch("bd3d2mkv.cli._resolve_decoder_bin", return_value=None),
                contextlib.redirect_stderr(stderr),
            ):
                rc = main(["/movies/Ralph.iso", "-o", str(out_file)])
            self.assertEqual(rc, 1)
            self.assertIn("make decoder", stderr.getvalue())

    def test_overwrite_flag_allows_replacing_existing_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_file = Path(tmp) / "out.mkv"
            out_file.write_bytes(b"existing")
            stdout = io.StringIO()
            with (
                mock.patch("bd3d2mkv.cli._resolve_pipe_bin", return_value=Path("/bin/pipe")),
                mock.patch("bd3d2mkv.cli._resolve_decoder_bin", return_value=Path("/bin/dec")),
                mock.patch("bd3d2mkv.cli.detect_encoder", return_value="libx265"),
                mock.patch("bd3d2mkv.cli.open_bdmv_source") as fake_open,
                mock.patch("bd3d2mkv.cli.select_playlist", return_value=_pl()),
                mock.patch("bd3d2mkv.cli.convert_playlist") as fake_convert,
                contextlib.redirect_stdout(stdout),
            ):
                fake_open.return_value.__enter__.return_value = Path("/disc/BDMV")
                rc = main(["/movies/Ralph.iso", "-o", str(out_file), "--overwrite"])
            self.assertEqual(rc, 0)
            fake_convert.assert_called_once()

    def test_catches_oserror_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_file = Path(tmp) / "out.mkv"
            stderr = io.StringIO()
            with (
                mock.patch("bd3d2mkv.cli._resolve_pipe_bin", return_value=Path("/bin/pipe")),
                mock.patch("bd3d2mkv.cli._resolve_decoder_bin", return_value=Path("/bin/dec")),
                mock.patch("bd3d2mkv.cli.detect_encoder", return_value="libx265"),
                mock.patch("bd3d2mkv.cli.open_bdmv_source") as fake_open,
                mock.patch("bd3d2mkv.cli.select_playlist", return_value=_pl()),
                mock.patch("bd3d2mkv.cli.convert_playlist", side_effect=OSError("disk full")),
                contextlib.redirect_stderr(stderr),
            ):
                fake_open.return_value.__enter__.return_value = Path("/disc/BDMV")
                rc = main(["/movies/Ralph.iso", "-o", str(out_file)])
            self.assertEqual(rc, 1)
            self.assertIn("disk full", stderr.getvalue())

    def test_reports_explicit_error_for_invalid_decoder_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_file = Path(tmp) / "out.mkv"
            stderr = io.StringIO()
            with (
                mock.patch("bd3d2mkv.cli._resolve_pipe_bin", return_value=Path("/bin/pipe")),
                contextlib.redirect_stderr(stderr),
            ):
                rc = main(["/movies/Ralph.iso", "-o", str(out_file), "--decoder", "/no/such/dec"])
            self.assertEqual(rc, 1)
            self.assertIn("--decoder path is not an executable file", stderr.getvalue())


class VersionTests(unittest.TestCase):
    def test_reads_version_file_and_strips_leading_v(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "VERSION").write_text("v1.2.3\n", encoding="utf-8")
            self.assertEqual(resolve_version(Path(tmp)), "1.2.3")

    def test_falls_back_to_git_describe_when_git_present(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".git").mkdir()
            fake = subprocess.CompletedProcess(
                args=["git"], returncode=0, stdout="v1.1.0-2-gabcdef0\n", stderr=""
            )
            with mock.patch("bd3d2mkv.subprocess.run", return_value=fake) as run_mock:
                got = resolve_version(Path(tmp))
            self.assertEqual(got, "1.1.0-2-gabcdef0")
            run_mock.assert_called_once()

    def test_returns_dev_without_version_file_or_git(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch("bd3d2mkv.subprocess.run") as run_mock:
                got = resolve_version(Path(tmp))
            self.assertEqual(got, "dev")
            run_mock.assert_not_called()

    def test_returns_dev_when_git_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".git").mkdir()
            with mock.patch("bd3d2mkv.subprocess.run", side_effect=OSError("no git")):
                got = resolve_version(Path(tmp))
            self.assertEqual(got, "dev")


if __name__ == "__main__":
    unittest.main()
