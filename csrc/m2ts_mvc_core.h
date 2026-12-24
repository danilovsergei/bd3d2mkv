#ifndef M2TS_MVC_CORE_H
#define M2TS_MVC_CORE_H

#include <stddef.h>
#include <stdint.h>
#include <stdio.h>

#define M2TS_PID_BASE_VIDEO 0x1011u
#define M2TS_PID_DEP_VIDEO 0x1012u

typedef struct {
    FILE *fp;
    uint16_t pid;
    uint8_t *io_buf;
    uint8_t *buf;
    size_t len;
    size_t cap;
    uint8_t *pending_buf;
    size_t pending_cap;
    int started;
    int io_error;
} M2tsReader;

typedef struct {
    const uint8_t *data;
    size_t len;
    int has_pts;
    uint64_t pts;
} M2tsPes;

typedef struct {
    uint64_t aus;
    uint64_t pts_mismatches;
    int length_mismatch;
} MvcPipeStats;

uint64_t m2ts_parse_pts(const uint8_t p[5]);
int m2ts_reader_open(M2tsReader *r, const char *path, uint16_t pid);
/* Returns 1 on PES, 0 on EOF, -1 on I/O or allocation error. */
int m2ts_reader_next_pes(M2tsReader *r, M2tsPes *out);
void m2ts_reader_close(M2tsReader *r);
/* Writes dependent MVC NAL units, stripping redundant AUD (NAL type 9). */
int mvc_write_dep_nals(const uint8_t *data, size_t len, FILE *out);
/* Interleaves one base/dependent M2TS pair into Annex-B on out. */
int mvc_pipe_pair(const char *base_path,
                  const char *dep_path,
                  uint64_t max_aus,
                  FILE *out,
                  MvcPipeStats *stats);

#endif
