from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from .mpls import Playlist3D, format_ffmetadata

LayoutMode = Literal["full-ou", "half-ou"]
EncoderChoice = Literal["auto", "hevc_nvenc", "libx265"]
ResolvedEncoder = Literal["hevc_nvenc", "libx265"]

_STDERR_TAIL_BYTES = 8192


class PipelineError(RuntimeError):
    """Raised when probing, audio/subtitle extraction, or video encoding fails."""


@dataclass(frozen=True)
class ProbedStream:
    index: int
    codec_type: str
    pid: int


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


def probe_m2ts_streams(m2ts_path: Path, ffprobe_bin: str = "ffprobe") -> tuple[ProbedStream, ...]:
    cmd = [
        ffprobe_bin,
        "-v",
        "error",
        "-analyzeduration",
        "100M",
        "-probesize",
        "100M",
        "-show_entries",
        "stream=index,codec_type,id",
        "-of",
        "json",
        str(m2ts_path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    except OSError as exc:
        print(
            f"Warning: {ffprobe_bin} unavailable ({exc}); falling back to positional MPLS stream mapping.",
            file=sys.stderr,
        )
        return ()
    if proc.returncode != 0:
        detail = proc.stderr.strip() or f"exit {proc.returncode}"
        print(
            f"Warning: {ffprobe_bin} failed on {m2ts_path.name} ({detail}); "
            "falling back to positional MPLS stream mapping.",
            file=sys.stderr,
        )
        return ()
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        print(
            f"Warning: invalid {ffprobe_bin} JSON for {m2ts_path.name} ({exc}); "
            "falling back to positional MPLS stream mapping.",
            file=sys.stderr,
        )
        return ()
    raw_streams = payload.get("streams")
    if not isinstance(raw_streams, list):
        return ()

    results: list[ProbedStream] = []
    for entry in raw_streams:
        if not isinstance(entry, dict):
            continue
        idx = entry.get("index")
        ctype = entry.get("codec_type")
        raw_id = entry.get("id")
        if not isinstance(idx, int) or ctype not in ("audio", "subtitle"):
            continue
        pid = 0
        if isinstance(raw_id, str):
            try:
                pid = int(raw_id, 16)
            except ValueError:
                pid = 0
        results.append(ProbedStream(index=idx, codec_type=ctype, pid=pid))
    return tuple(results)


def build_filtergraph(
    mode: LayoutMode,
    mvc_base_view_r: bool,
    encoder: ResolvedEncoder,
) -> str:
    left_x = "iw/2" if mvc_base_view_r else "0"
    right_x = "0" if mvc_base_view_r else "iw/2"
    if mode == "full-ou":
        eye_w, eye_h = 3840, 1080
    else:
        eye_w, eye_h = 1920, 540
    out_fmt = "p010le" if encoder == "hevc_nvenc" else "yuv420p10le"
    # Intentionally returns invalid width (-1) when iw <= 2*ih so ffmpeg fails
    # fast instead of slicing a single-view 2D frame (16:9) from edge264mvc_test -O.
    crop_w = "'if(gt(iw,2*ih),iw/2,-1)'"
    return (
        f"[0:v]format=yuv420p,split[l][r];"
        f"[l]crop={crop_w}:ih:{left_x}:0,scale={eye_w}:{eye_h}:flags=lanczos[t];"
        f"[r]crop={crop_w}:ih:{right_x}:0,scale={eye_w}:{eye_h}:flags=lanczos[b];"
        f"[t][b]vstack=inputs=2,setsar=1,format={out_fmt}[v]"
    )


def _escape_concat_path(path: Path) -> str:
    return str(path).replace("'", "'\\''")


def _resolve_clip_path(stream_dir: Path, clip_name: str) -> Path:
    direct = stream_dir / clip_name
    if direct.is_file() or not stream_dir.is_dir():
        return direct
    target_lower = clip_name.lower()
    for entry in stream_dir.iterdir():
        if entry.is_file() and entry.name.lower() == target_lower:
            return entry
    return direct


def build_extract_audio_subs_cmd(
    ffmpeg_bin: str,
    bdmv_dir: Path,
    playlist: Playlist3D,
    concat_list: Path | None,
    ffmeta_path: Path,
    output_mka: Path,
    probed_streams: tuple[ProbedStream, ...] = (),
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
        base_m2ts = _resolve_clip_path(bdmv_dir / "STREAM", playlist.play_items[0].base_clip)
        cmd.extend(["-i", str(base_m2ts)])

    cmd.extend(["-i", str(ffmeta_path)])
    first_item = playlist.play_items[0]
    audio_langs = {s.pid: s.language for s in first_item.audio_streams if s.pid and s.language}
    sub_langs = {s.pid: s.language for s in first_item.subtitle_streams if s.pid and s.language}

    meta_flags: list[str] = []
    if probed_streams:
        a_out = 0
        s_out = 0
        for ps in probed_streams:
            cmd.extend(["-map", f"0:{ps.index}"])
            if ps.codec_type == "audio":
                lang = audio_langs.get(ps.pid, "")
                if lang:
                    meta_flags.extend([f"-metadata:s:a:{a_out}", f"language={lang}"])
                a_out += 1
            else:
                lang = sub_langs.get(ps.pid, "")
                if lang:
                    meta_flags.extend([f"-metadata:s:s:{s_out}", f"language={lang}"])
                s_out += 1
    else:
        in_mux_audio = [s for s in first_item.audio_streams if s.stream_type == 1]
        in_mux_subs = [s for s in first_item.subtitle_streams if s.stream_type == 1]
        for idx, stream in enumerate(in_mux_audio):
            cmd.extend(["-map", f"0:a:{idx}"])
            if stream.language:
                meta_flags.extend([f"-metadata:s:a:{idx}", f"language={stream.language}"])
        for idx, stream in enumerate(in_mux_subs):
            cmd.extend(["-map", f"0:s:{idx}"])
            if stream.language:
                meta_flags.extend([f"-metadata:s:s:{idx}", f"language={stream.language}"])
        if not in_mux_audio and not in_mux_subs:
            cmd.extend(["-map", "0:a?", "-map", "0:s?"])

    cmd.extend(["-map_metadata", "1", "-map_chapters", "1", "-c", "copy"])
    cmd.extend(meta_flags)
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
) -> list[str]:
    filtergraph = build_filtergraph(mode, mvc_base_view_r, encoder)
    cmd = [
        ffmpeg_bin,
        "-hide_banner",
        "-y",
        "-nostats",
        "-loglevel",
        "warning",
        "-i",
        "-",
        "-i",
        str(audio_subs_mka),
        "-filter_complex",
        filtergraph,
        "-map",
        "[v]",
        "-map",
        "1:a?",
        "-map",
        "1:s?",
        "-map_metadata",
        "1",
        "-map_chapters",
        "1",
        "-c:v",
        encoder,
        "-profile:v",
        "main10",
    ]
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
        if proc.stdout is not None and not proc.stdout.closed:
            proc.stdout.close()
        if proc.poll() is None:
            proc.terminate()
    for proc in procs:
        if proc.poll() is None:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)


def _read_log_tail(log_path: Path) -> str:
    if not log_path.is_file():
        return ""
    size = log_path.stat().st_size
    with log_path.open("rb") as fh:
        if size > _STDERR_TAIL_BYTES:
            fh.seek(size - _STDERR_TAIL_BYTES)
        return fh.read().decode("utf-8", errors="replace").strip()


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
    ffprobe_bin: str = "ffprobe",
) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    part_path = output_path.parent / f".{output_path.name}.part"
    part_path.unlink(missing_ok=True)

    with tempfile.TemporaryDirectory(prefix=".bd3d2mkv_work_", dir=output_path.parent) as tmp:
        work_dir = Path(tmp)
        ffmeta_path = work_dir / "chapters.ffmeta"
        ffmeta_path.write_text(format_ffmetadata(playlist, title), encoding="utf-8")

        stream_dir = bdmv_dir / "STREAM"
        concat_list: Path | None = None
        if len(playlist.play_items) > 1:
            concat_list = work_dir / "clips.ffconcat"
            lines = [
                f"file '{_escape_concat_path(Path(os.path.abspath(_resolve_clip_path(stream_dir, item.base_clip))))}'"
                for item in playlist.play_items
            ]
            concat_list.write_text("\n".join(lines) + "\n", encoding="utf-8")

        first_m2ts = _resolve_clip_path(stream_dir, playlist.play_items[0].base_clip)
        probed = probe_m2ts_streams(first_m2ts, ffprobe_bin)
        first_item = playlist.play_items[0]
        has_in_mux_meta = any(
            s.stream_type == 1
            for s in (*first_item.audio_streams, *first_item.subtitle_streams)
        )

        if probed or has_in_mux_meta:
            audio_subs_input = work_dir / "audio_subs.mka"
            extract_cmd = build_extract_audio_subs_cmd(
                ffmpeg_bin, bdmv_dir, playlist, concat_list, ffmeta_path, audio_subs_input, probed
            )
            try:
                extract = subprocess.run(extract_cmd, capture_output=True, text=True, check=False)
            except OSError as exc:
                raise PipelineError(f"Failed to run {ffmpeg_bin}: {exc}") from exc
            if extract.returncode != 0:
                detail = extract.stderr.strip() or f"exit {extract.returncode}"
                raise PipelineError(f"Audio/subtitle extraction failed: {detail}")
        else:
            # Video-only clip: skip .mka muxing (Matroska rejects zero-stream files).
            audio_subs_input = ffmeta_path

        pipe_cmd = [str(pipe_bin)]
        for item in playlist.play_items:
            pipe_cmd.append(str(_resolve_clip_path(stream_dir, item.base_clip)))
            pipe_cmd.append(str(_resolve_clip_path(stream_dir, item.dep_clip)))

        decode_cmd = [str(decoder_bin), "-", "-O"]
        encode_cmd = build_encode_cmd(
            ffmpeg_bin,
            audio_subs_input,
            part_path,
            mode,
            playlist.mvc_base_view_r,
            encoder,
            cq,
        )

        pipe_log = work_dir / "pipe.err"
        decode_log = work_dir / "decode.err"
        encode_log = work_dir / "encode.err"

        procs: list[subprocess.Popen[bytes]] = []
        success = False
        try:
            with (
                pipe_log.open("wb") as pipe_err,
                decode_log.open("wb") as decode_err,
                encode_log.open("wb") as encode_err,
            ):
                pipe_proc = subprocess.Popen(
                    pipe_cmd, stdout=subprocess.PIPE, stderr=pipe_err
                )
                procs.append(pipe_proc)
                decode_proc = subprocess.Popen(
                    decode_cmd,
                    stdin=pipe_proc.stdout,
                    stdout=subprocess.PIPE,
                    stderr=decode_err,
                )
                procs.append(decode_proc)
                if pipe_proc.stdout is not None:
                    pipe_proc.stdout.close()

                encode_proc = subprocess.Popen(
                    encode_cmd,
                    stdin=decode_proc.stdout,
                    stderr=encode_err,
                )
                procs.append(encode_proc)
                if decode_proc.stdout is not None:
                    decode_proc.stdout.close()

                terminated: set[str] = set()
                enc_rc = encode_proc.wait()
                if enc_rc != 0:
                    to_stop: list[subprocess.Popen[bytes]] = []
                    for label, proc in (("decode", decode_proc), ("pipe", pipe_proc)):
                        if proc.poll() is None:
                            terminated.add(label)
                            to_stop.append(proc)
                    _terminate_procs(to_stop)
                dec_rc = decode_proc.wait()
                if dec_rc != 0 and "decode" not in terminated and pipe_proc.poll() is None:
                    terminated.add("pipe")
                    _terminate_procs([pipe_proc])
                pipe_rc = pipe_proc.wait()

            if pipe_rc != 0 or dec_rc != 0 or enc_rc != 0:
                details = []
                if pipe_rc != 0 and "pipe" not in terminated:
                    details.append(f"m2ts_mvc_pipe ({pipe_rc}): {_read_log_tail(pipe_log)}")
                if dec_rc != 0 and "decode" not in terminated:
                    details.append(f"edge264mvc_test ({dec_rc}): {_read_log_tail(decode_log)}")
                if enc_rc != 0:
                    enc_tail = _read_log_tail(encode_log)
                    if "Invalid too big or non positive size for width" in enc_tail:
                        enc_tail += (
                            "\nHint: decoder likely emitted single-view 2D video "
                            "(missing MVC dependent eye) instead of side-by-side 3D."
                        )
                    details.append(f"ffmpeg ({enc_rc}): {enc_tail}")
                raise PipelineError("Conversion failed: " + " | ".join(details))

            pipe_notes = _read_log_tail(pipe_log)
            if pipe_notes:
                for line in pipe_notes.splitlines():
                    if "warning:" in line or (
                        "pts_mismatches=" in line
                        and ("pts_mismatches=0" not in line or "length_mismatch=1" in line)
                    ):
                        print(f"Warning: {line}", file=sys.stderr)

            os.replace(part_path, output_path)
            success = True
        finally:
            _terminate_procs(procs)
            if not success:
                part_path.unlink(missing_ok=True)
