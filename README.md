# bd3d2mkv

`bd3d2mkv` converts local Blu-ray 3D (H.264 MVC) ISO images, disc roots, and `BDMV` directories into 10-bit HEVC Over-Under (Top-and-Bottom) MKV files that Plex can Direct Play to a 3D projector or TV. Standard `ffmpeg` ignores the dependent MVC eye stream on Blu-ray 3D discs, so `bd3d2mkv` pairs a small C M2TS interleaver (`bin/m2ts_mvc_pipe`) with the open-source `edge264-mvc` decoder and passes both eyes to `ffmpeg`.

## Requirements

- Linux with Python 3.10+
- `ffmpeg` and `ffprobe` with `libx265` and/or `hevc_nvenc` (Main 10 support)
- `udisksctl` for mounting `.iso` files without root (or `mount` with UDF support as root)
- `gcc`, `make`, and `git` only if building from source

## Install

### Prebuilt release (Linux x86_64)

Download `bd3d2mkv-linux-x64.tar.gz` from [GitHub Releases](https://github.com/danilovsergei/bd3d2mkv/releases) and extract it:

```sh
tar -xzf bd3d2mkv-linux-x64.tar.gz
cd bd3d2mkv
./bd3d2mkv --version
```

The tarball bundles `bd3d2mkv`, `bin/m2ts_mvc_pipe`, and `third_party/edge264-mvc/edge264mvc_test` (with `libedge264mvc.so.2`). You still need Python 3.10+, `ffmpeg`/`ffprobe`, and ISO mounting tools installed on the host.

### Build from source

```sh
git clone https://github.com/danilovsergei/bd3d2mkv.git
cd bd3d2mkv
make
make decoder
```

`make` compiles `bin/m2ts_mvc_pipe` from `csrc/`. `make decoder` clones `jens-duttke/edge264-mvc` into `third_party/edge264-mvc`, checks out commit `825f8a5aa5995ed9f7889404ea0803ebe776bd68`, and builds `third_party/edge264-mvc/edge264mvc_test`. If you already have `edge264mvc_test` elsewhere, put it on `PATH` or pass `--decoder /path/to/edge264mvc_test`.

## Usage

By default `bd3d2mkv` selects the longest 3D MVC playlist, outputs `3840x2160` Full Over-Under (`SAR 1:1`, `DAR 16:9`, Left eye on top, Right eye on bottom), and probes `hevc_nvenc` before falling back to `libx265`. It writes `<stem>.3D-OU-4K.mkv` next to the source (stripping `.iso` if present). Passing `/path/to/Movie/BDMV` writes `/path/to/Movie.3D-OU-4K.mkv` next to the disc folder; `--mode half-ou` uses the `.3D-hOU.mkv` suffix.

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

To play the output file on Plex, start playback (two stacked frames will appear) and switch your projector or TV into Top-and-Bottom (Over-Under) 3D mode.

## Examples

Inspect detected 3D playlists, eye order, clips, audio PIDs, and subtitle PIDs:

```sh
./bd3d2mkv "/path/to/Movie 3D.iso" --info
```

```text
00000.mpls: 01:52:32 (1 clip(s), left-is-base, 23 chapters)
  clip 0: base=00000.m2ts dep=00001.m2ts
  audio: 0x1100:rus
  subtitles: 0x1200:rus
```

Convert an ISO to `3840x2160` Full Over-Under with an explicit output path (omit `-o` to write `/path/to/Movie 3D.3D-OU-4K.mkv`):

```sh
./bd3d2mkv "/path/to/Movie 3D.iso" -o "/path/to/Movie (2018) 3D-OU-4K.mkv"
```

Convert to `1920x1080` Half Over-Under for projectors or TVs that only accept 1080p Top-and-Bottom 3D input:

```sh
./bd3d2mkv "/path/to/Movie 3D.iso" --mode half-ou
```

Force CPU encoding with `libx265` and a custom CRF:

```sh
./bd3d2mkv "/path/to/Movie 3D.iso" --encoder libx265 --cq 18
```

Convert a specific playlist from an extracted `BDMV` directory (accepts `00000.mpls` or `00000`):

```sh
./bd3d2mkv "/path/to/Movie/BDMV" --playlist 00000 --overwrite
```

## Limitations

- No network or SSH streaming; mount remote shares locally or run `bd3d2mkv` on a host with direct disk access.
- Re-encoding to HEVC is lossy (including at the default `--cq 16`). Blu-ray 3D MVC discs cannot be stream-copied into Top-and-Bottom format.
- `full-ou` (`3840x2160`) requires a Plex client and display that Direct Play 4K and allow Top-and-Bottom 3D at 2160p input. If yours limits Top-and-Bottom 3D to 1080p, use `--mode half-ou`.
- Subtitle tracks are copied verbatim without stereoscopic depth-plane offsets, and chapters use generic `Chapter N` titles because Blu-ray MPLS files do not store chapter names.
- ISO mounting is Linux-only (`udisksctl` / `mount -t udf`). Passing an already-mounted `BDMV` directory skips mounting.

## Internals and development

See [docs/INTERNALS.md](https://github.com/danilovsergei/bd3d2mkv/blob/main/docs/INTERNALS.md) for how the pipeline works, known caveats, and how to run the test suite.

## License

MIT. See [LICENSE](LICENSE).
