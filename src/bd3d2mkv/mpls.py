from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path

TICKS_PER_SECOND = 45000


class MplsError(ValueError):
    """Raised when a Blu-ray MPLS playlist cannot be parsed or lacks 3D data."""


@dataclass(frozen=True)
class StreamInfo:
    pid: int
    coding: int
    language: str
    stream_type: int = 1


@dataclass(frozen=True)
class PlayItem:
    base_clip: str
    dep_clip: str
    in_time: int
    out_time: int
    audio_streams: tuple[StreamInfo, ...]
    subtitle_streams: tuple[StreamInfo, ...]

    @property
    def duration_ticks(self) -> int:
        return max(0, self.out_time - self.in_time)


@dataclass(frozen=True)
class Chapter:
    index: int
    start_ticks: int
    end_ticks: int


@dataclass(frozen=True)
class Playlist3D:
    name: str
    mvc_base_view_r: bool
    play_items: tuple[PlayItem, ...]
    chapters: tuple[Chapter, ...]

    @property
    def duration_ticks(self) -> int:
        return sum(item.duration_ticks for item in self.play_items)

    @property
    def duration_seconds(self) -> float:
        return self.duration_ticks / TICKS_PER_SECOND


@dataclass(frozen=True)
class _RawPlayItem:
    base_clip: str
    in_time: int
    out_time: int
    audio_streams: tuple[StreamInfo, ...]
    subtitle_streams: tuple[StreamInfo, ...]


def _require(data: bytes, offset: int, size: int, ctx: str) -> bytes:
    if offset < 0 or size < 0 or offset + size > len(data):
        raise MplsError(f"Truncated MPLS {ctx} at offset {offset} (need {size} bytes)")
    return data[offset : offset + size]


def _decode_lang(raw: bytes) -> str:
    text = raw.split(b"\x00", 1)[0].decode("ascii", errors="ignore").strip().lower()
    if len(text) == 3 and text.isalpha():
        return text
    return ""


def _parse_stream_pid(entry: bytes) -> tuple[int, int]:
    if not entry:
        return 0, 0
    stream_type = entry[0]
    if stream_type == 1 and len(entry) >= 3:
        return stream_type, struct.unpack(">H", entry[1:3])[0]
    if stream_type == 2 and len(entry) >= 5:
        return stream_type, struct.unpack(">H", entry[3:5])[0]
    if stream_type in (3, 4) and len(entry) >= 4:
        return stream_type, struct.unpack(">H", entry[2:4])[0]
    return stream_type, 0


def _parse_stream_list(
    item: bytes,
    pos: int,
    count: int,
    *,
    is_pg: bool,
) -> tuple[list[StreamInfo], int]:
    streams: list[StreamInfo] = []
    for _ in range(count):
        entry_len = _require(item, pos, 1, "stream entry length")[0]
        entry = _require(item, pos + 1, entry_len, "stream entry")
        pos += 1 + entry_len

        attr_len = _require(item, pos, 1, "stream attr length")[0]
        attr = _require(item, pos + 1, attr_len, "stream attr")
        pos += 1 + attr_len

        stream_type, pid = _parse_stream_pid(entry)
        coding = attr[0] if len(attr) >= 1 else 0
        if is_pg:
            if coding == 0x92:
                # textST stores character_code at attr[1] and ISO 639-2 language at attr[2:5].
                lang = _decode_lang(attr[2:5]) if len(attr) >= 5 else ""
            else:
                lang = _decode_lang(attr[1:4]) if len(attr) >= 4 else ""
        else:
            lang = _decode_lang(attr[2:5]) if len(attr) >= 5 else ""
        streams.append(StreamInfo(pid=pid, coding=coding, language=lang, stream_type=stream_type))
    return streams, pos


def _parse_play_items(data: bytes, pl_pos: int) -> list[_RawPlayItem]:
    _pl_len, _res, num_items, _num_subpaths = struct.unpack(
        ">IHHH", _require(data, pl_pos, 10, "PlayList header")
    )
    pos = pl_pos + 10
    raw_items: list[_RawPlayItem] = []

    for idx in range(num_items):
        item_len = struct.unpack(">H", _require(data, pos, 2, f"PlayItem[{idx}] length"))[0]
        item = _require(data, pos + 2, item_len, f"PlayItem[{idx}]")
        pos += 2 + item_len

        clip_name = _require(item, 0, 5, "clip name").decode("ascii", errors="ignore")
        if len(clip_name) != 5 or not clip_name.isalnum():
            raise MplsError(f"Invalid clip name {clip_name!r} in PlayItem[{idx}]")
        in_time, out_time = struct.unpack(">II", _require(item, 12, 8, "PlayItem times"))
        is_multi_angle = (_require(item, 10, 1, "PlayItem flags")[0] & 0x10) != 0

        stn_off = 32
        if is_multi_angle:
            num_angles = _require(item, 32, 1, "multi-angle count")[0]
            if num_angles < 1:
                raise MplsError(f"Invalid multi-angle count {num_angles} in PlayItem[{idx}]")
            stn_off = 34 + (num_angles - 1) * 10

        _stn_len = struct.unpack(">H", _require(item, stn_off, 2, "STN length"))[0]
        counts = struct.unpack(">BBBBBBBB", _require(item, stn_off + 4, 8, "STN counts"))
        num_v, num_a, num_pg = counts[0], counts[1], counts[2]
        spos = stn_off + 16

        _, spos = _parse_stream_list(item, spos, num_v, is_pg=False)
        audio_streams, spos = _parse_stream_list(item, spos, num_a, is_pg=False)
        sub_streams, _ = _parse_stream_list(item, spos, num_pg, is_pg=True)

        raw_items.append(
            _RawPlayItem(
                base_clip=f"{clip_name}.m2ts",
                in_time=in_time,
                out_time=out_time,
                audio_streams=tuple(audio_streams),
                subtitle_streams=tuple(sub_streams),
            )
        )
    return raw_items


def _parse_mvc_subpath_clips(data: bytes, ext_pos: int) -> dict[int, str]:
    if ext_pos == 0:
        return {}
    ext_len = struct.unpack(">I", _require(data, ext_pos, 4, "ExtensionData length"))[0]
    if ext_len == 0:
        return {}
    _data_start, _r0, _r1, _r2, num_entries = struct.unpack(
        ">IBBBB", _require(data, ext_pos + 4, 8, "ExtensionData header")
    )
    clips: dict[int, str] = {}
    pos = ext_pos + 12

    for _ in range(num_entries):
        id1, id2, start_addr, length = struct.unpack(
            ">HHII", _require(data, pos, 12, "ExtensionData entry")
        )
        pos += 12
        if id1 != 2 or id2 != 2:
            continue

        sp_data = _require(data, ext_pos + start_addr, length, "SubPathExt")
        _tbl_len, num_sp = struct.unpack(">IH", _require(sp_data, 0, 6, "SubPathExt header"))
        q = 6
        for _ in range(num_sp):
            sp_len, _sp_r1, sp_type, _sp_r2, _sp_flags, num_spi = struct.unpack(
                ">IBBHBB", _require(sp_data, q, 10, "SubPath header")
            )
            if sp_len < 6:
                raise MplsError(f"Invalid SubPath length {sp_len} (must be >= 6)")
            subpath = _require(sp_data, q + 4, sp_len, "SubPath")
            r = 6
            if sp_type == 8:
                for _ in range(num_spi):
                    spi_len = struct.unpack(
                        ">H", _require(subpath, r, 2, "SubPlayItem length")
                    )[0]
                    spi = _require(subpath, r + 2, spi_len, "SubPlayItem")
                    r += 2 + spi_len
                    if len(spi) < 24:
                        raise MplsError(
                            f"Truncated MVC SubPlayItem (need >= 24 bytes, got {len(spi)})"
                        )
                    if (spi[12] & 0x01) != 0:
                        raise MplsError("Multi-clip MVC SubPlayItem entries are not supported")
                    clip_name = spi[0:5].decode("ascii", errors="ignore")
                    if len(clip_name) != 5 or not clip_name.isalnum():
                        raise MplsError(f"Invalid MVC clip name {clip_name!r}")
                    sync_item_id = struct.unpack(">H", spi[22:24])[0]
                    clips[sync_item_id] = f"{clip_name}.m2ts"
            q += 4 + sp_len
    return clips


def _parse_chapters(data: bytes, mark_pos: int, play_items: list[PlayItem]) -> tuple[Chapter, ...]:
    if mark_pos == 0:
        return ()
    _mlen, num_marks = struct.unpack(">IH", _require(data, mark_pos, 6, "PlayListMark header"))
    offsets: list[int] = []
    acc = 0
    for item in play_items:
        offsets.append(acc)
        acc += item.duration_ticks
    total_ticks = acc

    collected: set[int] = set()
    mpos = mark_pos + 6
    for _ in range(num_marks):
        _res, mtype, item_ref, mtime, _entry_es, _dur = struct.unpack(
            ">BBHIHI", _require(data, mpos, 14, "PlayListMark entry")
        )
        mpos += 14
        if mtype != 1 or item_ref >= len(play_items):
            continue
        item = play_items[item_ref]
        local_rel = min(max(0, mtime - item.in_time), item.duration_ticks)
        collected.add(offsets[item_ref] + local_rel)

    mark_starts = sorted(collected)
    if not mark_starts and total_ticks > 0:
        mark_starts = [0]

    chapters: list[Chapter] = []
    for idx, start in enumerate(mark_starts):
        end = mark_starts[idx + 1] if idx + 1 < len(mark_starts) else total_ticks
        if end > start:
            chapters.append(Chapter(index=idx + 1, start_ticks=start, end_ticks=end))
    return tuple(chapters)


def parse_mpls(data: bytes, name: str) -> Playlist3D:
    magic, _version, pl_pos, mark_pos, ext_pos = struct.unpack(
        ">4s4sIII", _require(data, 0, 20, "header")
    )
    if magic != b"MPLS":
        raise MplsError(f"{name}: invalid magic {magic!r} (expected b'MPLS')")
    if pl_pos == 0:
        raise MplsError(f"{name}: missing PlayList offset")

    app_flags = struct.unpack(">H", _require(data, 56, 2, "AppInfoPlayList flags"))[0]
    mvc_base_view_r = ((app_flags >> 12) & 1) == 1

    raw_items = _parse_play_items(data, pl_pos)
    if not raw_items:
        raise MplsError(f"{name}: playlist contains no PlayItems")

    dep_clips = _parse_mvc_subpath_clips(data, ext_pos)
    if not dep_clips:
        raise MplsError(f"{name}: playlist does not contain a 3D MVC extension subpath")

    play_items: list[PlayItem] = []
    for idx, raw in enumerate(raw_items):
        dep = dep_clips.get(idx)
        if dep is None:
            raise MplsError(f"{name}: missing MVC dependent clip for PlayItem[{idx}]")
        play_items.append(
            PlayItem(
                base_clip=raw.base_clip,
                dep_clip=dep,
                in_time=raw.in_time,
                out_time=raw.out_time,
                audio_streams=raw.audio_streams,
                subtitle_streams=raw.subtitle_streams,
            )
        )

    chapters = _parse_chapters(data, mark_pos, play_items)
    return Playlist3D(
        name=name,
        mvc_base_view_r=mvc_base_view_r,
        play_items=tuple(play_items),
        chapters=chapters,
    )


def find_3d_playlists(bdmv_dir: Path) -> list[Playlist3D]:
    playlist_dir = bdmv_dir / "PLAYLIST"
    if not playlist_dir.is_dir():
        raise MplsError(f"Missing PLAYLIST directory in {bdmv_dir}")

    try:
        entries = sorted(playlist_dir.iterdir())
    except OSError as exc:
        raise MplsError(f"Failed to list playlists in {playlist_dir}: {exc}") from exc

    found: list[Playlist3D] = []
    for path in entries:
        if path.suffix.lower() != ".mpls" or not path.is_file():
            continue
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise MplsError(f"Failed to read playlist {path}: {exc}") from exc
        try:
            found.append(parse_mpls(data, path.name))
        except MplsError:
            # Skip non-3D or unsupported playlists when scanning a disc.
            continue
    found.sort(key=lambda pl: pl.duration_ticks, reverse=True)
    return found


def select_playlist(bdmv_dir: Path, playlist_name: str | None) -> Playlist3D:
    playlist_dir = bdmv_dir / "PLAYLIST"
    if playlist_name is not None:
        normalized = playlist_name.strip()
        if not normalized.lower().endswith(".mpls"):
            normalized = f"{normalized}.mpls"
        if not playlist_dir.is_dir():
            raise MplsError(f"Missing PLAYLIST directory in {bdmv_dir}")
        target_lower = normalized.lower()
        try:
            entries = list(playlist_dir.iterdir())
        except OSError as exc:
            raise MplsError(f"Failed to list playlists in {playlist_dir}: {exc}") from exc
        target = next(
            (p for p in entries if p.is_file() and p.name.lower() == target_lower),
            None,
        )
        if target is None:
            raise MplsError(f"Playlist not found: {playlist_dir / normalized}")
        try:
            data = target.read_bytes()
        except OSError as exc:
            raise MplsError(f"Failed to read playlist {target}: {exc}") from exc
        return parse_mpls(data, target.name)

    playlists = find_3d_playlists(bdmv_dir)
    if not playlists:
        raise MplsError(f"No 3D MVC playlists found in {playlist_dir}")
    return playlists[0]


def _escape_ffmeta(value: str) -> str:
    out = value.replace("\\", "\\\\")
    for ch in ("=", ";", "#", "\r", "\n"):
        out = out.replace(ch, f"\\{ch}")
    return out


def format_ffmetadata(playlist: Playlist3D, title: str) -> str:
    lines = [
        ";FFMETADATA1",
        f"title={_escape_ffmeta(title)}",
    ]
    for ch in playlist.chapters:
        lines.extend(
            [
                "",
                "[CHAPTER]",
                f"TIMEBASE=1/{TICKS_PER_SECOND}",
                f"START={ch.start_ticks}",
                f"END={ch.end_ticks}",
                f"title=Chapter {ch.index}",
            ]
        )
    return "\n".join(lines) + "\n"
