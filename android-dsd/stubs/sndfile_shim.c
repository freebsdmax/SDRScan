/* SPDX-License-Identifier: GPL-3.0-or-later */
#include <sndfile.h>

#include <errno.h>
#include <fcntl.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#define SHIM_BUF_BYTES 16384

struct SNDFILE_tag {
    int fd;
    int mode;
    int close_desc;
    unsigned char buf[SHIM_BUF_BYTES];
    size_t pos;
    size_t len;
    int eof;
    int error;
};

static int raw_fd_mode(int mode)
{
    if (mode == SFM_READ) {
        return O_RDONLY;
    }
    if (mode == SFM_WRITE) {
        return O_WRONLY | O_CREAT | O_TRUNC;
    }
    return O_RDWR;
}

SNDFILE *sf_open_fd(int fd, int mode, SF_INFO *sfinfo, int close_desc)
{
    SNDFILE *sf;
    (void)sfinfo;
    if (fd < 0) {
        return NULL;
    }
    sf = calloc(1, sizeof(*sf));
    if (!sf) {
        return NULL;
    }
    sf->fd = fd;
    sf->mode = mode;
    sf->close_desc = close_desc;
    return sf;
}

SNDFILE *sf_open(const char *path, int mode, SF_INFO *sfinfo)
{
    int fd;
    SNDFILE *sf;
    if (!path) {
        return NULL;
    }
    fd = open(path, raw_fd_mode(mode), 0666);
    if (fd < 0) {
        return NULL;
    }
    sf = sf_open_fd(fd, mode, sfinfo, 1);
    if (!sf) {
        close(fd);
    }
    return sf;
}

int sf_close(SNDFILE *sndfile)
{
    if (!sndfile) {
        return 0;
    }
    if (sndfile->close_desc) {
        close(sndfile->fd);
    }
    free(sndfile);
    return 0;
}

static int refill(SNDFILE *sf)
{
    ssize_t n;
    if (sf->eof) {
        return 0;
    }
    for (;;) {
        n = read(sf->fd, sf->buf, SHIM_BUF_BYTES);
        if (n > 0) {
            sf->pos = 0;
            sf->len = (size_t)n;
            return 1;
        }
        if (n == 0) {
            sf->eof = 1;
            return 0;
        }
        if (errno == EINTR) {
            continue;
        }
        sf->error = errno;
        sf->eof = 1;
        return 0;
    }
}

sf_count_t sf_read_short(SNDFILE *sndfile, short *ptr, sf_count_t items)
{
    sf_count_t done = 0;
    if (!sndfile || !ptr || items <= 0) {
        return 0;
    }
    while (done < items) {
        unsigned char lo, hi;
        if (sndfile->len - sndfile->pos < 2) {
            /* Preserve a trailing odd byte, then refill the buffer. */
            if (sndfile->pos < sndfile->len) {
                sndfile->buf[0] = sndfile->buf[sndfile->pos];
                sndfile->len = 1;
            } else {
                sndfile->len = 0;
            }
            sndfile->pos = 0;
            while (!sndfile->eof && sndfile->len < SHIM_BUF_BYTES) {
                ssize_t n = read(sndfile->fd, sndfile->buf + sndfile->len,
                                 SHIM_BUF_BYTES - sndfile->len);
                if (n > 0) {
                    sndfile->len += (size_t)n;
                    break;
                }
                if (n == 0) {
                    sndfile->eof = 1;
                    break;
                }
                if (errno == EINTR) {
                    continue;
                }
                sndfile->error = errno;
                sndfile->eof = 1;
                break;
            }
            if (sndfile->len < 2) {
                break;
            }
        }
        lo = sndfile->buf[sndfile->pos++];
        hi = sndfile->buf[sndfile->pos++];
        ptr[done++] = (short)((uint16_t)lo | ((uint16_t)hi << 8));
    }
    return done;
}

sf_count_t sf_write_short(SNDFILE *sndfile, const short *ptr, sf_count_t items)
{
    sf_count_t written = 0;
    if (!sndfile || !ptr || items <= 0) {
        return 0;
    }
    while (written < items) {
        const unsigned char *src = (const unsigned char *)(ptr + written);
        size_t bytes = (size_t)(items - written) * 2;
        ssize_t n = write(sndfile->fd, src, bytes);
        if (n > 0) {
            written += (sf_count_t)((size_t)n / 2);
            if ((size_t)n % 2) {
                /* Extremely unlikely partial sample write; keep simple. */
                sndfile->error = EIO;
                break;
            }
            continue;
        }
        if (n < 0 && errno == EINTR) {
            continue;
        }
        sndfile->error = n < 0 ? errno : EIO;
        break;
    }
    return written;
}

int sf_write_sync(SNDFILE *sndfile)
{
    (void)sndfile;
    return 0;
}

const char *sf_strerror(SNDFILE *sndfile)
{
    (void)sndfile;
    return "SDR Scan libsndfile shim (raw PCM16 LE)";
}
