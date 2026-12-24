from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path
from typing import Literal

from .mpls import Playlist3D, format_ffmetadata

LayoutMode = Literal["full-ou", "half-ou"]
EncoderChoice = Literal["auto", "hevc_nvenc", "libx265"]
ResolvedEncoder = Literal["hevc_nvenc", "libx265"]


class PipelineError(RuntimeError):
    """Raised when probing, audio/subtitle extraction, or video encoding fails."""


def _probe_encoder(encoder: ResolvedEncoder, ffmpeg_bin: str) -> bool:
    pix_fmt = "p010le" if encoder == "hevc_nvenc" else "yuv420p10le"
    cmd = [
        ffmpeg_bin,
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        "color=c=black:s=256x256:d=0.1:r=24",
        "-pix_fmt",
        pix_fmt,
        "-c:v",
        encoder,
        "-profile:v",
        "main10",
        "-frames:v",
        "1",
        "-f",
        "null",
        "-",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    except OSError as exc:
        raise PipelineError(f"Failed to run {ffmpeg_bin}: {exc}") from exc
    return proc.returncode == 0


def detect_encoder(requested: EncoderChoice, ffmpeg_bin: str = "ffmpeg") -> ResolvedEncoder:
    if requested == "auto":
        if _probe_encoder("hevc_nvenc", ffmpeg_bin):
            return "hevc_nvenc"
        if _probe_encoder("libx265", ffmpeg_bin):
            return "libx265"
        raise PipelineError("Neither hevc_nvenc nor libx265 is available in ffmpeg")

    if not _probe_encoder(requested, ffmpeg_bin):
        raise PipelineError(f"Requested encoder '{requested}' is not available in ffmpeg")
    return requested


def build_filtergraph(
    mode: LayoutMode,
    mvc_base_view_r: bool,
    encoder: ResolvedEncoder,
) -> str:
    left_x = 1920 if mvc_base_view_r else 0
    right_x = 0 if mvc_base_view_r else 1920
    if mode == "full-ou":
        eye_w, eye_h = 3840, 1080
    else:
        eye_w, eye_h = 1920, 540
    out_fmt = "p010le" if encoder == "hevc_nvenc" else "yuv420p10le"
    return (
        f"[0:v]format=yuv420p,split[l][r];"
        f"[l]crop=1920:1080:{left_x}:0,scale={eye_w}:{eye_h}:flags=lanczos[t];"
        f"[r]crop=1920:1080:{right_x}:0,scale={eye_w}:{eye_h}:flags=lanczos[b];"
        f"[t][b]vstack=inputs=2,setsar=1,format={out_fmt}[v]"
    )


def _escape_concat_path(path: Path) -> str:
    return str(path).replace("'", "'\\''")


def build_extract_audio_subs_cmd(
    ffmpeg_bin: str,
    bdmv_dir: Path,
    playlist: Playlist3D,
    concat_list: Path | None,
    ffmeta_path: Path,
    output_mka: Path,
) -> list[str]:
    cmd = [
        ffmpeg_bin,
        "-hide_banner",
        "-y",
        "-nostats",
        "-loglevel",
        "warning",
        "-analyzeduration",
        "100M",
        "-probesize",
        "100M",
    ]
    if len(playlist.play_items) > 1:
        if concat_list is None:
            raise PipelineError("concat_list is required for multi-PlayItem playlists")
        cmd.extend(["-f", "concat", "-safe", "0", "-i", str(concat_list)])
    else:
        base_m2ts = bdmv_dir / "STREAM" / playlist.play_items[0].base_clip
        cmd.extend(["-i", str(base_m2ts)])

    cmd.extend(["-i", str(ffmeta_path)])
    first_item = playlist.play_items[0]
    for idx in range(len(first_item.audio_streams)):
        cmd.extend(["-map", f"0:a:{idx}"])
    for idx in range(len(first_item.subtitle_streams)):
        cmd.extend(["-map", f"0:s:{idx}"])
    if not first_item.audio_streams and not first_item.subtitle_streams:
        cmd.extend(["-map", "0:a?", "-map", "0:s?"])

    cmd.extend(["-map_metadata", "1", "-map_chapters", "1", "-c", "copy"])
    for idx, stream in enumerate(first_item.audio_streams):
        if stream.language:
            cmd.extend([f"-metadata:s:a:{idx}", f"language={stream.language}"])
    for idx, stream in enumerate(first_item.subtitle_streams):
        if stream.language:
            cmd.extend([f"-metadata:s:s:{idx}", f"language={stream.language}"])
    cmd.extend(["-f", "matroska", str(output_mka)])
    return cmd


def build_encode_cmd(
    ffmpeg_bin: str,
    audio_subs_mka: Path,
    part_output: Path,
    mode: LayoutMode,
    mvc_base_view_r: bool,
    encoder: ResolvedEncoder,
    cq: int,
    playlist: Playlist3D,
) -> list[str]:
    filtergraph = build_filtergraph(mode, mvc_base_view_r, encoder)
    first_item = playlist.play_items[0]
    cmd = [
        ffmpeg_bin,
        "-hide_banner",
        "-y",
        "-nostats",
        "-loglevel",
        "warning",
        "-r",
        "24000/1001",
        "-i",
        "-",
        "-i",
        str(audio_subs_mka),
        "-filter_complex",
        filtergraph,
        "-map",
        "[v]",
    ]
    for idx in range(len(first_item.audio_streams)):
        cmd.extend(["-map", f"1:a:{idx}"])
    for idx in range(len(first_item.subtitle_streams)):
        cmd.extend(["-map", f"1:s:{idx}"])
    if not first_item.audio_streams and not first_item.subtitle_streams:
        cmd.extend(["-map", "1:a?", "-map", "1:s?"])

    cmd.extend(["-map_metadata", "1", "-map_chapters", "1", "-c:v", encoder, "-profile:v", "main10"])
    if encoder == "hevc_nvenc":
        cmd.extend(
            [
                "-preset",
                "p7",
                "-tune",
                "hq",
                "-rc",
                "vbr",
                "-cq",
                str(cq),
                "-b:v",
                "0",
                "-spatial-aq",
                "1",
                "-temporal-aq",
                "1",
            ]
        )
    else:
        cmd.extend(["-preset", "medium", "-crf", str(cq)])

    cmd.extend(
        [
            "-colorspace",
            "bt709",
            "-color_primaries",
            "bt709",
            "-color_trc",
            "bt709",
            "-color_range",
            "tv",
            "-metadata:s:v:0",
            "stereo_mode=top_bottom",
            "-c:a",
            "copy",
            "-c:s",
            "copy",
            "-f",
            "matroska",
            str(part_output),
        ]
    )
    return cmd


def _terminate_procs(procs: list[subprocess.Popen[bytes]]) -> None:
    for proc in procs:
        if proc.poll() is None:
            proc.terminate()
    for proc in procs:
        if proc.poll() is None:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)


def _read_stderr(proc: subprocess.Popen[bytes]) -> str:
    if proc.stderr is None:
        return ""
    return proc.stderr.read().decode("utf-8", errors="replace").strip()


def convert_playlist(
    *,
    bdmv_dir: Path,
    playlist: Playlist3D,
    output_path: Path,
    title: str,
    mode: LayoutMode,
    encoder: ResolvedEncoder,
    cq: int,
    pipe_bin: Path,
    decoder_bin: Path,
    ffmpeg_bin: str = "ffmpeg",
) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    part_path = output_path.parent / f".{output_path.name}.part"
    if part_path.exists():
        part_path.unlink()

    with tempfile.TemporaryDirectory(prefix="bd3d2mkv_work_") as tmp:
        work_dir = Path(tmp)
        ffmeta_path = work_dir / "chapters.ffmeta"
        ffmeta_path.write_text(format_ffmetadata(playlist, title), encoding="utf-8")

        concat_list: Path | None = None
        if len(playlist.play_items) > 1:
            concat_list = work_dir / "clips.ffconcat"
            lines = [
                f"file '{_escape_concat_path(bdmv_dir / 'STREAM' / item.base_clip)}'"
                for item in playlist.play_items
            ]
            concat_list.write_text("\n".join(lines) + "\n", encoding="utf-8")

        audio_subs_mka = work_dir / "audio_subs.mka"
        extract_cmd = build_extract_audio_subs_cmd(
            ffmpeg_bin, bdmv_dir, playlist, concat_list, ffmeta_path, audio_subs_mka
        )
        extract = subprocess.run(extract_cmd, capture_output=True, text=True, check=False)
        if extract.returncode != 0:
            detail = extract.stderr.strip() or f"exit {extract.returncode}"
            raise PipelineError(f"Audio/subtitle extraction failed: {detail}")

        pipe_cmd = [str(pipe_bin)]
        for item in playlist.play_items:
            pipe_cmd.append(str(bdmv_dir / "STREAM" / item.base_clip))
            pipe_cmd.append(str(bdmv_dir / "STREAM" / item.dep_clip))

        decode_cmd = [str(decoder_bin), "-", "-O"]
        encode_cmd = build_encode_cmd(
            ffmpeg_bin,
            audio_subs_mka,
            part_path,
            mode,
            playlist.mvc_base_view_r,
            encoder,
            cq,
            playlist,
        )

        procs: list[subprocess.Popen[bytes]] = []
        success = False
        try:
            pipe_proc = subprocess.Popen(
                pipe_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE
            )
            procs.append(pipe_proc)
            decode_proc = subprocess.Popen(
                decode_cmd,
                stdin=pipe_proc.stdout,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            procs.append(decode_proc)
            if pipe_proc.stdout is not None:
                pipe_proc.stdout.close()

            encode_proc = subprocess.Popen(
                encode_cmd,
                stdin=decode_proc.stdout,
                stderr=subprocess.PIPE,
            )
            procs.append(encode_proc)
            if decode_proc.stdout is not None:
                decode_proc.stdout.close()

            enc_rc = encode_proc.wait()
            dec_rc = decode_proc.wait()
            pipe_rc = pipe_proc.wait()

            if pipe_rc != 0 or dec_rc != 0 or enc_rc != 0:
                details = []
                if pipe_rc != 0:
                    details.append(f"m2ts_mvc_pipe ({pipe_rc}): {_read_stderr(pipe_proc)}")
                if dec_rc != 0:
                    details.append(f"edge264mvc_test ({dec_rc}): {_read_stderr(decode_proc)}")
                if enc_rc != 0:
                    details.append(f"ffmpeg ({enc_rc}): {_read_stderr(encode_proc)}")
                raise PipelineError("Conversion failed: " + " | ".join(details))

            os.replace(part_path, output_path)
            success = True
        finally:
            _terminate_procs(procs)
            if not success and part_path.exists():
                part_path.unlink()
