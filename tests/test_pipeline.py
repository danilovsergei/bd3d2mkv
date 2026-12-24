from __future__ import annotations

import contextlib
import io
import json
import subprocess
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
        self.assertIn("crop='if(gt(iw,2*ih),iw/2,-1)':ih:0:0,scale=3840:1080:flags=lanczos[t]", full_l)
        self.assertIn("crop='if(gt(iw,2*ih),iw/2,-1)':ih:iw/2:0,scale=3840:1080:flags=lanczos[b]", full_l)
        self.assertTrue(full_l.endswith("vstack=inputs=2,setsar=1,format=p010le[v]"))

        half_r = build_filtergraph("half-ou", True, "libx265")
        self.assertIn("crop='if(gt(iw,2*ih),iw/2,-1)':ih:iw/2:0,scale=1920:540:flags=lanczos[t]", half_r)
        self.assertIn("crop='if(gt(iw,2*ih),iw/2,-1)':ih:0:0,scale=1920:540:flags=lanczos[b]", half_r)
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
                ffprobe_bin=str(
                    _write_exec(root / "ffprobe", "print('{\"streams\": []}')\n")
                ),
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
                    ffprobe_bin=str(
                        _write_exec(root / "ffprobe", "print('{\"streams\": []}')\n")
                    ),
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
                    ffprobe_bin=str(
                        _write_exec(root / "ffprobe", "print('{\"streams\": []}')\n")
                    ),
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

    def test_probe_m2ts_streams_warns_on_ffprobe_failure(self) -> None:
        stderr = io.StringIO()
        with (
            mock.patch("bd3d2mkv.pipeline.subprocess.run", side_effect=FileNotFoundError("no ffprobe")),
            contextlib.redirect_stderr(stderr),
        ):
            self.assertEqual(probe_m2ts_streams(Path("/disc/00000.m2ts")), ())
        self.assertIn("unavailable", stderr.getvalue())

        stderr = io.StringIO()
        bad = subprocess.CompletedProcess(["ffprobe"], 1, "", "probe error")
        with (
            mock.patch("bd3d2mkv.pipeline.subprocess.run", return_value=bad),
            contextlib.redirect_stderr(stderr),
        ):
            self.assertEqual(probe_m2ts_streams(Path("/disc/00000.m2ts")), ())
        self.assertIn("probe error", stderr.getvalue())

        stderr = io.StringIO()
        bad_json = subprocess.CompletedProcess(["ffprobe"], 0, "{not json", "")
        with (
            mock.patch("bd3d2mkv.pipeline.subprocess.run", return_value=bad_json),
            contextlib.redirect_stderr(stderr),
        ):
            self.assertEqual(probe_m2ts_streams(Path("/disc/00000.m2ts")), ())
        self.assertIn("invalid", stderr.getvalue())

    def test_build_extract_audio_subs_cmd_fallback_skips_out_of_mux(self) -> None:
        cmd = build_extract_audio_subs_cmd(
            "ffmpeg",
            Path("/disc/BDMV"),
            _sample_playlist(multi=False),
            None,
            Path("/tmp/meta.ffmeta"),
            Path("/tmp/as.mka"),
            (),
        )
        pairs = list(zip(cmd, cmd[1:]))
        self.assertIn(("-metadata:s:a:0", "language=eng"), pairs)
        self.assertIn(("-metadata:s:a:1", "language=rus"), pairs)
        self.assertIn(("-metadata:s:s:0", "language=rus"), pairs)
        self.assertNotIn(("-metadata:s:s:1", "language=fra"), pairs)

    def test_convert_playlist_uses_ffprobe_escapes_concat_and_forwards_pipe_warnings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "movie's disc"
            bdmv = root / "BDMV"
            (bdmv / "STREAM").mkdir(parents=True)
            out_file = root / "movie.mkv"
            pl = _sample_playlist(multi=True)
            recorded_concat = root / "recorded_concat.txt"

            fake_probe = _write_exec(
                root / "ffprobe",
                "import json\n"
                "print(json.dumps({'streams': [\n"
                "  {'index': 1, 'codec_type': 'audio', 'id': '0x1100'},\n"
                "  {'index': 2, 'codec_type': 'subtitle', 'id': '0x1200'},\n"
                "]}))\n",
            )
            fake_pipe = _write_exec(
                root / "pipe",
                "import sys\n"
                "sys.stderr.write('m2ts_mvc_pipe: warning: PTS mismatch at au=1\\n')\n"
                "sys.stderr.write('m2ts_mvc_pipe: aus=2 pts_mismatches=1 length_mismatch=0\\n')\n"
                "sys.stdout.buffer.write(b'nal')\n",
            )
            fake_dec = _write_exec(
                root / "dec",
                "import sys\n_ = sys.stdin.buffer.read()\nsys.stdout.buffer.write(b'y4m')\n",
            )
            fake_ff = _write_exec(
                root / "ff",
                "import pathlib, sys\n"
                "out = pathlib.Path(sys.argv[-1])\n"
                "if out.suffix == '.mka':\n"
                "    idx = sys.argv.index('-i') + 1\n"
                f"    pathlib.Path({str(recorded_concat)!r}).write_text(pathlib.Path(sys.argv[idx]).read_text())\n"
                "    out.write_bytes(b'mka')\n"
                "else:\n"
                "    _ = sys.stdin.buffer.read()\n"
                "    out.write_bytes(b'mkv')\n",
            )

            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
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
                    ffprobe_bin=str(fake_probe),
                )

            concat_text = recorded_concat.read_text(encoding="utf-8")
            self.assertIn("movie'\\''s disc/BDMV/STREAM/00000.m2ts", concat_text)
            self.assertIn("pts_mismatches=1", stderr.getvalue())

    def test_m2ts_mvc_pipe_cli_multi_pair_and_max_aus(self) -> None:
        if not _PIPE_BIN.is_file():
            self.skipTest("bin/m2ts_mvc_pipe not built")

        def make_m2ts_au(pid: int, pts: int, es: bytes) -> bytes:
            pes = (
                b"\x00\x00\x01\xE0\x00\x00\x80\x80\x05"
                + bytes(
                    [
                        0x21 | (((pts >> 30) & 0x07) << 1),
                        (pts >> 22) & 0xFF,
                        0x01 | (((pts >> 15) & 0x7F) << 1),
                        (pts >> 7) & 0xFF,
                        0x01 | ((pts & 0x7F) << 1),
                    ]
                )
                + es
            )
            af = 184 - len(pes)
            pkt = bytearray(192)
            pkt[4] = 0x47
            pkt[5] = 0x40 | ((pid >> 8) & 0x1F)
            pkt[6] = pid & 0xFF
            pkt[7] = 0x30
            pkt[8] = af - 1
            pkt[8 + af : 8 + af + len(pes)] = pes
            return bytes(pkt)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            b1 = root / "b1.m2ts"
            d1 = root / "d1.m2ts"
            b2 = root / "b2.m2ts"
            d2 = root / "d2.m2ts"
            b1.write_bytes(make_m2ts_au(0x1011, 1000, b"\x00\x00\x01\x01\x01"))
            d1.write_bytes(make_m2ts_au(0x1012, 1000, b"\x00\x00\x01\x34\x02"))
            b2.write_bytes(
                make_m2ts_au(0x1011, 2000, b"\x00\x00\x01\x01\x03")
                + make_m2ts_au(0x1011, 3000, b"\x00\x00\x01\x01\x05")
            )
            d2.write_bytes(
                make_m2ts_au(0x1012, 2000, b"\x00\x00\x01\x34\x04")
                + make_m2ts_au(0x1012, 3000, b"\x00\x00\x01\x34\x06")
            )
            proc = subprocess.run(
                [str(_PIPE_BIN), "--max-aus", "2", str(b1), str(d1), str(b2), str(d2)],
                capture_output=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0)
            self.assertEqual(
                proc.stdout,
                b"\x00\x00\x01\x01\x01\x00\x00\x01\x34\x02\x00\x00\x01\x01\x03\x00\x00\x01\x34\x04",
            )
            self.assertIn(b"aus=2 pts_mismatches=0 length_mismatch=0", proc.stderr)

    def test_build_extract_audio_subs_cmd_requires_concat_list_for_multi_item(self) -> None:
        with self.assertRaises(PipelineError):
            build_extract_audio_subs_cmd(
                "ffmpeg",
                Path("/disc/BDMV"),
                _sample_playlist(multi=True),
                None,
                Path("/tmp/meta.ffmeta"),
                Path("/tmp/as.mka"),
            )

    def test_convert_playlist_terminates_upstream_on_encoder_or_decoder_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bdmv = root / "BDMV"
            (bdmv / "STREAM").mkdir(parents=True)
            out_file = root / "movie.mkv"
            fake_probe = _write_exec(root / "ffprobe", "print('{\"streams\": []}')\n")
            fake_pipe = _write_exec(
                root / "pipe",
                "import time\ntime.sleep(30)\n",
            )
            fake_dec_ok = _write_exec(root / "dec_ok", "import time\ntime.sleep(30)\n")
            fake_dec_fail = _write_exec(
                root / "dec_fail",
                "import sys\nsys.stderr.write('decoder boom')\nsys.exit(3)\n",
            )
            fake_ff_fail = _write_exec(
                root / "ff_fail",
                "import pathlib, sys\n"
                "out = pathlib.Path(sys.argv[-1])\n"
                "if out.suffix == '.mka':\n"
                "    out.write_bytes(b'mka')\n"
                "else:\n"
                "    out.write_bytes(b'partial')\n"
                "    sys.stderr.write('encoder boom')\n"
                "    sys.exit(4)\n",
            )
            fake_ff_ok = _write_exec(
                root / "ff_ok",
                "import pathlib, sys\n"
                "out = pathlib.Path(sys.argv[-1])\n"
                "if out.suffix == '.mka':\n"
                "    out.write_bytes(b'mka')\n"
                "else:\n"
                "    _ = sys.stdin.buffer.read()\n"
                "    out.write_bytes(b'partial')\n",
            )

            with self.assertRaises(PipelineError) as enc_ctx:
                convert_playlist(
                    bdmv_dir=bdmv,
                    playlist=_sample_playlist(),
                    output_path=out_file,
                    title="Movie",
                    mode="full-ou",
                    encoder="libx265",
                    cq=16,
                    pipe_bin=fake_pipe,
                    decoder_bin=fake_dec_ok,
                    ffmpeg_bin=str(fake_ff_fail),
                    ffprobe_bin=str(fake_probe),
                )
            self.assertIn("encoder boom", str(enc_ctx.exception))
            self.assertFalse((root / ".movie.mkv.part").exists())

            with self.assertRaises(PipelineError) as dec_ctx:
                convert_playlist(
                    bdmv_dir=bdmv,
                    playlist=_sample_playlist(),
                    output_path=out_file,
                    title="Movie",
                    mode="full-ou",
                    encoder="libx265",
                    cq=16,
                    pipe_bin=fake_pipe,
                    decoder_bin=fake_dec_fail,
                    ffmpeg_bin=str(fake_ff_ok),
                    ffprobe_bin=str(fake_probe),
                )
            self.assertIn("decoder boom", str(dec_ctx.exception))
            self.assertFalse((root / ".movie.mkv.part").exists())

    def test_convert_playlist_skips_mka_extraction_for_video_only_clip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bdmv = root / "BDMV"
            (bdmv / "STREAM").mkdir(parents=True)
            out_file = root / "demo.mkv"
            video_only = Playlist3D(
                name="00000.mpls",
                mvc_base_view_r=False,
                play_items=(PlayItem("00000.m2ts", "00001.m2ts", 0, 90000, (), ()),),
                chapters=(Chapter(1, 0, 90000),),
            )
            seen_second_input = root / "second_input.txt"
            fake_probe = _write_exec(root / "ffprobe", "print('{\"streams\": []}')\n")
            fake_pipe = _write_exec(root / "pipe", "import sys\nsys.stdout.buffer.write(b'nal')\n")
            fake_dec = _write_exec(
                root / "dec",
                "import sys\n_ = sys.stdin.buffer.read()\nsys.stdout.buffer.write(b'y4m')\n",
            )
            fake_ff = _write_exec(
                root / "ff",
                "import pathlib, sys\n"
                "idx = sys.argv.index('-i', sys.argv.index('-i') + 1) + 1\n"
                f"pathlib.Path({str(seen_second_input)!r}).write_text(sys.argv[idx])\n"
                "_ = sys.stdin.buffer.read()\n"
                "pathlib.Path(sys.argv[-1]).write_bytes(b'mkv')\n",
            )

            convert_playlist(
                bdmv_dir=bdmv,
                playlist=video_only,
                output_path=out_file,
                title="Demo",
                mode="full-ou",
                encoder="libx265",
                cq=16,
                pipe_bin=fake_pipe,
                decoder_bin=fake_dec,
                ffmpeg_bin=str(fake_ff),
                ffprobe_bin=str(fake_probe),
            )
            self.assertTrue(out_file.is_file())
            self.assertTrue(seen_second_input.read_text(encoding="utf-8").endswith("chapters.ffmeta"))

    def test_filtergraph_executes_in_ffmpeg_and_rejects_single_view(self) -> None:
        import shutil

        if shutil.which("ffmpeg") is None:
            self.skipTest("ffmpeg not installed")

        for mode in ("full-ou", "half-ou"):
            for right_base in (False, True):
                fg = build_filtergraph(mode, right_base, "libx265")
                ok = subprocess.run(
                    [
                        "ffmpeg",
                        "-hide_banner",
                        "-loglevel",
                        "error",
                        "-f",
                        "lavfi",
                        "-i",
                        "color=c=black:s=3840x1080:d=0.1:r=24",
                        "-filter_complex",
                        fg,
                        "-map",
                        "[v]",
                        "-frames:v",
                        "1",
                        "-f",
                        "null",
                        "-",
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(ok.returncode, 0, msg=ok.stderr)

        fg = build_filtergraph("full-ou", False, "libx265")
        bad = subprocess.run(
            [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=c=black:s=1920x1080:d=0.1:r=24",
                "-filter_complex",
                fg,
                "-map",
                "[v]",
                "-frames:v",
                "1",
                "-f",
                "null",
                "-",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(bad.returncode, 0)

    def test_convert_playlist_preserves_upstream_error_when_ffmpeg_exits_on_empty_stdin(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bdmv = root / "BDMV"
            (bdmv / "STREAM").mkdir(parents=True)
            out_file = root / "movie.mkv"
            fake_probe = _write_exec(root / "ffprobe", "print('{\"streams\": []}')\n")
            fake_pipe = _write_exec(
                root / "pipe",
                "import sys\nsys.stderr.write('real root cause')\nsys.exit(2)\n",
            )
            fake_dec = _write_exec(
                root / "dec",
                "import sys\n_ = sys.stdin.buffer.read()\nsys.exit(1)\n",
            )
            fake_ff = _write_exec(
                root / "ff",
                "import pathlib, sys\n"
                "out = pathlib.Path(sys.argv[-1])\n"
                "if out.suffix == '.mka':\n"
                "    out.write_bytes(b'mka')\n"
                "else:\n"
                "    if not sys.stdin.buffer.read():\n"
                "        sys.stderr.write('Invalid data found when processing input')\n"
                "        sys.exit(1)\n",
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
                    ffprobe_bin=str(fake_probe),
                )
            msg = str(ctx.exception)
            self.assertIn("real root cause", msg)
            self.assertIn("Invalid data found", msg)

    def test_convert_playlist_resolves_uppercase_m2ts_cleans_stale_part_and_hints_2d(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bdmv = root / "BDMV"
            stream_dir = bdmv / "STREAM"
            stream_dir.mkdir(parents=True)
            upper_base = stream_dir / "00000.M2TS"
            upper_dep = stream_dir / "00001.M2TS"
            upper_base.write_bytes(b"b")
            upper_dep.write_bytes(b"d")
            out_file = root / "movie.mkv"
            stale_part = root / ".movie.mkv.part"
            stale_part.write_bytes(b"stale")
            seen_pipe_args = root / "pipe_args.txt"

            fake_probe = _write_exec(root / "ffprobe", "print('{\"streams\": []}')\n")
            fake_pipe = _write_exec(
                root / "pipe",
                f"import pathlib, sys\npathlib.Path({str(seen_pipe_args)!r}).write_text(' '.join(sys.argv[1:]))\n",
            )
            fake_dec = _write_exec(root / "dec", "import sys\n_ = sys.stdin.buffer.read()\n")
            fake_ff = _write_exec(
                root / "ff",
                "import pathlib, sys\n"
                "out = pathlib.Path(sys.argv[-1])\n"
                "if out.suffix == '.mka':\n"
                "    out.write_bytes(b'mka')\n"
                "else:\n"
                "    sys.stderr.write('Invalid too big or non positive size for width')\n"
                "    sys.exit(234)\n",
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
                    ffprobe_bin=str(fake_probe),
                )

            self.assertEqual(seen_pipe_args.read_text(encoding="utf-8"), f"{upper_base} {upper_dep}")
            self.assertIn("single-view 2D video", str(ctx.exception))
            self.assertFalse(stale_part.exists())

    def test_convert_playlist_writes_absolute_concat_paths_for_relative_bdmv(self) -> None:
        import os

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            bdmv = root / "Movie" / "BDMV"
            (bdmv / "STREAM").mkdir(parents=True)
            out_file = root / "out" / "movie.mkv"
            recorded_concat = root / "recorded_concat.txt"

            fake_probe = _write_exec(root / "ffprobe", "print('{\"streams\": []}')\n")
            fake_pipe = _write_exec(root / "pipe", "import sys\nsys.stdout.buffer.write(b'nal')\n")
            fake_dec = _write_exec(
                root / "dec",
                "import sys\n_ = sys.stdin.buffer.read()\nsys.stdout.buffer.write(b'y4m')\n",
            )
            fake_ff = _write_exec(
                root / "ff",
                "import pathlib, sys\n"
                "out = pathlib.Path(sys.argv[-1])\n"
                "if out.suffix == '.mka':\n"
                "    idx = sys.argv.index('-i') + 1\n"
                f"    pathlib.Path({str(recorded_concat)!r}).write_text(pathlib.Path(sys.argv[idx]).read_text())\n"
                "    out.write_bytes(b'mka')\n"
                "else:\n"
                "    _ = sys.stdin.buffer.read()\n"
                "    out.write_bytes(b'mkv')\n",
            )

            prev = Path.cwd()
            os.chdir(root)
            try:
                convert_playlist(
                    bdmv_dir=Path("Movie/BDMV"),
                    playlist=_sample_playlist(multi=True),
                    output_path=out_file,
                    title="Movie",
                    mode="full-ou",
                    encoder="libx265",
                    cq=16,
                    pipe_bin=fake_pipe,
                    decoder_bin=fake_dec,
                    ffmpeg_bin=str(fake_ff),
                    ffprobe_bin=str(fake_probe),
                )
            finally:
                os.chdir(prev)

            concat_text = recorded_concat.read_text(encoding="utf-8")
            self.assertIn(f"file '{root}/Movie/BDMV/STREAM/00000.m2ts'", concat_text)


if __name__ == "__main__":
    unittest.main()
