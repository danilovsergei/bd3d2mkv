from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bd3d2mkv.mpls import Chapter, PlayItem, Playlist3D, StreamInfo
from bd3d2mkv.pipeline import (
    PipelineError,
    ProbedStream,
    build_encode_cmd,
    build_extract_audio_subs_cmd,
    build_filtergraph,
    convert_playlist,
    detect_encoder,
    probe_m2ts_streams,
)

_PIPE_BIN = Path(__file__).resolve().parents[1] / "bin" / "m2ts_mvc_pipe"


def _sample_playlist(multi: bool = False, right_base: bool = False) -> Playlist3D:
    audio = (
        StreamInfo(0x1100, 0x83, "eng", stream_type=1),
        StreamInfo(0x1101, 0x81, "rus", stream_type=1),
    )
    subs = (
        StreamInfo(0x1200, 0x90, "rus", stream_type=1),
        StreamInfo(0x1201, 0x90, "fra", stream_type=2),
    )
    items = [PlayItem("00000.m2ts", "00001.m2ts", 0, 90000, audio, subs)]
    if multi:
        items.append(PlayItem("00002.m2ts", "00003.m2ts", 0, 45000, audio, subs))
    return Playlist3D(
        name="00000.mpls",
        mvc_base_view_r=right_base,
        play_items=tuple(items),
        chapters=(Chapter(1, 0, 90000),),
    )


def _write_exec(path: Path, body: str) -> Path:
    path.write_text(f"#!/usr/bin/env python3\n{body}", encoding="utf-8")
    path.chmod(0o755)
    return path


class PipelineTests(unittest.TestCase):
    def test_build_filtergraph_uses_relative_crop_and_eye_order(self) -> None:
        full_l = build_filtergraph("full-ou", False, "hevc_nvenc")
        self.assertIn("crop=iw/2:ih:0:0,scale=3840:1080:flags=lanczos[t]", full_l)
        self.assertIn("crop=iw/2:ih:iw/2:0,scale=3840:1080:flags=lanczos[b]", full_l)
        self.assertTrue(full_l.endswith("vstack=inputs=2,setsar=1,format=p010le[v]"))

        half_r = build_filtergraph("half-ou", True, "libx265")
        self.assertIn("crop=iw/2:ih:iw/2:0,scale=1920:540:flags=lanczos[t]", half_r)
        self.assertIn("crop=iw/2:ih:0:0,scale=1920:540:flags=lanczos[b]", half_r)
        self.assertTrue(half_r.endswith("vstack=inputs=2,setsar=1,format=yuv420p10le[v]"))

    def test_detect_encoder_auto_falls_back_to_libx265(self) -> None:
        def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
            if "hevc_nvenc" in cmd:
                return subprocess.CompletedProcess(cmd, 1, "", "no nvenc")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with mock.patch("bd3d2mkv.pipeline.subprocess.run", side_effect=fake_run):
            self.assertEqual(detect_encoder("auto"), "libx265")
            with self.assertRaises(PipelineError):
                detect_encoder("hevc_nvenc")

    def test_probe_m2ts_streams_parses_audio_and_subtitle_pids(self) -> None:
        payload = json.dumps(
            {
                "streams": [
                    {"index": 0, "codec_type": "video", "id": "0x1011"},
                    {"index": 1, "codec_type": "audio", "id": "0x1100"},
                    {"index": 2, "codec_type": "audio", "id": "0x1100"},
                    {"index": 3, "codec_type": "audio", "id": "0x1101"},
                    {"index": 4, "codec_type": "subtitle", "id": "0x1200"},
                ]
            }
        )
        proc = subprocess.CompletedProcess(["ffprobe"], 0, payload, "")
        with mock.patch("bd3d2mkv.pipeline.subprocess.run", return_value=proc):
            got = probe_m2ts_streams(Path("/disc/BDMV/STREAM/00000.m2ts"))
        self.assertEqual(
            got,
            (
                ProbedStream(1, "audio", 0x1100),
                ProbedStream(2, "audio", 0x1100),
                ProbedStream(3, "audio", 0x1101),
                ProbedStream(4, "subtitle", 0x1200),
            ),
        )

    def test_build_extract_audio_subs_cmd_matches_truehd_dual_pid_and_skips_out_of_mux(self) -> None:
        pl = _sample_playlist(multi=False)
        probed = (
            ProbedStream(1, "audio", 0x1100),
            ProbedStream(2, "audio", 0x1100),
            ProbedStream(3, "audio", 0x1101),
            ProbedStream(4, "subtitle", 0x1200),
        )
        cmd = build_extract_audio_subs_cmd(
            "ffmpeg",
            Path("/disc/BDMV"),
            pl,
            None,
            Path("/tmp/meta.ffmeta"),
            Path("/tmp/as.mka"),
            probed,
        )
        pairs = list(zip(cmd, cmd[1:]))
        self.assertIn(("-metadata:s:a:0", "language=eng"), pairs)
        self.assertIn(("-metadata:s:a:1", "language=eng"), pairs)
        self.assertIn(("-metadata:s:a:2", "language=rus"), pairs)
        self.assertIn(("-metadata:s:s:0", "language=rus"), pairs)
        self.assertNotIn(("-metadata:s:s:1", "language=fra"), pairs)

    def test_build_encode_cmd_uses_y4m_rate_and_maps_all_mka_streams(self) -> None:
        cmd_nv = build_encode_cmd(
            "ffmpeg",
            Path("/tmp/as.mka"),
            Path("/out/.movie.mkv.part"),
            "full-ou",
            False,
            "hevc_nvenc",
            16,
        )
        self.assertNotIn("-r", cmd_nv)
        self.assertIn("1:a?", cmd_nv)
        self.assertIn("1:s?", cmd_nv)
        self.assertIn("stereo_mode=top_bottom", cmd_nv)
        self.assertIn("-cq", cmd_nv)

        cmd_x265 = build_encode_cmd(
            "ffmpeg",
            Path("/tmp/as.mka"),
            Path("/out/.movie.mkv.part"),
            "half-ou",
            True,
            "libx265",
            18,
        )
        self.assertIn("libx265", cmd_x265)
        self.assertIn("-crf", cmd_x265)

    def test_convert_playlist_streams_large_stderr_without_deadlock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bdmv = root / "BDMV"
            (bdmv / "STREAM").mkdir(parents=True)
            out_file = root / "movie.mkv"
            pl = _sample_playlist(multi=True)

            # Real subprocesses writing >128 KiB to stderr (exceeds Linux 64 KiB pipe buffer).
            fake_pipe = _write_exec(
                root / "pipe",
                "import sys\nsys.stderr.write('p' * 140000)\nsys.stdout.buffer.write(b'nal')\n",
            )
            fake_dec = _write_exec(
                root / "dec",
                "import sys\n_ = sys.stdin.buffer.read()\nsys.stderr.write('d' * 140000)\nsys.stdout.buffer.write(b'y4m')\n",
            )
            fake_ff = _write_exec(
                root / "ff",
                "import pathlib, sys\n"
                "out = pathlib.Path(sys.argv[-1])\n"
                "if out.suffix == '.mka':\n"
                "    out.write_bytes(b'mka')\n"
                "else:\n"
                "    _ = sys.stdin.buffer.read()\n"
                "    sys.stderr.write('e' * 140000)\n"
                "    out.write_bytes(b'mkv')\n",
            )

            convert_playlist(
                bdmv_dir=bdmv,
                playlist=pl,
                output_path=out_file,
                title="Movie",
                mode="full-ou",
                encoder="libx265",
                cq=16,
                pipe_bin=fake_pipe,
                decoder_bin=fake_dec,
                ffmpeg_bin=str(fake_ff),
                ffprobe_bin=sys.executable,
            )

            self.assertTrue(out_file.is_file())
            self.assertEqual(out_file.read_bytes(), b"mkv")
            self.assertFalse((root / ".movie.mkv.part").exists())

    def test_convert_playlist_reports_failing_stage_stderr_and_removes_part(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bdmv = root / "BDMV"
            (bdmv / "STREAM").mkdir(parents=True)
            out_file = root / "movie.mkv"

            fake_pipe = _write_exec(
                root / "pipe",
                "import sys\nsys.stderr.write('pipe failed detail')\nsys.exit(2)\n",
            )
            fake_dec = _write_exec(root / "dec", "import sys\n_ = sys.stdin.buffer.read()\n")
            fake_ff = _write_exec(
                root / "ff",
                "import pathlib, sys\n"
                "out = pathlib.Path(sys.argv[-1])\n"
                "if out.suffix == '.mka':\n"
                "    out.write_bytes(b'mka')\n"
                "else:\n"
                "    out.write_bytes(b'partial')\n",
            )

            with self.assertRaises(PipelineError) as ctx:
                convert_playlist(
                    bdmv_dir=bdmv,
                    playlist=_sample_playlist(),
                    output_path=out_file,
                    title="Movie",
                    mode="full-ou",
                    encoder="libx265",
                    cq=16,
                    pipe_bin=fake_pipe,
                    decoder_bin=fake_dec,
                    ffmpeg_bin=str(fake_ff),
                    ffprobe_bin=sys.executable,
                )

            self.assertIn("pipe failed detail", str(ctx.exception))
            self.assertFalse(out_file.exists())
            self.assertFalse((root / ".movie.mkv.part").exists())

    def test_convert_playlist_surfaces_extract_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bdmv = root / "BDMV"
            (bdmv / "STREAM").mkdir(parents=True)
            fake_ff = _write_exec(
                root / "ff",
                "import sys\nsys.stderr.write('extract boom')\nsys.exit(1)\n",
            )
            with self.assertRaises(PipelineError) as ctx:
                convert_playlist(
                    bdmv_dir=bdmv,
                    playlist=_sample_playlist(),
                    output_path=root / "movie.mkv",
                    title="Movie",
                    mode="full-ou",
                    encoder="libx265",
                    cq=16,
                    pipe_bin=root / "pipe",
                    decoder_bin=root / "dec",
                    ffmpeg_bin=str(fake_ff),
                    ffprobe_bin=sys.executable,
                )
            self.assertIn("extract boom", str(ctx.exception))

    def test_m2ts_mvc_pipe_cli_validates_arguments_and_missing_files(self) -> None:
        if not _PIPE_BIN.is_file():
            self.skipTest("bin/m2ts_mvc_pipe not built")
        bad_arity = subprocess.run([str(_PIPE_BIN), "only_one.m2ts"], capture_output=True, text=True)
        self.assertEqual(bad_arity.returncode, 2)
        bad_max = subprocess.run(
            [str(_PIPE_BIN), "--max-aus", "+5", "a.m2ts", "b.m2ts"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(bad_max.returncode, 2)
        missing = subprocess.run(
            [str(_PIPE_BIN), "/nonexistent/base.m2ts", "/nonexistent/dep.m2ts"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(missing.returncode, 1)


if __name__ == "__main__":
    unittest.main()
