#define _FILE_OFFSET_BITS 64
#include "m2ts_mvc_core.h"

#include <errno.h>
#include <limits.h>
#include <stdlib.h>
#include <string.h>

#define M2TS_PKT_SIZE 192u
#define TS_PKT_SIZE 188u
#define M2TS_IO_BUF_SIZE (4u * 1024u * 1024u)
#define M2TS_INIT_BUF_SIZE (1024u * 1024u)
#define M2TS_MAX_PES_SIZE (64u * 1024u * 1024u)
#define NAL_TYPE_AUD 9u
#define NAL_TYPE_EOS 10u
#define NAL_TYPE_EOB 11u

uint64_t m2ts_parse_pts(const uint8_t p[5]) {
    return ((uint64_t)((p[0] >> 1) & 0x07u) << 30) |
           ((uint64_t)p[1] << 22) |
           ((uint64_t)((p[2] >> 1) & 0x7Fu) << 15) |
           ((uint64_t)p[3] << 7) |
           ((uint64_t)((p[4] >> 1) & 0x7Fu));
}

static int ensure_cap(uint8_t **buf, size_t *cap, size_t needed) {
    if (needed > M2TS_MAX_PES_SIZE) {
        errno = EFBIG;
        return -1;
    }
    if (needed <= *cap) {
        return 0;
    }
    size_t ncap = (*cap > 0) ? *cap : M2TS_INIT_BUF_SIZE;
    while (ncap < needed) {
        if (ncap > M2TS_MAX_PES_SIZE / 2u) {
            ncap = M2TS_MAX_PES_SIZE;
            break;
        }
        ncap *= 2u;
    }
    uint8_t *nb = realloc(*buf, ncap);
    if (!nb) {
        return -1;
    }
    *buf = nb;
    *cap = ncap;
    return 0;
}

static int append_bytes(uint8_t **buf, size_t *len, size_t *cap, const uint8_t *src, size_t n) {
    if (n > SIZE_MAX - *len) {
        return -1;
    }
    if (ensure_cap(buf, cap, *len + n) != 0) {
        return -1;
    }
    memcpy(*buf + *len, src, n);
    *len += n;
    return 0;
}

static int unpack_pes(const uint8_t *pes, size_t plen, M2tsPes *out) {
    if (plen < 9u || pes[0] != 0u || pes[1] != 0u || pes[2] != 1u) {
        return 0;
    }
    if ((pes[3] & 0xF0u) != 0xE0u) {
        return 0;
    }
    uint8_t flags2 = pes[7];
    uint8_t hdr_len = pes[8];
    size_t es_off = 9u + (size_t)hdr_len;
    if (es_off >= plen) {
        return 0;
    }
    out->has_pts = 0;
    out->pts = 0;
    if ((flags2 & 0x80u) != 0u && hdr_len >= 5u) {
        out->has_pts = 1;
        out->pts = m2ts_parse_pts(pes + 9);
    }
    out->data = pes + es_off;
    out->len = plen - es_off;
    return 1;
}

static int move_buf_to_pending(M2tsReader *r, M2tsPes *out) {
    uint8_t *tmp_buf = r->pending_buf;
    size_t tmp_cap = r->pending_cap;
    r->pending_buf = r->buf;
    r->pending_cap = r->cap;
    r->buf = tmp_buf;
    r->cap = tmp_cap;
    size_t plen = r->len;
    r->len = 0;
    return unpack_pes(r->pending_buf, plen, out);
}

int m2ts_reader_open(M2tsReader *r, const char *path, uint16_t pid) {
    memset(r, 0, sizeof(*r));
    r->pid = pid;
    r->fp = fopen(path, "rb");
    if (!r->fp) {
        return -1;
    }
    r->io_buf = malloc(M2TS_IO_BUF_SIZE);
    if (!r->io_buf) {
        m2ts_reader_close(r);
        errno = ENOMEM;
        return -1;
    }
    setvbuf(r->fp, (char *)r->io_buf, _IOFBF, M2TS_IO_BUF_SIZE);
    return 0;
}

void m2ts_reader_close(M2tsReader *r) {
    if (!r) {
        return;
    }
    if (r->fp) {
        fclose(r->fp);
    }
    free(r->buf);
    free(r->pending_buf);
    free(r->io_buf);
    memset(r, 0, sizeof(*r));
}

int m2ts_reader_next_pes(M2tsReader *r, M2tsPes *out) {
    uint8_t pkt[M2TS_PKT_SIZE];
    while (1) {
        size_t got = fread(pkt, 1, M2TS_PKT_SIZE, r->fp);
        if (got != M2TS_PKT_SIZE) {
            if (ferror(r->fp)) {
                return -1;
            }
            if (r->started && r->len > 0u) {
                r->started = 0;
                int rc = move_buf_to_pending(r, out);
                if (rc != 0) {
                    return rc;
                }
            }
            return 0;
        }
        const uint8_t *ts = pkt + 4;
        if (ts[0] != 0x47u || (ts[1] & 0x80u) != 0u) {
            continue;
        }
        uint16_t pid = (uint16_t)(((uint16_t)(ts[1] & 0x1Fu) << 8) | ts[2]);
        if (pid != r->pid) {
            continue;
        }
        int pusi = (ts[1] & 0x40u) != 0u;
        uint8_t afc = (uint8_t)((ts[3] >> 4) & 0x03u);
        if (afc == 0u || afc == 2u) {
            continue;
        }
        size_t off = 4u;
        if (afc == 3u) {
            uint8_t af_len = ts[4];
            off = 5u + (size_t)af_len;
            if (off >= TS_PKT_SIZE) {
                continue;
            }
        }
        if (pusi) {
            if (r->started && r->len > 0u) {
                int rc = move_buf_to_pending(r, out);
                if (append_bytes(&r->buf, &r->len, &r->cap, ts + off, TS_PKT_SIZE - off) != 0) {
                    return -1;
                }
                if (rc == 1) {
                    return 1;
                }
                continue;
            }
            r->started = 1;
            r->len = 0;
        }
        if (r->started) {
            if (append_bytes(&r->buf, &r->len, &r->cap, ts + off, TS_PKT_SIZE - off) != 0) {
                return -1;
            }
        }
    }
}

static size_t find_start_code(const uint8_t *b, size_t start, size_t end, size_t *sc_len) {
    for (size_t i = start; i + 2u < end; i++) {
        if (b[i] == 0u && b[i + 1u] == 0u) {
            if (b[i + 2u] == 1u) {
                *sc_len = 3u;
                return i;
            }
            if (b[i + 2u] == 0u && i + 3u < end && b[i + 3u] == 1u) {
                *sc_len = 4u;
                return i;
            }
        }
    }
    return end;
}

static int write_filtered_nals(const uint8_t *data, size_t len, FILE *out, int strip_aud) {
    size_t sc_len = 0u;
    size_t pos = find_start_code(data, 0u, len, &sc_len);
    while (pos < len) {
        size_t nal_start = pos + sc_len;
        size_t next_sc_len = 0u;
        size_t next = find_start_code(data, nal_start, len, &next_sc_len);
        if (nal_start < next) {
            uint8_t ntype = data[nal_start] & 0x1Fu;
            int drop = (ntype == NAL_TYPE_EOS || ntype == NAL_TYPE_EOB ||
                        (strip_aud && ntype == NAL_TYPE_AUD));
            if (!drop) {
                size_t chunk = next - pos;
                if (fwrite(data + pos, 1, chunk, out) != chunk) {
                    return -1;
                }
            }
        }
        pos = next;
        sc_len = next_sc_len;
    }
    return 0;
}

int mvc_write_dep_nals(const uint8_t *data, size_t len, FILE *out) {
    return write_filtered_nals(data, len, out, 1);
}

int mvc_pipe_pair(const char *base_path,
                  const char *dep_path,
                  uint64_t max_aus,
                  FILE *out,
                  MvcPipeStats *stats) {
    M2tsReader base;
    M2tsReader dep;
    memset(&base, 0, sizeof(base));
    memset(&dep, 0, sizeof(dep));

    if (m2ts_reader_open(&base, base_path, M2TS_PID_BASE_VIDEO) != 0) {
        fprintf(stderr, "m2ts_mvc_pipe: failed to open base '%s': %s\n", base_path, strerror(errno));
        return -1;
    }
    if (m2ts_reader_open(&dep, dep_path, M2TS_PID_DEP_VIDEO) != 0) {
        fprintf(stderr, "m2ts_mvc_pipe: failed to open dependent '%s': %s\n", dep_path, strerror(errno));
        m2ts_reader_close(&base);
        return -1;
    }

    int rc = 0;
    uint64_t pair_aus = 0;
    while (max_aus == 0u || stats->aus < max_aus) {
        M2tsPes b_pes;
        M2tsPes d_pes;
        errno = 0;
        int hb = m2ts_reader_next_pes(&base, &b_pes);
        int b_err = errno;
        if (hb < 0) {
            fprintf(stderr,
                    "m2ts_mvc_pipe: read error in base '%s': %s\n",
                    base_path,
                    b_err ? strerror(b_err) : "I/O or PES size error");
            rc = -1;
            break;
        }
        errno = 0;
        int hd = m2ts_reader_next_pes(&dep, &d_pes);
        int d_err = errno;
        if (hd < 0) {
            fprintf(stderr,
                    "m2ts_mvc_pipe: read error in dependent '%s': %s\n",
                    dep_path,
                    d_err ? strerror(d_err) : "I/O or PES size error");
            rc = -1;
            break;
        }
        if (hb == 0 || hd == 0) {
            if (hb != hd) {
                stats->length_mismatch = 1;
                fprintf(stderr,
                        "m2ts_mvc_pipe: warning: stream length mismatch in '%s' / '%s' at pair_au=%llu\n",
                        base_path,
                        dep_path,
                        (unsigned long long)pair_aus);
            }
            break;
        }
        if (b_pes.has_pts && d_pes.has_pts && b_pes.pts != d_pes.pts) {
            stats->pts_mismatches++;
            if (stats->pts_mismatches <= 10u) {
                fprintf(stderr,
                        "m2ts_mvc_pipe: warning: PTS mismatch at au=%llu: base=%llu dep=%llu\n",
                        (unsigned long long)stats->aus,
                        (unsigned long long)b_pes.pts,
                        (unsigned long long)d_pes.pts);
            }
        }
        if (write_filtered_nals(b_pes.data, b_pes.len, out, 0) != 0) {
            fprintf(stderr, "m2ts_mvc_pipe: write error (base): %s\n", strerror(errno));
            rc = -1;
            break;
        }
        if (mvc_write_dep_nals(d_pes.data, d_pes.len, out) != 0) {
            fprintf(stderr, "m2ts_mvc_pipe: write error (dependent): %s\n", strerror(errno));
            rc = -1;
            break;
        }
        pair_aus++;
        stats->aus++;
    }

    m2ts_reader_close(&base);
    m2ts_reader_close(&dep);
    return rc;
}
