# bd3d2mkv

`bd3d2mkv` converts local Blu-ray 3D (H.264 MVC) ISO images and `BDMV` directories into 10-bit HEVC Over-Under (Top-and-Bottom) MKV files that Plex can Direct Play to a 3D projector or TV. Standard `ffmpeg` ignores the dependent MVC eye stream in Blu-ray 3D discs, so `bd3d2mkv` pairs a small C M2TS interleaver (`bin/m2ts_mvc_pipe`) with the open-source `edge264-mvc` software decoder and feeds both eye frames into `ffmpeg`.

```sh
./bd3d2mkv "/path/to/Movie 3D.iso" --info
./bd3d2mkv "/path/to/Movie 3D.iso" -o "/path/to/Movie (2018) 3D-OU-4K.mkv"
```

Example `--info` output for a single-clip disc:

```text
00000.mpls: 01:52:32 (1 clip(s), left-is-base, 23 chapters)
  clip 0: base=00000.m2ts dep=00001.m2ts
  audio: 0x1100:rus
  subtitles: 0x1200:rus
```

## Requirements

- Linux with Python 3.10+, `gcc`, `make`, and `git`
- `ffmpeg` and `ffprobe` with `libx265` and/or `hevc_nvenc` (Main 10 support)
- `udisksctl` for mounting `.iso` files without root (or `mount` with UDF support when running as root)
- `mypy` to run the full `./verify_all.sh` check suite

## Build

```sh
git clone git@github.com:danilovsergei/bd3d2mkv.git
cd bd3d2mkv
make
make decoder
```

`make` compiles `bin/m2ts_mvc_pipe` from `csrc/`. `make decoder` clones `jens-duttke/edge264-mvc` into `third_party/edge264-mvc`, checks out commit `825f8a5aa5995ed9f7889404ea0803ebe776bd68`, and builds `third_party/edge264-mvc/edge264mvc_test`. If you already have `edge264mvc_test` somewhere else, put it on `PATH` or pass `--decoder /path/to/edge264mvc_test`.

## Usage

By default `bd3d2mkv` picks the longest 3D MVC playlist, outputs `3840x2160` Full Over-Under (`SAR 1:1`, `DAR 16:9`, Left eye on top, Right eye on bottom), and probes `hevc_nvenc` before falling back to `libx265`. It writes to `<stem>.3D-OU-4K.mkv` next to the source (stripping `.iso` if present). Passing `/path/to/Movie/BDMV` writes `/path/to/Movie.3D-OU-4K.mkv` next to the disc folder; `--mode half-ou` writes `.3D-hOU.mkv`.

```text
bd3d2mkv <input> [options]

  -o, --output PATH                 Output .mkv path
  --mode {full-ou,half-ou}          3840x2160 Full-OU (default) or 1920x1080 Half-OU
  --encoder {auto,hevc_nvenc,libx265}
                                    HEVC Main 10 encoder (default: auto)
  --cq INT                          Constant quality / CRF from 0 to 51 (default: 16)
  --playlist NAME                   Select a specific MPLS playlist (e.g. 00000.mpls or 00000)
  --decoder PATH                    Path to edge264mvc_test binary
  --info                            Print detected 3D playlists and exit
  --overwrite                       Replace an existing output file
  --version                         Print version and exit
```

To play the resulting file on Plex, start playback (you will see two stacked frames) and switch your projector or TV into Top-and-Bottom (Over-Under) 3D mode.

## How it works

The Python parser reads `BDMV/PLAYLIST/*.mpls` directly (no `libbluray` needed) to find MVC extension subpaths (`ID1=2, ID2=2`, `SubPath_type=8`), check eye order via `MVC_base_view_R_flag`, list audio and PGS/textST subtitle tracks with ISO 639-2 language codes, and collect chapter marks across PlayItems.

`ffprobe` inspects the base `.m2ts` clip so audio and subtitle mapping matches MPEG-TS PIDs directly (including TrueHD+AC3 dual streams sharing one PID) and skips out-of-mux tracks. Audio and in-mux subtitles are stream-copied untouched from the base `.m2ts` clip(s) into a temporary Matroska file, along with generated `FFMETADATA1` chapters (`Chapter N`) parsed from the MPLS.

`bin/m2ts_mvc_pipe` reads 192-byte M2TS packets from each base (`0x1011`) and dependent MVC (`0x1012`) clip in lockstep, warns on 33-bit PTS mismatches (up to 10 warnings, without aborting), strips redundant Access Unit Delimiters (NAL type 9) from the dependent stream and EOS/EOB markers (types 10/11) from both streams, and pipes a combined Annex-B stream into `edge264mvc_test - -O`.

`ffmpeg` splits the side-by-side YUV4MPEG2 stream using relative half-width crops (`iw/2`) and swaps eyes if `MVC_base_view_R_flag` is set so Top is always Left. It then scales each eye with Lanczos, stacks them vertically into `p010le` (`hevc_nvenc`) or `yuv420p10le` (`libx265`), tags `stereo_mode=top_bottom` and BT.709 color metadata, and writes to a hidden `.part` file that is atomically renamed on success.

## Verification

Run the C tests (compiled with ASan and UBSan), Python unit tests, and strict `mypy` check:

```sh
./verify_all.sh
```

Enable the repository git hooks once after cloning:

```sh
git config core.hooksPath .githooks
```

## Limitations

- No network/SSH streaming; mount remote shares locally or run `bd3d2mkv` on a host with direct access.
- Re-encoding to HEVC at `--cq 16` is lossy (not mathematically lossless). Blu-ray 3D MVC discs cannot be stream-copied into Top-and-Bottom format.
- `full-ou` (`3840x2160`) needs a Plex client and projector that Direct Play 4K and allow Top-and-Bottom 3D at 2160p input. If yours restricts Top-and-Bottom 3D to 1080p, use `--mode half-ou`.
- Multi-clip playlists use `in_time`/`out_time` for chapter calculations, while `m2ts_mvc_pipe` and `concat` read each clip in full. Stream mapping reads metadata from `play_items[0]` and assumes consistent stream order across PlayItems.
- Audio and subtitles are extracted into a standalone `.mka` without the video track, so any non-zero initial audio-vs-video PTS offset in the source `.m2ts` is not compensated via `-itsoffset`.
- Subtitle tracks are copied verbatim without stereoscopic depth-plane offsets, and chapters use generic `Chapter N` titles because Blu-ray MPLS files do not store chapter names.
- Linux only for ISO mounting (`udisksctl` / `mount -t udf`). Passing an already-mounted `BDMV` directory skips mounting.

## License

MIT. See [LICENSE](LICENSE).
