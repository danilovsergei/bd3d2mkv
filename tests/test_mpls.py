from __future__ import annotations

import struct
import tempfile
import unittest
from pathlib import Path

from bd3d2mkv.mpls import (
    MplsError,
    find_3d_playlists,
    format_ffmetadata,
    parse_mpls,
    select_playlist,
)


def _build_stream_pair(
    pid: int,
    coding: int,
    lang: bytes,
    *,
    is_pg: bool = False,
    stream_type: int = 1,
) -> bytes:
    if stream_type == 2:
        entry = struct.pack(">BBBH", 0x02, 0x00, 0x00, pid) + bytes(4)
    elif stream_type in (3, 4):
        entry = struct.pack(">BBH", stream_type, 0x00, pid) + bytes(5)
    else:
        entry = struct.pack(">BH", 0x01, pid) + bytes(6)

    if is_pg:
        if coding == 0x92:
            attr = bytes([coding, 0x01]) + lang[:3].ljust(3, b"\x00")
        else:
            attr = bytes([coding]) + lang[:3].ljust(3, b"\x00") + b"\x00"
    else:
        attr = bytes([coding, 0x61]) + lang[:3].ljust(3, b"\x00")
    return bytes([len(entry)]) + entry + bytes([len(attr)]) + attr


def _build_playitem(
    clip_name: str,
    in_time: int,
    out_time: int,
    audio: list[tuple[int, int, bytes]],
    subs: list[tuple[int, int, bytes]],
    *,
    multi_angle: bool = False,
    audio_stream_type: int = 1,
    sub_stream_type: int = 1,
) -> bytes:
    video_entry = _build_stream_pair(0x1011, 0x1B, b"")
    audio_bytes = b"".join(
        _build_stream_pair(pid, coding, lang, stream_type=audio_stream_type)
        for pid, coding, lang in audio
    )
    pg_bytes = b"".join(
        _build_stream_pair(pid, coding, lang, is_pg=True, stream_type=sub_stream_type)
        for pid, coding, lang in subs
    )
    counts = struct.pack(">BBBBBBBB", 1, len(audio), len(subs), 0, 0, 0, 0, 0)
    stn_body = b"\x00\x00" + counts + bytes(4) + video_entry + audio_bytes + pg_bytes
    stn = struct.pack(">H", len(stn_body)) + stn_body

    flags_byte = 0x10 if multi_angle else 0x00
    angle_block = (bytes([2, 0]) + bytes(10)) if multi_angle else b""
    body = (
        clip_name.encode("ascii")
        + b"M2TS"
        + bytes([0, flags_byte, 0])
        + struct.pack(">II", in_time, out_time)
        + bytes(8)
        + bytes([0, 0, 0, 0])
        + angle_block
        + stn
    )
    return struct.pack(">H", len(body)) + body


def _build_mvc_ext(
    sub_items: list[tuple[str, int, int, int]],
    *,
    multi_clip_flag: bool = False,
    truncate_spi: bool = False,
) -> bytes:
    spis = b""
    for dep_clip, in_time, out_time, sync_item_id in sub_items:
        spi_flags = 0x00000001 if multi_clip_flag else 0x00000002
        spi_body = (
            dep_clip.encode("ascii")
            + b"M2TS"
            + struct.pack(">IBIIHI", spi_flags, 0, in_time, out_time, sync_item_id, in_time)
        )
        if truncate_spi:
            spi_body = spi_body[:20]
        spis += struct.pack(">H", len(spi_body)) + spi_body

    sp_body = struct.pack(">BBHBB", 0, 8, 0, 0, len(sub_items)) + spis
    sp_ext = struct.pack(">IH", 4 + len(sp_body), 1) + struct.pack(">I", len(sp_body)) + sp_body
    start_addr = 12 + 12
    entry = struct.pack(">HHII", 2, 2, start_addr, len(sp_ext))
    total = start_addr + len(sp_ext)
    return struct.pack(">IIBBBB", total - 4, start_addr, 0, 0, 0, 1) + entry + sp_ext


def _build_mpls(
    items: list[bytes],
    marks: list[tuple[int, int, int]],
    mvc_sub_items: list[tuple[str, int, int, int]] | None = None,
    mvc_base_view_r: bool = False,
    *,
    raw_ext: bytes | None = None,
) -> bytes:
    flags = 0x1000 if mvc_base_view_r else 0x0000
    app_info = struct.pack(">IBBH", 14, 0, 1, 0) + bytes(8) + struct.pack(">H", flags)
    pl_body = struct.pack(">HHH", 0, len(items), 0) + b"".join(items)
    playlist = struct.pack(">I", len(pl_body)) + pl_body

    mark_bytes = b"".join(
        struct.pack(">BBHIHI", 0, mtype, item_ref, mtime, 0xFFFF, 0)
        for mtype, item_ref, mtime in marks
    )
    marks_sec = struct.pack(">IH", 2 + len(mark_bytes), len(marks)) + mark_bytes

    header_len = 40
    pl_pos = header_len + len(app_info)
    mark_pos = pl_pos + len(playlist)
    if raw_ext is not None:
        ext = raw_ext
    elif mvc_sub_items is not None:
        ext = _build_mvc_ext(mvc_sub_items)
    else:
        ext = b""
    ext_pos = mark_pos + len(marks_sec) if ext else 0
    header = struct.pack(">4s4sIII", b"MPLS", b"0200", pl_pos, mark_pos, ext_pos) + bytes(20)
    return header + app_info + playlist + marks_sec + ext


class MplsParserTests(unittest.TestCase):
    def test_parses_single_item_3d_playlist_streams_and_chapters(self) -> None:
        item = _build_playitem(
            "00000",
            189000000,
            492847291,
            audio=[(0x1100, 0x81, b"rus")],
            subs=[(0x1200, 0x90, b"rus")],
        )
        raw = _build_mpls(
            items=[item],
            marks=[(1, 0, 202500000), (1, 0, 189000000), (2, 0, 210000000)],
            mvc_sub_items=[("00001", 189000000, 492847291, 0)],
            mvc_base_view_r=False,
        )

        pl = parse_mpls(raw, "00000.mpls")
        self.assertEqual(pl.name, "00000.mpls")
        self.assertFalse(pl.mvc_base_view_r)
        self.assertEqual(pl.play_items[0].base_clip, "00000.m2ts")
        self.assertEqual(pl.play_items[0].dep_clip, "00001.m2ts")
        self.assertEqual(pl.play_items[0].audio_streams[0].language, "rus")
        self.assertEqual(pl.play_items[0].subtitle_streams[0].language, "rus")
        self.assertEqual(len(pl.chapters), 2)
        self.assertEqual(pl.chapters[0].start_ticks, 0)
        self.assertEqual(pl.chapters[0].end_ticks, 13500000)
        self.assertEqual(pl.chapters[1].start_ticks, 13500000)
        self.assertEqual(pl.chapters[1].end_ticks, 492847291 - 189000000)

    def test_parses_seamless_branching_and_right_base_eye_flag(self) -> None:
        item0 = _build_playitem("00010", 45000, 94500, [(0x1100, 0x81, b"eng")], [])
        item1 = _build_playitem("00012", 45000, 135000, [(0x1100, 0x81, b"eng")], [])
        raw = _build_mpls(
            items=[item0, item1],
            marks=[(1, 0, 45000), (1, 1, 90000)],
            mvc_sub_items=[("00013", 45000, 135000, 1), ("00011", 45000, 94500, 0)],
            mvc_base_view_r=True,
        )

        pl = parse_mpls(raw, "00800.mpls")
        self.assertTrue(pl.mvc_base_view_r)
        self.assertEqual([p.base_clip for p in pl.play_items], ["00010.m2ts", "00012.m2ts"])
        self.assertEqual([p.dep_clip for p in pl.play_items], ["00011.m2ts", "00013.m2ts"])
        self.assertEqual(pl.duration_ticks, 49500 + 90000)
        self.assertEqual(pl.chapters[0].end_ticks, 49500 + 45000)
        self.assertEqual(pl.chapters[1].end_ticks, 49500 + 90000)

    def test_parses_multi_angle_stream_types_and_textst_language(self) -> None:
        item = _build_playitem(
            "00000",
            0,
            90000,
            audio=[(0x1101, 0x81, b"eng")],
            subs=[(0x1205, 0x92, b"jpn")],
            multi_angle=True,
            audio_stream_type=2,
            sub_stream_type=3,
        )
        raw = _build_mpls(
            items=[item],
            marks=[(1, 0, 0)],
            mvc_sub_items=[("00001", 0, 90000, 0)],
        )
        pl = parse_mpls(raw, "00000.mpls")
        aud = pl.play_items[0].audio_streams[0]
        sub = pl.play_items[0].subtitle_streams[0]
        self.assertEqual((aud.stream_type, aud.pid, aud.language), (2, 0x1101, "eng"))
        self.assertEqual((sub.stream_type, sub.pid, sub.language), (3, 0x1205, "jpn"))

    def test_rejects_bad_magic_empty_items_and_malformed_extensions(self) -> None:
        with self.assertRaises(MplsError):
            parse_mpls(b"NOPE" + bytes(60), "bad.mpls")
        with self.assertRaises(MplsError):
            parse_mpls(b"MPLS0200", "short.mpls")

        no_items = _build_mpls(items=[], marks=[], mvc_sub_items=[("00001", 0, 90000, 0)])
        with self.assertRaises(MplsError):
            parse_mpls(no_items, "empty.mpls")

        missing_dep = _build_mpls(
            items=[
                _build_playitem("00000", 0, 90000, [], []),
                _build_playitem("00002", 0, 90000, [], []),
            ],
            marks=[(1, 0, 0)],
            mvc_sub_items=[("00001", 0, 90000, 0)],
        )
        with self.assertRaises(MplsError):
            parse_mpls(missing_dep, "missing_dep.mpls")

        trunc_spi = _build_mpls(
            items=[_build_playitem("00000", 0, 90000, [], [])],
            marks=[],
            raw_ext=_build_mvc_ext([("00001", 0, 90000, 0)], truncate_spi=True),
        )
        with self.assertRaises(MplsError):
            parse_mpls(trunc_spi, "trunc_spi.mpls")

        multi_clip = _build_mpls(
            items=[_build_playitem("00000", 0, 90000, [], [])],
            marks=[],
            raw_ext=_build_mvc_ext([("00001", 0, 90000, 0)], multi_clip_flag=True),
        )
        with self.assertRaises(MplsError):
            parse_mpls(multi_clip, "multi_clip.mpls")

        zero_ext = _build_mpls(
            items=[_build_playitem("00000", 0, 90000, [], [])],
            marks=[],
            raw_ext=bytes(4),
        )
        with self.assertRaises(MplsError):
            parse_mpls(zero_ext, "zero_ext.mpls")

    def test_find_and_select_playlist_case_insensitively(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pl_dir = Path(tmp) / "PLAYLIST"
            pl_dir.mkdir(parents=True)
            short_3d = _build_mpls(
                items=[_build_playitem("00000", 0, 90000, [], [])],
                marks=[(1, 0, 0)],
                mvc_sub_items=[("00001", 0, 90000, 0)],
            )
            long_3d = _build_mpls(
                items=[_build_playitem("00002", 0, 450000, [], [])],
                marks=[(1, 0, 0)],
                mvc_sub_items=[("00003", 0, 450000, 0)],
            )
            plain_2d = _build_mpls(
                items=[_build_playitem("00004", 0, 900000, [], [])],
                marks=[(1, 0, 0)],
                mvc_sub_items=None,
            )
            (pl_dir / "00001.MPLS").write_bytes(short_3d)
            (pl_dir / "00002.mpls").write_bytes(long_3d)
            (pl_dir / "00003.mpls").write_bytes(plain_2d)

            found = find_3d_playlists(Path(tmp))
            self.assertEqual([p.name for p in found], ["00002.mpls", "00001.MPLS"])
            self.assertEqual(select_playlist(Path(tmp), None).name, "00002.mpls")
            self.assertEqual(select_playlist(Path(tmp), "00001").name, "00001.MPLS")
            with self.assertRaises(MplsError):
                select_playlist(Path(tmp), "00003.mpls")

    def test_format_ffmetadata_emits_escaped_title_and_chapters(self) -> None:
        item = _build_playitem("00000", 0, 90000, [], [])
        raw = _build_mpls(
            items=[item],
            marks=[(1, 0, 0), (1, 0, 45000)],
            mvc_sub_items=[("00001", 0, 90000, 0)],
        )
        pl = parse_mpls(raw, "00000.mpls")
        meta = format_ffmetadata(pl, "Ralph=3D;Movie\r\nCut")
        self.assertIn(";FFMETADATA1", meta)
        self.assertIn("title=Ralph\\=3D\\;Movie\\\r\\\nCut", meta)
        self.assertIn("TIMEBASE=1/45000", meta)
        self.assertIn("START=0\nEND=45000\ntitle=Chapter 1", meta)
        self.assertIn("START=45000\nEND=90000\ntitle=Chapter 2", meta)

    def test_skips_non_mvc_ext_and_sp_type_and_handles_zero_chapter_marks(self) -> None:
        item = _build_playitem("00000", 0, 90000, [], [])
        # Build ExtensionData with a non-MVC entry (2,1) plus sp_type=5 and sp_type=8.
        sp_other = struct.pack(">BBHBB", 0, 5, 0, 0, 0)
        mvc_spi_body = b"00001M2TS" + struct.pack(">IBIIHI", 0x00000002, 0, 0, 90000, 0, 0)
        sp_mvc = struct.pack(">BBHBB", 0, 8, 0, 0, 1) + struct.pack(">H", len(mvc_spi_body)) + mvc_spi_body
        sp_ext_body = (
            struct.pack(">I", len(sp_other)) + sp_other
            + struct.pack(">I", len(sp_mvc)) + sp_mvc
        )
        sp_ext = struct.pack(">IH", len(sp_ext_body), 2) + sp_ext_body
        other_ext = b"\x00\x04\x00\x00"
        start_addr = 12 + 24
        entries = (
            struct.pack(">HHII", 2, 1, start_addr, len(other_ext))
            + struct.pack(">HHII", 2, 2, start_addr + len(other_ext), len(sp_ext))
        )
        raw_ext = (
            struct.pack(">IIBBBB", start_addr + len(other_ext) + len(sp_ext) - 4, start_addr, 0, 0, 0, 2)
            + entries
            + other_ext
            + sp_ext
        )
        raw = _build_mpls(items=[item], marks=[(2, 0, 0)], raw_ext=raw_ext)
        pl = parse_mpls(raw, "00000.mpls")
        self.assertEqual(pl.play_items[0].dep_clip, "00001.m2ts")
        self.assertEqual(len(pl.chapters), 1)
        self.assertEqual((pl.chapters[0].start_ticks, pl.chapters[0].end_ticks), (0, 90000))


if __name__ == "__main__":
    unittest.main()
