#define _FILE_OFFSET_BITS 64
#include "m2ts_mvc_core.h"

#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define STDOUT_BUF_SIZE (4u * 1024u * 1024u)

static void usage(const char *prog) {
    fprintf(stderr,
            "usage: %s [--max-aus N] <base1.m2ts> <dep1.m2ts> [<base2.m2ts> <dep2.m2ts> ...]\n",
            prog);
}

static int parse_u64(const char *s, uint64_t *out) {
    if (s[0] < '0' || s[0] > '9') {
        return -1;
    }
    char *end = NULL;
    errno = 0;
    unsigned long long val = strtoull(s, &end, 10);
    if (errno != 0 || end == s || *end != '\0') {
        return -1;
    }
    *out = (uint64_t)val;
    return 0;
}

int main(int argc, char **argv) {
    int idx = 1;
    uint64_t max_aus = 0;

    if (idx < argc && strcmp(argv[idx], "--max-aus") == 0) {
        if (idx + 1 >= argc || parse_u64(argv[idx + 1], &max_aus) != 0) {
            fprintf(stderr, "m2ts_mvc_pipe: invalid --max-aus value\n");
            usage(argv[0]);
            return 2;
        }
        idx += 2;
    }

    int remaining = argc - idx;
    if (remaining < 2 || (remaining % 2) != 0) {
        usage(argv[0]);
        return 2;
    }

    char *out_buf = malloc(STDOUT_BUF_SIZE);
    if (!out_buf) {
        fprintf(stderr, "m2ts_mvc_pipe: out of memory\n");
        return 1;
    }
    setvbuf(stdout, out_buf, _IOFBF, STDOUT_BUF_SIZE);

    MvcPipeStats stats = {0};
    int rc = 0;
    for (int i = idx; i < argc; i += 2) {
        if (max_aus > 0u && stats.aus >= max_aus) {
            break;
        }
        if (mvc_pipe_pair(argv[i], argv[i + 1], max_aus, stdout, &stats) != 0) {
            rc = 1;
            break;
        }
    }

    if (fflush(stdout) != 0) {
        fprintf(stderr, "m2ts_mvc_pipe: flush failed: %s\n", strerror(errno));
        rc = 1;
    }
    if (fclose(stdout) != 0) {
        fprintf(stderr, "m2ts_mvc_pipe: close stdout failed: %s\n", strerror(errno));
        rc = 1;
    }
    free(out_buf);

    fprintf(stderr,
            "m2ts_mvc_pipe: aus=%llu pts_mismatches=%llu length_mismatch=%d\n",
            (unsigned long long)stats.aus,
            (unsigned long long)stats.pts_mismatches,
            stats.length_mismatch);
    if (rc == 0 && stats.aus == 0u) {
        fprintf(stderr, "m2ts_mvc_pipe: no access units found on video PIDs 0x%04x / 0x%04x\n",
                M2TS_PID_BASE_VIDEO, M2TS_PID_DEP_VIDEO);
        return 1;
    }
    return rc;
}
