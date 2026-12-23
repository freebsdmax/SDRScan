/* SPDX-License-Identifier: GPL-3.0-or-later */
/*
 * Minimal glibc preload shim for the SDRplay API on Android.
 *
 * Android has no /dev/shm.  SDRplay API 3.15 places its service/client shared
 * memory and robust-mutex blocks through shm_open()/shm_unlink(); redirect
 * those names into the app-private directory given by SDRPLAY_SHM_DIR.
 */
#define _GNU_SOURCE
#include <fcntl.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <unistd.h>

static const char *shm_dir(void) {
    const char *dir = getenv("SDRPLAY_SHM_DIR");
    return (dir && dir[0]) ? dir : "/data/local/tmp/sdrp/shm";
}

static int make_path(const char *name, char *out, size_t out_size) {
    const char *dir = shm_dir();
    if (!name) name = "";
    while (*name == '/') name++;
    if (mkdir(dir, 0700) != 0 && access(dir, W_OK) != 0) {
        return -1;
    }
    int n = snprintf(out, out_size, "%s/%s", dir, name[0] ? name : "default");
    if (n < 0 || (size_t)n >= out_size) {
        return -1;
    }
    return 0;
}

int shm_open(const char *name, int oflag, mode_t mode) {
    char path[512];
    if (make_path(name, path, sizeof(path)) != 0) {
        return -1;
    }
    return open(path, oflag | O_CLOEXEC, mode);
}

int shm_unlink(const char *name) {
    char path[512];
    if (make_path(name, path, sizeof(path)) != 0) {
        return -1;
    }
    return unlink(path);
}
