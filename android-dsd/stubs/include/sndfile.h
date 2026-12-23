/* SPDX-License-Identifier: GPL-3.0-or-later */
/*
 * Minimal libsndfile API shim for the SDR Scan Android DSD-FME build.
 *
 * DSD-FME reads raw PCM16 LE mono from stdin with sf_read_short() and writes
 * decoded PCM with write(2).  The shim implements raw PCM16 LE input (with an
 * internal buffer so reading one sample at a time is not a syscall storm) and
 * raw PCM output.  WAV files are never used by the server.
 */
#ifndef SDRSCAN_SNDFILE_SHIM_H
#define SDRSCAN_SNDFILE_SHIM_H

#include <stddef.h>
#include <stdint.h>
#include <sys/types.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef int64_t sf_count_t;
typedef struct SNDFILE_tag SNDFILE;

typedef struct SF_INFO {
    sf_count_t frames;
    int samplerate;
    int channels;
    int format;
    int sections;
    int seekable;
} SF_INFO;

enum {
    SFM_READ = 0x10,
    SFM_WRITE = 0x20,
    SFM_RDWR = 0x30
};

#define SF_FORMAT_WAV      0x010000
#define SF_FORMAT_RAW      0x040000
#define SF_FORMAT_PCM_16   0x0002
#define SF_ENDIAN_LITTLE   0x10000000

SNDFILE *sf_open(const char *path, int mode, SF_INFO *sfinfo);
SNDFILE *sf_open_fd(int fd, int mode, SF_INFO *sfinfo, int close_desc);
int sf_close(SNDFILE *sndfile);
sf_count_t sf_read_short(SNDFILE *sndfile, short *ptr, sf_count_t items);
sf_count_t sf_write_short(SNDFILE *sndfile, const short *ptr, sf_count_t items);
int sf_write_sync(SNDFILE *sndfile);
const char *sf_strerror(SNDFILE *sndfile);

#ifdef __cplusplus
}
#endif

#endif
