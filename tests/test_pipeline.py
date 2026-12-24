from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bd3d2mkv.mpls import Chapter, PlayItem, Playlist3D, StreamInfo
from bd3d2mkv.pipeline import (
    PipelineError,
    build_encode_cmd,
    build_extract_audio_subs_cmd,
    build_filtergraph,
    convert_playlist,
    detect_encoder,
)


def _sample_playlist(multi: bool = False, right_base: bool = False) -> Playlist3D:
    audio = (StreamInfo(0x1100, 0x81, "rus"), StreamInfo(0x1101, 0x82, "eng"))
    subs = (StreamInfo(0x1200, 0x90, "rus"),)
    items = [PlayItem("00000.m2ts", "00001.m2ts", 0, 90000, audio, subs)]
    if multi:
        items.append(PlayItem("00002.m2ts", "00003.m2ts", 0, 45000, audio, subs))
    return Playlist3D(
        name="00000.mpls",
        mvc_base_view_r=right_base,
        play_items=tuple(items),
        chapters=(Chapter(1, 0, 90000),),
    )


class PipelineTests(unittest.TestCase):
    def test_build_filtergraph_respects_mode_eye_order_and_encoder_format(self) -> None:
        full_l = build_filtergraph("full-ou", False, "hevc_nvenc")
        self.assertIn("crop=1920:1080:0:0,scale=3840:1080:flags=lanczos[t]", full_l)
        self.assertIn("crop=1920:1080:1920:0,scale=3840:1080:flags=lanczos[b]", full_l)
        self.assertTrue(full_l.endswith("vstack=inputs=2,setsar=1,format=p010le[v]"))

        half_r = build_filtergraph("half-ou", True, "libx265")
        self.assertIn("crop=1920:1080:1920:0,scale=1920:540:flags=lanczos[t]", half_r)
        self.assertIn("crop=1920:1080:0:0,scale=1920:540:flags=lanczos[b]", half_r)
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

    def test_build_extract_audio_subs_cmd_handles_single_and_concat(self) -> None:
        single = _sample_playlist(multi=False)
        cmd_single = build_extract_audio_subs_cmd(
            "ffmpeg",
            Path("/disc/BDMV"),
            single,
            None,
            Path("/tmp/meta.ffmeta"),
            Path("/tmp/as.mka"),
        )
        self.assertIn("/disc/BDMV/STREAM/00000.m2ts", cmd_single)
        self.assertNotIn("concat", cmd_single)
        self.assertIn("language=rus", cmd_single)
        self.assertIn("language=eng", cmd_single)

        multi = _sample_playlist(multi=True)
        cmd_multi = build_extract_audio_subs_cmd(
            "ffmpeg",
            Path("/disc/BDMV"),
            multi,
            Path("/tmp/concat.txt"),
            Path("/tmp/meta.ffmeta"),
            Path("/tmp/as.mka"),
        )
        self.assertIn("concat", cmd_multi)
        self.assertIn("/tmp/concat.txt", cmd_multi)

    def test_build_encode_cmd_includes_hevc_main10_and_stereo_metadata(self) -> None:
        cmd_nv = build_encode_cmd(
            "ffmpeg",
            Path("/tmp/as.mka"),
            Path("/out/.movie.mkv.part"),
            "full-ou",
            False,
            "hevc_nvenc",
            16,
            _sample_playlist(),
        )
        self.assertIn("hevc_nvenc", cmd_nv)
        self.assertIn("stereo_mode=top_bottom", cmd_nv)
        self.assertIn("-cq", cmd_nv)
        self.assertIn("16", cmd_nv)

        cmd_x265 = build_encode_cmd(
            "ffmpeg",
            Path("/tmp/as.mka"),
            Path("/out/.movie.mkv.part"),
            "half-ou",
            True,
            "libx265",
            18,
            _sample_playlist(),
        )
        self.assertIn("libx265", cmd_x265)
        self.assertIn("-crf", cmd_x265)
        self.assertIn("18", cmd_x265)

    def test_convert_playlist_promotes_part_file_on_success(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bdmv = root / "BDMV"
            (bdmv / "STREAM").mkdir(parents=True)
            out_file = root / "movie.mkv"
            pl = _sample_playlist()

            def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
                Path(cmd[-1]).write_bytes(b"mka")
                return subprocess.CompletedProcess(cmd, 0, "", "")

            class FakeProc:
                def __init__(self, cmd: list[str], **_kwargs: object) -> None:
                    self.cmd = cmd
                    self.stdout = mock.MagicMock()
                    self.stderr = mock.MagicMock()
                    self.stderr.read.return_value = b""
                    if cmd[0] == "ffmpeg":
                        Path(cmd[-1]).write_bytes(b"mkv")

                def wait(self, timeout: float | None = None) -> int:
                    del timeout
                    return 0

                def poll(self) -> int:
                    return 0

                def terminate(self) -> None:
                    pass

                def kill(self) -> None:
                    pass

            with (
                mock.patch("bd3d2mkv.pipeline.subprocess.run", side_effect=fake_run),
                mock.patch("bd3d2mkv.pipeline.subprocess.Popen", side_effect=FakeProc),
            ):
                convert_playlist(
                    bdmv_dir=bdmv,
                    playlist=pl,
                    output_path=out_file,
                    title="Movie",
                    mode="full-ou",
                    encoder="libx265",
                    cq=16,
                    pipe_bin=Path("/bin/m2ts_mvc_pipe"),
                    decoder_bin=Path("/bin/edge264mvc_test"),
                )

            self.assertTrue(out_file.is_file())
            self.assertEqual(out_file.read_bytes(), b"mkv")
            self.assertFalse((root / ".movie.mkv.part").exists())

    def test_convert_playlist_removes_part_file_on_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bdmv = root / "BDMV"
            (bdmv / "STREAM").mkdir(parents=True)
            out_file = root / "movie.mkv"
            pl = _sample_playlist()

            def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
                Path(cmd[-1]).write_bytes(b"mka")
                return subprocess.CompletedProcess(cmd, 0, "", "")

            class FailingProc:
                def __init__(self, cmd: list[str], **_kwargs: object) -> None:
                    self.cmd = cmd
                    self.stdout = mock.MagicMock()
                    self.stderr = mock.MagicMock()
                    self.stderr.read.return_value = b"encode boom"
                    if cmd[0] == "ffmpeg":
                        Path(cmd[-1]).write_bytes(b"partial")

                def wait(self, timeout: float | None = None) -> int:
                    del timeout
                    return 1 if self.cmd[0] == "ffmpeg" else 0

                def poll(self) -> int:
                    return 1 if self.cmd[0] == "ffmpeg" else 0

                def terminate(self) -> None:
                    pass

                def kill(self) -> None:
                    pass

            with (
                mock.patch("bd3d2mkv.pipeline.subprocess.run", side_effect=fake_run),
                mock.patch("bd3d2mkv.pipeline.subprocess.Popen", side_effect=FailingProc),
            ):
                with self.assertRaises(PipelineError) as ctx:
                    convert_playlist(
                        bdmv_dir=bdmv,
                        playlist=pl,
                        output_path=out_file,
                        title="Movie",
                        mode="full-ou",
                        encoder="libx265",
                        cq=16,
                        pipe_bin=Path("/bin/m2ts_mvc_pipe"),
                        decoder_bin=Path("/bin/edge264mvc_test"),
                    )

            self.assertIn("encode boom", str(ctx.exception))
            self.assertFalse(out_file.exists())
            self.assertFalse((root / ".movie.mkv.part").exists())


if __name__ == "__main__":
    unittest.main()
