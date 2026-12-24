from __future__ import annotations

import argparse
import os
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path

from . import __version__
from .iso_mount import SourceError, open_bdmv_source
from .mpls import MplsError, Playlist3D, find_3d_playlists, select_playlist
from .pipeline import EncoderChoice, LayoutMode, PipelineError, convert_playlist, detect_encoder

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _source_title(source: Path) -> str:
    resolved = Path(os.path.abspath(source))
    if resolved.suffix.lower() == ".iso":
        return resolved.stem
    if resolved.name.upper() == "BDMV":
        return resolved.parent.name
    return resolved.name


def default_output_path(source: Path, mode: LayoutMode) -> Path:
    resolved = Path(os.path.abspath(source))
    suffix = "3D-OU-4K.mkv" if mode == "full-ou" else "3D-hOU.mkv"
    out_dir = resolved.parent.parent if resolved.name.upper() == "BDMV" else resolved.parent
    return out_dir / f"{_source_title(resolved)}.{suffix}"


def _is_executable_file(path: Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)


def _resolve_pipe_bin() -> Path | None:
    bundled = _REPO_ROOT / "bin" / "m2ts_mvc_pipe"
    if _is_executable_file(bundled):
        return bundled
    found = shutil.which("m2ts_mvc_pipe")
    return Path(found) if found else None


def _resolve_decoder_bin(override: str | None) -> Path | None:
    if override is not None:
        candidate = Path(override)
        return candidate if _is_executable_file(candidate) else None
    bundled = _REPO_ROOT / "third_party" / "edge264-mvc" / "edge264mvc_test"
    if _is_executable_file(bundled):
        return bundled
    found = shutil.which("edge264mvc_test")
    return Path(found) if found else None


def _format_duration(seconds: float) -> str:
    whole = int(seconds)
    hours, rem = divmod(whole, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def _print_playlist_info(playlists: list[Playlist3D]) -> None:
    if not playlists:
        print("No 3D MVC playlists found.")
        return
    for pl in playlists:
        eye_order = "right-is-base" if pl.mvc_base_view_r else "left-is-base"
        print(
            f"{pl.name}: {_format_duration(pl.duration_seconds)} "
            f"({len(pl.play_items)} clip(s), {eye_order}, {len(pl.chapters)} chapters)"
        )
        for idx, item in enumerate(pl.play_items):
            print(f"  clip {idx}: base={item.base_clip} dep={item.dep_clip}")
        first = pl.play_items[0]
        audio_desc = ", ".join(
            f"0x{s.pid:04x}:{s.language or 'und'}" for s in first.audio_streams
        )
        sub_desc = ", ".join(
            f"0x{s.pid:04x}:{s.language or 'und'}" for s in first.subtitle_streams
        )
        print(f"  audio: {audio_desc or 'none'}")
        print(f"  subtitles: {sub_desc or 'none'}")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bd3d2mkv",
        description="Convert a Blu-ray 3D (MVC) ISO or BDMV directory into a 10-bit HEVC Over-Under MKV.",
    )
    parser.add_argument("input", type=Path, help="Blu-ray 3D .iso file, disc root, or BDMV directory")
    parser.add_argument("-o", "--output", type=Path, help="Output .mkv path")
    parser.add_argument(
        "--mode",
        choices=("full-ou", "half-ou"),
        default="full-ou",
        help="3D Over-Under layout (default: full-ou 3840x2160)",
    )
    parser.add_argument(
        "--encoder",
        choices=("auto", "hevc_nvenc", "libx265"),
        default="auto",
        help="HEVC 10-bit encoder (default: auto)",
    )
    parser.add_argument(
        "--cq",
        type=int,
        default=16,
        help="Constant quality / CRF value 0..51 (lower is higher quality, default: 16)",
    )
    parser.add_argument("--playlist", help="Specific MPLS playlist name (e.g. 00000.mpls)")
    parser.add_argument("--decoder", help="Path to edge264mvc_test binary")
    parser.add_argument("--info", action="store_true", help="Inspect 3D playlists and exit")
    parser.add_argument("--overwrite", action="store_true", help="Overwrite existing output file")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.cq < 0 or args.cq > 51:
        print(f"Error: --cq must be between 0 and 51 (got {args.cq}).", file=sys.stderr)
        return 2

    mode: LayoutMode = args.mode
    encoder_choice: EncoderChoice = args.encoder
    source: Path = args.input

    if args.info:
        try:
            with open_bdmv_source(source) as bdmv_dir:
                playlists = find_3d_playlists(bdmv_dir)
                _print_playlist_info(playlists)
            return 0
        except (SourceError, MplsError) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1

    output_path: Path = args.output if args.output is not None else default_output_path(source, mode)
    if output_path.is_dir():
        print(f"Error: output path is a directory: {output_path}", file=sys.stderr)
        return 1
    if output_path.exists() and not args.overwrite:
        print(
            f"Error: output file already exists: {output_path} (pass --overwrite to replace).",
            file=sys.stderr,
        )
        return 1

    pipe_bin = _resolve_pipe_bin()
    if pipe_bin is None:
        print("Error: m2ts_mvc_pipe not found. Build it with: make", file=sys.stderr)
        return 1

    decoder_bin = _resolve_decoder_bin(args.decoder)
    if decoder_bin is None:
        if args.decoder is not None:
            print(
                f"Error: --decoder path is not an executable file: {args.decoder}",
                file=sys.stderr,
            )
        else:
            print(
                "Error: edge264mvc_test not found. Build it with: make decoder (or pass --decoder).",
                file=sys.stderr,
            )
        return 1

    try:
        resolved_encoder = detect_encoder(encoder_choice)
        with open_bdmv_source(source) as bdmv_dir:
            playlist = select_playlist(bdmv_dir, args.playlist)
            title = _source_title(source)
            convert_playlist(
                bdmv_dir=bdmv_dir,
                playlist=playlist,
                output_path=output_path,
                title=title,
                mode=mode,
                encoder=resolved_encoder,
                cq=args.cq,
                pipe_bin=pipe_bin,
                decoder_bin=decoder_bin,
            )
    except (SourceError, MplsError, PipelineError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(f"Wrote {output_path}")
    return 0
