#define _POSIX_C_SOURCE 200809L
#include "m2ts_mvc_core.h"

#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static void encode_pts(uint64_t pts, uint8_t out[5]) {
    out[0] = (uint8_t)(0x21u | (((pts >> 30) & 0x07u) << 1));
    out[1] = (uint8_t)((pts >> 22) & 0xFFu);
    out[2] = (uint8_t)(0x01u | (((pts >> 15) & 0x7Fu) << 1));
    out[3] = (uint8_t)((pts >> 7) & 0xFFu);
    out[4] = (uint8_t)(0x01u | ((pts & 0x7Fu) << 1));
}

static size_t build_pes_stream(uint8_t stream_id,
                               uint64_t pts,
                               int include_pts,
                               const uint8_t *es,
                               size_t es_len,
                               uint8_t *out) {
    out[0] = 0x00;
    out[1] = 0x00;
    out[2] = 0x01;
    out[3] = stream_id;
    out[4] = 0x00;
    out[5] = 0x00;
    out[6] = 0x80;
    out[7] = include_pts ? 0x80 : 0x00;
    out[8] = include_pts ? 5 : 0;
    size_t hdr = 9;
    if (include_pts) {
        encode_pts(pts, out + 9);
        hdr += 5;
    }
    memcpy(out + hdr, es, es_len);
    return hdr + es_len;
}

static void write_m2ts_packet(FILE *fp, uint16_t pid, int pusi, int tei, const uint8_t *payload, size_t len, uint8_t af_pad) {
    uint8_t pkt[192];
    memset(pkt, 0xFF, sizeof(pkt));
    pkt[4] = 0x47;
    pkt[5] = (uint8_t)((tei ? 0x80 : 0x00) | (pusi ? 0x40 : 0x00) | ((pid >> 8) & 0x1F));
    pkt[6] = (uint8_t)(pid & 0xFF);
    size_t off = 8;
    if (af_pad > 0) {
        pkt[7] = 0x30;
        pkt[8] = (uint8_t)(af_pad - 1);
        memset(pkt + 9, 0x00, (size_t)(af_pad - 1));
        off = 8 + af_pad;
    } else {
        pkt[7] = 0x10;
    }
    assert(off + len <= sizeof(pkt));
    memcpy(pkt + off, payload, len);
    assert(fwrite(pkt, 1, sizeof(pkt), fp) == sizeof(pkt));
}

static void write_pes_as_m2ts_ex(FILE *fp,
                                 uint16_t pid,
                                 uint8_t stream_id,
                                 uint64_t pts,
                                 int include_pts,
                                 const uint8_t *es,
                                 size_t es_len,
                                 uint8_t first_af) {
    uint8_t pes[4096];
    size_t plen = build_pes_stream(stream_id, pts, include_pts, es, es_len, pes);
    size_t pos = 0;
    int first = 1;
    while (pos < plen) {
        size_t remaining = plen - pos;
        uint8_t af = first ? first_af : 0;
        size_t max_payload = 184 - af;
        size_t chunk = remaining;
        if (chunk > max_payload) {
            chunk = max_payload;
        } else if (chunk < max_payload) {
            af = (uint8_t)(184 - chunk);
        }
        write_m2ts_packet(fp, pid, first, 0, pes + pos, chunk, af);
        pos += chunk;
        first = 0;
    }
}

static void write_pes_as_m2ts(FILE *fp, uint16_t pid, uint64_t pts, const uint8_t *es, size_t es_len, uint8_t first_af) {
    write_pes_as_m2ts_ex(fp, pid, 0xE0, pts, 1, es, es_len, first_af);
}

static FILE *make_temp_file(void) {
    FILE *fp = tmpfile();
    assert(fp != NULL);
    return fp;
}

static void make_temp_path(char path[64], const char *tag) {
    int n = snprintf(path, 64, "/tmp/bd3d2mkv_%s_XXXXXX", tag);
    assert(n > 0 && n < 64);
    int fd = mkstemp(path);
    assert(fd >= 0);
    close(fd);
}

static void test_parse_pts_33bit(void) {
    uint64_t expected = 0x1ABCDEF15ULL;
    uint8_t raw[5];
    encode_pts(expected, raw);
    assert(m2ts_parse_pts(raw) == expected);

    uint64_t zero = 0ULL;
    encode_pts(zero, raw);
    assert(m2ts_parse_pts(raw) == zero);
}

static void test_reader_filters_pid_tei_non_video_and_flushes_eof(void) {
    char path[64];
    make_temp_path(path, "reader");
    FILE *fp = fopen(path, "wb");
    assert(fp != NULL);

    /* Corrupt sync byte packet should be skipped. */
    uint8_t bad[192];
    memset(bad, 0x00, sizeof(bad));
    assert(fwrite(bad, 1, sizeof(bad), fp) == sizeof(bad));

    /* Unrelated PID and transport_error_indicator packet should be ignored. */
    uint8_t noise[] = {0xAA, 0xBB, 0xCC};
    write_m2ts_packet(fp, 0x1100, 1, 0, noise, sizeof(noise), 0);
    write_m2ts_packet(fp, M2TS_PID_BASE_VIDEO, 1, 1, noise, sizeof(noise), 0);

    /* Non-video stream_id (0xBD) should be dropped cleanly. */
    const uint8_t non_vid[] = {0, 0, 1, 0x01, 0x99};
    write_pes_as_m2ts_ex(fp, M2TS_PID_BASE_VIDEO, 0xBD, 111, 1, non_vid, sizeof(non_vid), 0);

    /* Valid PES #1 spanning 2 TS packets with adaptation field padding. */
    uint8_t es1[220];
    memset(es1, 0x11, sizeof(es1));
    es1[0] = 0;
    es1[1] = 0;
    es1[2] = 1;
    es1[3] = 0x09;
    es1[4] = 0x10;
    write_pes_as_m2ts(fp, M2TS_PID_BASE_VIDEO, 378000000ULL, es1, sizeof(es1), 4);

    /* Valid PES #2 without PTS (flushed on EOF). */
    const uint8_t es2[] = {0, 0, 0, 1, 0x01, 0x22, 0x33};
    write_pes_as_m2ts_ex(fp, M2TS_PID_BASE_VIDEO, 0xE0, 0, 0, es2, sizeof(es2), 0);
    fclose(fp);

    M2tsReader r;
    assert(m2ts_reader_open(&r, path, M2TS_PID_BASE_VIDEO) == 0);

    M2tsPes pes;
    assert(m2ts_reader_next_pes(&r, &pes) == 1);
    assert(pes.has_pts == 1);
    assert(pes.pts == 378000000ULL);
    assert(pes.len == sizeof(es1));
    assert(memcmp(pes.data, es1, sizeof(es1)) == 0);

    assert(m2ts_reader_next_pes(&r, &pes) == 1);
    assert(pes.has_pts == 0);
    assert(pes.len == sizeof(es2));
    assert(memcmp(pes.data, es2, sizeof(es2)) == 0);

    assert(m2ts_reader_next_pes(&r, &pes) == 0);
    m2ts_reader_close(&r);
    assert(unlink(path) == 0);
}

static void test_write_dep_nals_strips_aud_eos_and_eob(void) {
    /* NALs: AUD(9, 3-byte), AUD(9, 4-byte), SubsetSPS(15), EOS(10), PPS(8), EOB(11), SliceExt(20). */
    const uint8_t dep[] = {
        0x00, 0x00, 0x01, 0x09, 0x10,
        0x00, 0x00, 0x00, 0x01, 0x09, 0x20,
        0x00, 0x00, 0x00, 0x01, 0x6F, 0xAA,
        0x00, 0x00, 0x01, 0x0A,
        0x00, 0x00, 0x01, 0x68, 0xBB,
        0x00, 0x00, 0x01, 0x0B,
        0x00, 0x00, 0x00, 0x01, 0x34, 0xDD,
    };
    const uint8_t expected[] = {
        0x00, 0x00, 0x00, 0x01, 0x6F, 0xAA,
        0x00, 0x00, 0x01, 0x68, 0xBB,
        0x00, 0x00, 0x00, 0x01, 0x34, 0xDD,
    };

    FILE *out = make_temp_file();
    assert(mvc_write_dep_nals(dep, sizeof(dep), out) == 0);
    assert(fflush(out) == 0);
    assert(ftell(out) == (long)sizeof(expected));
    rewind(out);
    uint8_t got[64];
    assert(fread(got, 1, sizeof(expected), out) == sizeof(expected));
    assert(memcmp(got, expected, sizeof(expected)) == 0);
    fclose(out);
}

static void test_pipe_pair_counts_mismatches_strips_eos_and_respects_max_aus(void) {
    char base_path[64], dep_path[64];
    make_temp_path(base_path, "base");
    make_temp_path(dep_path, "dep");

    FILE *bf = fopen(base_path, "wb");
    FILE *df = fopen(dep_path, "wb");
    assert(bf != NULL && df != NULL);

    /* Base AU 0 includes EOS(10) and EOB(11), which must be stripped before dep NALs. */
    const uint8_t base0[] = {0, 0, 1, 0x09, 0x10, 0, 0, 1, 0x65, 0x01, 0, 0, 1, 0x0A, 0, 0, 1, 0x0B};
    const uint8_t dep0[] = {0, 0, 1, 0x09, 0x10, 0, 0, 1, 0x6F, 0x02, 0, 0, 1, 0x34, 0x03};
    const uint8_t base1[] = {0, 0, 1, 0x01, 0x04};
    const uint8_t dep1[] = {0, 0, 1, 0x34, 0x05};
    const uint8_t base2[] = {0, 0, 1, 0x01, 0x06};
    const uint8_t dep2[] = {0, 0, 1, 0x34, 0x07};

    write_pes_as_m2ts(bf, M2TS_PID_BASE_VIDEO, 1000, base0, sizeof(base0), 0);
    write_pes_as_m2ts(df, M2TS_PID_DEP_VIDEO, 1000, dep0, sizeof(dep0), 0);
    write_pes_as_m2ts(bf, M2TS_PID_BASE_VIDEO, 4754, base1, sizeof(base1), 0);
    write_pes_as_m2ts(df, M2TS_PID_DEP_VIDEO, 4999, dep1, sizeof(dep1), 0);
    write_pes_as_m2ts(bf, M2TS_PID_BASE_VIDEO, 8507, base2, sizeof(base2), 0);
    write_pes_as_m2ts(df, M2TS_PID_DEP_VIDEO, 8507, dep2, sizeof(dep2), 0);
    fclose(bf);
    fclose(df);

    FILE *out = make_temp_file();
    MvcPipeStats stats = {0};
    assert(mvc_pipe_pair(base_path, dep_path, 2, out, &stats) == 0);
    assert(stats.aus == 2);
    assert(stats.pts_mismatches == 1);
    assert(stats.length_mismatch == 0);

    const uint8_t expected[] = {
        0, 0, 1, 0x09, 0x10, 0, 0, 1, 0x65, 0x01,
        0, 0, 1, 0x6F, 0x02, 0, 0, 1, 0x34, 0x03,
        0, 0, 1, 0x01, 0x04,
        0, 0, 1, 0x34, 0x05,
    };
    assert(fflush(out) == 0);
    assert(ftell(out) == (long)sizeof(expected));
    rewind(out);
    uint8_t got[64];
    assert(fread(got, 1, sizeof(expected), out) == sizeof(expected));
    assert(memcmp(got, expected, sizeof(expected)) == 0);
    fclose(out);

    assert(unlink(base_path) == 0);
    assert(unlink(dep_path) == 0);
}

static void test_pipe_pair_flags_unequal_stream_lengths(void) {
    char base_path[64], dep_path[64];
    make_temp_path(base_path, "lenb");
    make_temp_path(dep_path, "lend");

    FILE *bf = fopen(base_path, "wb");
    FILE *df = fopen(dep_path, "wb");
    assert(bf != NULL && df != NULL);

    const uint8_t es[] = {0, 0, 1, 0x01, 0xAA};
    write_pes_as_m2ts(bf, M2TS_PID_BASE_VIDEO, 1000, es, sizeof(es), 0);
    write_pes_as_m2ts(bf, M2TS_PID_BASE_VIDEO, 4754, es, sizeof(es), 0);
    write_pes_as_m2ts(df, M2TS_PID_DEP_VIDEO, 1000, es, sizeof(es), 0);
    fclose(bf);
    fclose(df);

    FILE *out = make_temp_file();
    MvcPipeStats stats = {0};
    assert(mvc_pipe_pair(base_path, dep_path, 0, out, &stats) == 0);
    assert(stats.aus == 1);
    assert(stats.length_mismatch == 1);
    fclose(out);

    assert(unlink(base_path) == 0);
    assert(unlink(dep_path) == 0);
}

static void test_reader_skips_bad_af_and_swaps_buffers_across_pes(void) {
    char path[64];
    make_temp_path(path, "swap");
    FILE *fp = fopen(path, "wb");
    assert(fp != NULL);

    /* Malformed adaptation field length overflowing TS packet should be skipped safely. */
    uint8_t bad_af[192];
    memset(bad_af, 0x00, sizeof(bad_af));
    bad_af[4] = 0x47;
    bad_af[5] = 0x10;
    bad_af[6] = 0x11;
    bad_af[7] = 0x30;
    bad_af[8] = 200;
    assert(fwrite(bad_af, 1, sizeof(bad_af), fp) == sizeof(bad_af));

    const uint8_t es0[] = {0, 0, 1, 0x01, 0x10};
    const uint8_t es1[] = {0, 0, 1, 0x01, 0x20, 0x21};
    const uint8_t es2[] = {0, 0, 1, 0x01, 0x30, 0x31, 0x32};
    write_pes_as_m2ts(fp, M2TS_PID_BASE_VIDEO, 100, es0, sizeof(es0), 0);
    write_pes_as_m2ts(fp, M2TS_PID_BASE_VIDEO, 200, es1, sizeof(es1), 0);
    write_pes_as_m2ts(fp, M2TS_PID_BASE_VIDEO, 300, es2, sizeof(es2), 0);
    fclose(fp);

    M2tsReader r;
    assert(m2ts_reader_open(&r, path, M2TS_PID_BASE_VIDEO) == 0);
    M2tsPes pes;
    assert(m2ts_reader_next_pes(&r, &pes) == 1 && pes.pts == 100 && pes.len == sizeof(es0));
    assert(memcmp(pes.data, es0, sizeof(es0)) == 0);
    assert(m2ts_reader_next_pes(&r, &pes) == 1 && pes.pts == 200 && pes.len == sizeof(es1));
    assert(memcmp(pes.data, es1, sizeof(es1)) == 0);
    assert(m2ts_reader_next_pes(&r, &pes) == 1 && pes.pts == 300 && pes.len == sizeof(es2));
    assert(memcmp(pes.data, es2, sizeof(es2)) == 0);
    assert(m2ts_reader_next_pes(&r, &pes) == 0);
    m2ts_reader_close(&r);
    assert(unlink(path) == 0);
}

static void test_reader_grows_buffer_past_init_size(void) {
    char path[64];
    make_temp_path(path, "big");
    FILE *fp = fopen(path, "wb");
    assert(fp != NULL);

    /* Write a single ~1.1 MiB PES payload to exercise realloc growth past 1 MiB. */
    size_t target = 1150000u;
    uint8_t header[14];
    size_t hlen = build_pes_stream(0xE0, 12345, 1, header, 0, header);
    size_t written = 0;
    int first = 1;
    uint8_t chunk[184];
    while (written < target) {
        size_t pos = 0;
        if (first) {
            memcpy(chunk, header, hlen);
            pos = hlen;
            first = 0;
        }
        size_t fill = sizeof(chunk) - pos;
        if (written + fill > target) {
            fill = target - written;
        }
        memset(chunk + pos, 0xAB, fill);
        size_t total = pos + fill;
        uint8_t af = (total < sizeof(chunk)) ? (uint8_t)(sizeof(chunk) - total) : 0;
        write_m2ts_packet(fp, M2TS_PID_BASE_VIDEO, (pos > 0), 0, chunk, total, af);
        written += fill;
    }
    fclose(fp);

    M2tsReader r;
    assert(m2ts_reader_open(&r, path, M2TS_PID_BASE_VIDEO) == 0);
    M2tsPes pes;
    assert(m2ts_reader_next_pes(&r, &pes) == 1);
    assert(pes.has_pts == 1 && pes.pts == 12345);
    assert(pes.len == target);
    assert(pes.data[0] == 0xAB && pes.data[target - 1] == 0xAB);
    assert(m2ts_reader_next_pes(&r, &pes) == 0);
    m2ts_reader_close(&r);
    assert(unlink(path) == 0);
}

int main(void) {
    test_parse_pts_33bit();
    test_reader_filters_pid_tei_non_video_and_flushes_eof();
    test_write_dep_nals_strips_aud_eos_and_eob();
    test_pipe_pair_counts_mismatches_strips_eos_and_respects_max_aus();
    test_pipe_pair_flags_unequal_stream_lengths();
    test_reader_skips_bad_af_and_swaps_buffers_across_pes();
    test_reader_grows_buffer_past_init_size();
    puts("all C checks passed");
    return 0;
}
