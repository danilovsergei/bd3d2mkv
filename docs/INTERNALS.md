# bd3d2mkv Internals and Verification

See [README.md](../README.md) for installation, CLI options, and usage examples.

## How it works

`bd3d2mkv` parses `BDMV/PLAYLIST/*.mpls` directly in Python (`src/bd3d2mkv/mpls.py`, no `libbluray`). It locates MVC extension subpaths (`ID1=2, ID2=2`, `SubPath_type=8`), reads eye order from `MVC_base_view_R_flag`, extracts audio and PGS/textST subtitle tracks with ISO 639-2 language codes, and collects chapter marks across PlayItems.

`ffprobe` inspects the first base `.m2ts` clip so audio and subtitle mapping matches MPEG-TS PIDs directly (including TrueHD+AC3 dual streams sharing one PID) and skips out-of-mux tracks. If `ffprobe` fails or is unavailable, mapping falls back to positional MPLS stream indexes.

Audio and in-mux subtitles are stream-copied from the base `.m2ts` clip(s) into a temporary `.mka` file alongside generated `FFMETADATA1` chapters (`Chapter N`), staged inside a `.bd3d2mkv_work_*` directory next to the output path. Multi-PlayItem playlists feed the base clips through `ffmpeg`'s `concat` demuxer. Video-only clips skip `.mka` muxing because Matroska rejects zero-stream files, and pass `chapters.ffmeta` straight to the encode step.

`bin/m2ts_mvc_pipe` (`csrc/m2ts_mvc_pipe.c`, `csrc/m2ts_mvc_core.c`) reads 192-byte M2TS packets from each base (`0x1011`) and dependent MVC (`0x1012`) clip pair in lockstep. It prints up to 10 warnings on 33-bit PTS mismatches and warns on stream-length mismatches without aborting, exits non-zero if zero access units are found, strips Access Unit Delimiters (NAL type 9) from the dependent stream and EOS/EOB markers (types 10/11) from both streams, and writes a combined Annex-B stream to `stdout` (piped into `edge264mvc_test - -O`).

`ffmpeg` splits the side-by-side YUV4MPEG2 output using `'if(gt(iw,2*ih),iw/2,-1)'`, which fails fast if the decoder emits a single-view 16:9 2D frame instead of side-by-side 3D. It swaps eyes when `MVC_base_view_R_flag` is set so Top is always Left, scales each eye with Lanczos, and stacks them vertically into `p010le` (`hevc_nvenc`) or `yuv420p10le` (`libx265`). Output is tagged with `stereo_mode=top_bottom` and BT.709 color metadata, written to `.<output_filename>.part`, and renamed atomically with `os.replace`.

## Technical caveats

- Multi-clip playlists use `in_time`/`out_time` for chapter calculations, while `m2ts_mvc_pipe` and `ffmpeg`'s `concat` demuxer read each clip in full. Stream mapping inspects `play_items[0]` and assumes consistent stream order across PlayItems.
- Audio and subtitles are extracted into a standalone `.mka` without the video track, so any non-zero initial audio-vs-video PTS offset in the source `.m2ts` is not compensated via `-itsoffset`.

## Verification

Running the full suite requires Python 3.10+, `gcc`, `make`, and `mypy`. Install `ffmpeg` as well to run the real filtergraph crop-guard test instead of skipping it. Run all checks configured in [`.agents/delivery.json`](../.agents/delivery.json):

```sh
./verify_all.sh
```

The script runs three suites:

- `c`: `make check`, which builds `bin/m2ts_mvc_pipe`, runs `bin/c_checks` (ASan/UBSan), and exercises CLI error exits on `bin/m2ts_mvc_pipe_asan`.
- `python`: `PYTHONPATH=src python3 -m unittest discover -s tests -v`.
- `typecheck`: `mypy --strict src tests`.

To run a single suite, pass `--suite <name>` (for example `./verify_all.sh --suite python`).

Enable the repository git hooks once after cloning:

```sh
git config core.hooksPath .githooks
```
