/* SPDX-License-Identifier: GPL-3.0-or-later */
/*
 * SDRplay API 3.15 helper for Android.
 *
 * The official SDRplay Linux ARM64 libraries are glibc binaries and cannot be
 * loaded into an Android (bionic) app process.  This helper is a small glibc
 * executable that runs under the bundled glibc loader, starts the bundled
 * sdrplay_apiService, talks to it through the real SDRplay API and exposes one
 * RSP as a simple local IQ stream for the Python server:
 *
 *   127.0.0.1:<port>  hello + int16 planar IQ frames + 8-byte commands
 *
 * USB access uses the patched libusb from android-usb: the Android app passes
 * its UsbDeviceConnection fd at descriptor 198 (TERMUX_USB_FD=198).
 *
 * Usage:
 *   sdrplay_bridge <port> <shm_dir> <loader> <lib_dir> <service> <log_path>
 *
 * log_path is accepted for symmetry with the Kotlin launcher; stdout/stderr
 * are already redirected to the log by the JNI launcher.
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <netinet/in.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#include "sdrplay_api.h"
#include "protocol.h"

#define USB_FD 198
#define RING_CAPACITY (8u * 1024u * 1024u)
#define MAX_FRAME_SAMPLES 524288u

static volatile sig_atomic_t g_stop = 0;

static void on_signal(int sig) {
    (void)sig;
    g_stop = 1;
}

static void on_sigsys(int sig, siginfo_t *info, void *uctx) {
    (void)sig; (void)uctx;
    char buf[160];
    int n = snprintf(buf, sizeof(buf), "sdrplay-bridge: SIGSYS syscall=%d code=%d\n",
                     info ? (int)info->si_syscall : -1, info ? (int)info->si_code : -1);
    if (n > 0) {
        ssize_t ignored = write(2, buf, (size_t)n);
        (void)ignored;
    }
    _exit(128);
}

static void log_msg(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    fprintf(stderr, "sdrplay-bridge: ");
    vfprintf(stderr, fmt, ap);
    fprintf(stderr, "\n");
    fflush(stderr);
    va_end(ap);
}

static uint32_t get_u32(const uint8_t *p) {
    uint32_t v;
    memcpy(&v, p, sizeof(v));
    return v;
}

static void put_u32(uint8_t *p, uint32_t v) {
    memcpy(p, &v, sizeof(v));
}

typedef struct Frame {
    struct Frame *next;
    uint32_t count;
    uint32_t flags;
    uint32_t seq;
    size_t bytes;
    uint8_t *data; /* count*2 bytes I followed by count*2 bytes Q */
} Frame;

typedef struct Bridge {
    sdrplay_api_DeviceT selected;
    HANDLE handle;
    sdrplay_api_DeviceParamsT *params;
    uint32_t rate;
    int manual_gain;
    double gain_db;
    int have_gain;
    int device_lost;
    int api_opened;
    int device_selected;
    int initialised;

    Frame *q_head;
    Frame *q_tail;
    size_t q_bytes;
    uint32_t q_seq;
    int q_next_reset;
    pthread_mutex_t q_mu;
} Bridge;

static Bridge g_bridge;
static pid_t g_service_pid = -1;

/* --------------------------------------------------------------- ring queue */

static void queue_clear_locked(Bridge *b, int reset_flag) {
    Frame *f = b->q_head;
    while (f) {
        Frame *next = f->next;
        free(f->data);
        free(f);
        f = next;
    }
    b->q_head = b->q_tail = NULL;
    b->q_bytes = 0;
    if (reset_flag) {
        b->q_next_reset = 1;
    }
}

static Frame *queue_pop(Bridge *b) {
    Frame *f;
    pthread_mutex_lock(&b->q_mu);
    f = b->q_head;
    if (f) {
        b->q_head = f->next;
        if (!b->q_head) {
            b->q_tail = NULL;
        }
        b->q_bytes -= f->bytes;
        f->next = NULL;
    }
    pthread_mutex_unlock(&b->q_mu);
    return f;
}

/* -------------------------------------------------------------- callbacks */

static void on_stream(short *xi, short *xq, sdrplay_api_StreamCbParamsT *params,
                      unsigned int numSamples, unsigned int reset, void *cbContext) {
    (void)params;
    Bridge *b = (Bridge *)cbContext;
    if (!b || g_stop || b->device_lost || !xi || !xq || numSamples == 0) {
        return;
    }
    if (numSamples > MAX_FRAME_SAMPLES) {
        return;
    }
    size_t half = (size_t)numSamples * 2u;
    size_t bytes = half * 2u;
    Frame *f = (Frame *)calloc(1, sizeof(*f));
    uint8_t *data = (uint8_t *)malloc(bytes);
    if (!f || !data) {
        free(f);
        free(data);
        return;
    }
    memcpy(data, xi, half);
    memcpy(data + half, xq, half);
    f->count = numSamples;
    f->bytes = bytes;
    f->data = data;

    pthread_mutex_lock(&b->q_mu);
    if (g_stop || b->device_lost) {
        pthread_mutex_unlock(&b->q_mu);
        free(data);
        free(f);
        return;
    }
    if (reset) {
        queue_clear_locked(b, 1);
    }
    if (bytes > RING_CAPACITY / 2u) {
        /* A single oversized callback cannot be queued; flag a gap. */
        b->q_next_reset = 1;
        pthread_mutex_unlock(&b->q_mu);
        free(data);
        free(f);
        return;
    }
    while (b->q_bytes + bytes + sizeof(Frame) > RING_CAPACITY && b->q_head) {
        Frame *old = b->q_head;
        b->q_head = old->next;
        if (!b->q_head) {
            b->q_tail = NULL;
        }
        b->q_bytes -= old->bytes;
        free(old->data);
        free(old);
        b->q_next_reset = 1;
    }
    f->flags = b->q_next_reset ? SDRPB_FRAME_FLAG_RESET : 0u;
    f->seq = b->q_seq++;
    b->q_next_reset = 0;
    b->q_bytes += bytes;
    if (b->q_tail) {
        b->q_tail->next = f;
    } else {
        b->q_head = f;
    }
    b->q_tail = f;
    pthread_mutex_unlock(&b->q_mu);
}

static void on_stream_b(short *xi, short *xq, sdrplay_api_StreamCbParamsT *params,
                        unsigned int numSamples, unsigned int reset, void *cbContext) {
    (void)xi; (void)xq; (void)params; (void)numSamples; (void)reset; (void)cbContext;
}

static void on_event(sdrplay_api_EventT eventId, sdrplay_api_TunerSelectT tuner,
                     sdrplay_api_EventParamsT *params, void *cbContext) {
    (void)tuner;
    (void)params;
    Bridge *b = (Bridge *)cbContext;
    switch (eventId) {
    case sdrplay_api_DeviceRemoved:
        log_msg("SDRplay device removed");
        if (b) b->device_lost = 1;
        break;
    case sdrplay_api_DeviceFailure:
        log_msg("SDRplay device failure");
        if (b) b->device_lost = 1;
        break;
    case sdrplay_api_PowerOverloadChange:
        log_msg("SDRplay power overload notification");
        break;
    case sdrplay_api_GainChange:
        break;
    case sdrplay_api_RspDuoModeChange:
        log_msg("SDRplay RSPduo mode change");
        break;
    default:
        break;
    }
}

/* ------------------------------------------------------------- SDRplay API */

static void fill_gain_fields(Bridge *b) {
    if (!b->params || !b->params->devParams || !b->params->rxChannelA) {
        return;
    }
    sdrplay_api_RxChannelParamsT *rx = b->params->rxChannelA;
    sdrplay_api_GainT *g = &rx->tunerParams.gain;
    if (!b->manual_gain) {
        g->gRdB = 40;
        g->LNAstate = 0;
        g->syncUpdate = 0;
        g->minGr = sdrplay_api_NORMAL_MIN_GR;
        rx->ctrlParams.agc.enable = sdrplay_api_AGC_50HZ;
        rx->ctrlParams.agc.setPoint_dBfs = -35;
    } else {
        double level = b->gain_db;
        if (!(level >= 0.0)) level = 0.0;
        if (level > 50.0) level = 50.0;
        g->gRdB = (int)llround(59.0 - level * 39.0 / 50.0);
        g->LNAstate = 0;
        g->syncUpdate = 0;
        g->minGr = sdrplay_api_NORMAL_MIN_GR;
        rx->ctrlParams.agc.enable = sdrplay_api_AGC_DISABLE;
        rx->ctrlParams.agc.setPoint_dBfs = -35;
    }
}

static void apply_gain(Bridge *b) {
    fill_gain_fields(b);
    if (!b->initialised) {
        return;
    }
    sdrplay_api_ErrT e = sdrplay_api_Update(b->handle, sdrplay_api_Tuner_A,
                                            sdrplay_api_Update_Tuner_Gr,
                                            sdrplay_api_Update_Ext1_None);
    if (e != sdrplay_api_Success) {
        log_msg("Update(Tuner_Gr) failed: %d (%s)", (int)e, sdrplay_api_GetErrorString(e));
    }
    e = sdrplay_api_Update(b->handle, sdrplay_api_Tuner_A,
                           sdrplay_api_Update_Ctrl_Agc,
                           sdrplay_api_Update_Ext1_None);
    if (e != sdrplay_api_Success) {
        log_msg("Update(Ctrl_Agc) failed: %d (%s)", (int)e, sdrplay_api_GetErrorString(e));
    }
}

static void set_frequency(Bridge *b, uint32_t freq) {
    if (!b->params || !b->params->rxChannelA) return;
    b->params->rxChannelA->tunerParams.rfFreq.rfHz = (double)freq;
    sdrplay_api_ErrT e = sdrplay_api_Update(b->handle, sdrplay_api_Tuner_A,
                                            sdrplay_api_Update_Tuner_Frf,
                                            sdrplay_api_Update_Ext1_None);
    if (e != sdrplay_api_Success) {
        log_msg("Update(Tuner_Frf=%u) failed: %d (%s)", freq, (int)e,
                sdrplay_api_GetErrorString(e));
    }
}

static void set_sample_rate(Bridge *b, uint32_t hz) {
    if (hz < 2000000u || hz > 3200000u) {
        log_msg("rejected sample rate %u", hz);
        return;
    }
    if (!b->params || !b->params->devParams || !b->params->rxChannelA) return;
    if (hz == b->rate) return;
    sdrplay_api_DevParamsT *dp = b->params->devParams;
    sdrplay_api_RxChannelParamsT *rx = b->params->rxChannelA;
    double old_fs = dp->fsFreq.fsHz;
    sdrplay_api_Bw_MHzT old_bw = rx->tunerParams.bwType;
    sdrplay_api_Bw_MHzT new_bw = hz >= 2400000u ? sdrplay_api_BW_5_000 : sdrplay_api_BW_1_536;
    dp->fsFreq.fsHz = (double)hz;
    rx->tunerParams.bwType = new_bw;
    sdrplay_api_ErrT e = sdrplay_api_Update(b->handle, sdrplay_api_Tuner_A,
                                            sdrplay_api_Update_Dev_Fs,
                                            sdrplay_api_Update_Ext1_None);
    if (e != sdrplay_api_Success) {
        log_msg("Update(Dev_Fs=%u) failed: %d (%s)", hz, (int)e,
                sdrplay_api_GetErrorString(e));
        dp->fsFreq.fsHz = old_fs;
        rx->tunerParams.bwType = old_bw;
        return;
    }
    e = sdrplay_api_Update(b->handle, sdrplay_api_Tuner_A,
                           sdrplay_api_Update_Tuner_BwType,
                           sdrplay_api_Update_Ext1_None);
    if (e != sdrplay_api_Success) {
        log_msg("Update(Tuner_BwType) failed: %d (%s)", (int)e,
                sdrplay_api_GetErrorString(e));
    }
    b->rate = hz;
    log_msg("sample rate -> %u", hz);
}

static void set_ppm(Bridge *b, int32_t milli_ppm) {
    if (!b->params || !b->params->devParams) return;
    b->params->devParams->ppm = (double)milli_ppm / 1000.0;
    sdrplay_api_ErrT e = sdrplay_api_Update(b->handle, sdrplay_api_Tuner_A,
                                            sdrplay_api_Update_Dev_Ppm,
                                            sdrplay_api_Update_Ext1_None);
    if (e != sdrplay_api_Success) {
        log_msg("Update(Dev_Ppm) failed: %d (%s)", (int)e, sdrplay_api_GetErrorString(e));
    }
}

static void handle_command(Bridge *b, uint32_t cmd, uint32_t value) {
    switch (cmd) {
    case SDRPB_CMD_SET_FREQ:
        set_frequency(b, value);
        break;
    case SDRPB_CMD_SET_RATE:
        set_sample_rate(b, value);
        break;
    case SDRPB_CMD_SET_GAIN_MODE:
        b->manual_gain = value != 0u;
        if (!b->manual_gain) {
            b->have_gain = 0;
        }
        apply_gain(b);
        break;
    case SDRPB_CMD_SET_GAIN:
        b->manual_gain = 1;
        b->gain_db = (double)value / 10.0;
        b->have_gain = 1;
        apply_gain(b);
        break;
    case SDRPB_CMD_SET_PPM:
        set_ppm(b, (int32_t)value);
        break;
    default:
        log_msg("unknown command %u", cmd);
        break;
    }
}

/* ----------------------------------------------------------------- service */

static pid_t spawn_service(const char *loader, const char *lib_dir,
                           const char *service_path, const char *shm_dir) {
    pid_t pid = fork();
    if (pid != 0) {
        return pid;
    }
    prctl(PR_SET_PDEATHSIG, SIGTERM);
    if (getppid() == 1) {
        _exit(1);
    }
    signal(SIGPIPE, SIG_IGN);
    setenv("SDRPLAY_SHM_DIR", shm_dir, 1);
    char fd_text[16];
    snprintf(fd_text, sizeof(fd_text), "%d", USB_FD);
    setenv("TERMUX_USB_FD", fd_text, 1);
    char *argv[] = {
        (char *)loader,
        (char *)"--library-path",
        (char *)lib_dir,
        (char *)service_path,
        NULL,
    };
    execv(loader, argv);
    log_msg("execv(%s) failed: %s", loader, strerror(errno));
    _exit(127);
}

static void stop_service(void) {
    if (g_service_pid <= 0) {
        return;
    }
    pid_t pid = g_service_pid;
    g_service_pid = -1;
    kill(pid, SIGTERM);
    for (int i = 0; i < 40; i++) {
        int status = 0;
        pid_t r = waitpid(pid, &status, WNOHANG);
        if (r != 0) {
            return;
        }
        struct timespec ts = {0, 25000000L};
        nanosleep(&ts, NULL);
    }
    kill(pid, SIGKILL);
    waitpid(pid, NULL, 0);
}

/* ------------------------------------------------------------------ socket */

static int send_all(int fd, const uint8_t *buf, size_t len, int timeout_ms) {
    while (len > 0) {
        ssize_t n = send(fd, buf, len, MSG_NOSIGNAL);
        if (n > 0) {
            buf += n;
            len -= (size_t)n;
            continue;
        }
        if (n < 0 && errno == EINTR) {
            continue;
        }
        if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
            struct pollfd p;
            p.fd = fd;
            p.events = POLLOUT;
            p.revents = 0;
            int pr = poll(&p, 1, timeout_ms);
            if (pr <= 0) {
                return -1;
            }
            continue;
        }
        return -1;
    }
    return 0;
}

static int send_hello(int fd, const Bridge *b) {
    uint8_t hello[SDRPB_HELLO_SIZE];
    memset(hello, 0, sizeof(hello));
    memcpy(hello, "SDRPB1\0\0", 8);
    put_u32(hello + 8, SDRPB_PROTOCOL_VERSION);
    put_u32(hello + 12, b->rate);
    put_u32(hello + 16, (uint32_t)b->selected.hwVer);
    put_u32(hello + 20, (uint32_t)b->selected.tuner);
    put_u32(hello + 24, (uint32_t)b->selected.rspDuoMode);
    memcpy(hello + 28, b->selected.SerNo, SDRPLAY_MAX_SER_NO_LEN);
    return send_all(fd, hello, sizeof(hello), 2000);
}

static int make_listen_socket(uint16_t port) {
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) return -1;
    int one = 1;
    setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_port = htons(port);
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (bind(fd, (struct sockaddr *)&addr, sizeof(addr)) != 0) {
        close(fd);
        return -1;
    }
    if (listen(fd, 2) != 0) {
        close(fd);
        return -1;
    }
    return fd;
}

static void serve_forever(int listen_fd) {
    Bridge *b = &g_bridge;
    int client_fd = -1;
    uint8_t cmd_buf[64];
    size_t cmd_len = 0;

    while (!g_stop && !b->device_lost) {
        if (client_fd < 0) {
            struct pollfd p;
            p.fd = listen_fd;
            p.events = POLLIN;
            p.revents = 0;
            int pr = poll(&p, 1, 20);
            if (pr <= 0 || !(p.revents & POLLIN)) {
                continue;
            }
            /* Bionic uses accept4(); glibc's accept() calls the blocked accept
             * syscall (202) and Android app seccomp kills the process. */
            int c = accept4(listen_fd, NULL, NULL, SOCK_NONBLOCK);
            if (c < 0) {
                continue;
            }
            pthread_mutex_lock(&b->q_mu);
            queue_clear_locked(b, 1);
            pthread_mutex_unlock(&b->q_mu);
            if (send_hello(c, b) != 0) {
                close(c);
                continue;
            }
            client_fd = c;
            cmd_len = 0;
            continue;
        }

        int gone = 0;
        struct pollfd p;
        p.fd = client_fd;
        p.events = POLLIN;
        p.revents = 0;
        int pr = poll(&p, 1, 2);
        if (pr > 0 && (p.revents & (POLLIN | POLLHUP | POLLERR))) {
            while (cmd_len < sizeof(cmd_buf)) {
                ssize_t n = recv(client_fd, cmd_buf + cmd_len, sizeof(cmd_buf) - cmd_len, 0);
                if (n > 0) {
                    cmd_len += (size_t)n;
                    continue;
                }
                if (n == 0) {
                    gone = 1;
                    break;
                }
                if (errno == EINTR) {
                    continue;
                }
                if (errno == EAGAIN || errno == EWOULDBLOCK) {
                    break;
                }
                gone = 1;
                break;
            }
            size_t off = 0;
            while (cmd_len - off >= SDRPB_CMD_SIZE) {
                uint32_t cmd = get_u32(cmd_buf + off);
                uint32_t value = get_u32(cmd_buf + off + 4);
                off += SDRPB_CMD_SIZE;
                handle_command(b, cmd, value);
            }
            if (off > 0) {
                memmove(cmd_buf, cmd_buf + off, cmd_len - off);
                cmd_len -= off;
            }
            if (cmd_len == sizeof(cmd_buf)) {
                cmd_len = 0;
            }
        }
        if (gone) {
            close(client_fd);
            client_fd = -1;
            continue;
        }

        for (;;) {
            Frame *f = queue_pop(b);
            if (!f) break;
            uint8_t header[SDRPB_FRAME_HEADER_SIZE];
            memcpy(header, SDRPB_FRAME_MAGIC, 4);
            put_u32(header + 4, f->count);
            put_u32(header + 8, f->flags);
            put_u32(header + 12, f->seq);
            int ok = send_all(client_fd, header, sizeof(header), 1500) == 0 &&
                     send_all(client_fd, f->data, f->bytes, 1500) == 0;
            free(f->data);
            free(f);
            if (!ok) {
                close(client_fd);
                client_fd = -1;
                log_msg("client send failed; dropping connection");
                break;
            }
        }
    }

    if (client_fd >= 0) {
        close(client_fd);
    }
}

/* -------------------------------------------------------------------- main */

static int open_and_start(Bridge *b, const char *shm_dir) {
    (void)shm_dir;
    sdrplay_api_ErrT e = sdrplay_api_Fail;
    for (int i = 0; i < 80 && !g_stop; i++) {
        e = sdrplay_api_Open();
        if (e == sdrplay_api_Success) {
            break;
        }
        if (i % 10 == 0) {
            log_msg("Open attempt %d: %d (%s)", i + 1, (int)e, sdrplay_api_GetErrorString(e));
        }
        usleep(100000);
    }
    if (e != sdrplay_api_Success) {
        log_msg("sdrplay_api_Open failed: %d (%s)", (int)e, sdrplay_api_GetErrorString(e));
        return -1;
    }
    b->api_opened = 1;

    float ver = 0.0f;
    e = sdrplay_api_ApiVersion(&ver);
    log_msg("SDRplay API version %.2f (ApiVersion rc=%d)", (double)ver, (int)e);

    int found = 0;
    sdrplay_api_DeviceT chosen;
    memset(&chosen, 0, sizeof(chosen));
    unsigned int last_count = 0;
    int last_code = 0;
    for (int i = 0; i < 50 && !g_stop; i++) {
        e = sdrplay_api_LockDeviceApi();
        if (e != sdrplay_api_Success) {
            last_code = (int)e;
            usleep(100000);
            continue;
        }
        sdrplay_api_DeviceT devices[SDRPLAY_MAX_DEVICES];
        memset(devices, 0, sizeof(devices));
        unsigned int count = 0;
        e = sdrplay_api_GetDevices(devices, &count, SDRPLAY_MAX_DEVICES);
        last_code = (int)e;
        last_count = count;
        if (e == sdrplay_api_Success && count > 0) {
            for (unsigned int d = 0; d < count && d < SDRPLAY_MAX_DEVICES; d++) {
                if (!devices[d].valid) continue;
                chosen = devices[d];
                if (chosen.rspDuoMode && (chosen.rspDuoMode & 1)) {
                    chosen.rspDuoMode = sdrplay_api_RspDuoMode_Single_Tuner;
                }
                e = sdrplay_api_SelectDevice(&chosen);
                if (e == sdrplay_api_Success) {
                    found = 1;
                } else {
                    log_msg("SelectDevice failed: %d (%s)", (int)e,
                            sdrplay_api_GetErrorString(e));
                }
                break;
            }
        }
        sdrplay_api_UnlockDeviceApi();
        if (found) break;
        usleep(100000);
    }
    if (!found) {
        log_msg("no SDRplay RSP found (GetDevices rc=%d count=%u)", last_code, last_count);
        return -2;
    }
    b->selected = chosen;
    b->handle = chosen.dev;
    b->device_selected = 1;
    if (!b->handle) {
        log_msg("SelectDevice returned no handle");
        return -3;
    }
    char serial[SDRPLAY_MAX_SER_NO_LEN + 1];
    memcpy(serial, chosen.SerNo, SDRPLAY_MAX_SER_NO_LEN);
    serial[SDRPLAY_MAX_SER_NO_LEN] = '\0';
    log_msg("selected SDRplay RSP serial=%s hwVer=%u tuner=%d", serial,
            (unsigned)chosen.hwVer, (int)chosen.tuner);

    e = sdrplay_api_GetDeviceParams(b->handle, &b->params);
    if (e != sdrplay_api_Success || !b->params || !b->params->devParams ||
        !b->params->rxChannelA) {
        log_msg("GetDeviceParams failed: %d (%s)", (int)e, sdrplay_api_GetErrorString(e));
        return -4;
    }
    sdrplay_api_DevParamsT *dp = b->params->devParams;
    sdrplay_api_RxChannelParamsT *rx = b->params->rxChannelA;
    b->rate = 2400000u;
    b->manual_gain = 0;
    b->gain_db = 0.0;
    dp->fsFreq.fsHz = (double)b->rate;
    dp->ppm = 0.0;
    b->selected.rspDuoSampleFreq = (double)b->rate;
    rx->tunerParams.bwType = sdrplay_api_BW_5_000;
    rx->tunerParams.ifType = sdrplay_api_IF_Zero;
    rx->tunerParams.loMode = sdrplay_api_LO_Auto;
    rx->tunerParams.rfFreq.rfHz = 100000000.0;
    fill_gain_fields(b);

    sdrplay_api_CallbackFnsT fns;
    memset(&fns, 0, sizeof(fns));
    fns.StreamACbFn = on_stream;
    fns.StreamBCbFn = on_stream_b;
    fns.EventCbFn = on_event;
    e = sdrplay_api_Init(b->handle, &fns, b);
    if (e != sdrplay_api_Success) {
        log_msg("sdrplay_api_Init failed: %d (%s)", (int)e, sdrplay_api_GetErrorString(e));
        return -5;
    }
    b->initialised = 1;
    log_msg("stream initialised at %u S/s", b->rate);
    return 0;
}

static void cleanup(Bridge *b) {
    b->device_lost = 1; /* stop enqueueing from callbacks */
    if (b->initialised && b->handle) {
        sdrplay_api_ErrT e = sdrplay_api_Uninit(b->handle);
        if (e != sdrplay_api_Success) {
            log_msg("Uninit: %d (%s)", (int)e, sdrplay_api_GetErrorString(e));
        }
        b->initialised = 0;
    }
    if (b->device_selected) {
        sdrplay_api_ErrT e = sdrplay_api_ReleaseDevice(&b->selected);
        if (e != sdrplay_api_Success) {
            log_msg("ReleaseDevice: %d (%s)", (int)e, sdrplay_api_GetErrorString(e));
        }
        b->device_selected = 0;
    }
    if (b->api_opened) {
        sdrplay_api_Close();
        b->api_opened = 0;
    }
    b->handle = NULL;
    stop_service();
    pthread_mutex_lock(&b->q_mu);
    queue_clear_locked(b, 0);
    pthread_mutex_unlock(&b->q_mu);
}

int main(int argc, char **argv) {
    if (argc < 7) {
        fprintf(stderr, "usage: %s <port> <shm_dir> <loader> <lib_dir> <service> <log_path>\n",
                argv[0]);
        return 2;
    }
    const char *port_text = argv[1];
    const char *shm_dir = argv[2];
    const char *loader = argv[3];
    const char *lib_dir = argv[4];
    const char *service_path = argv[5];
    (void)argv[6];

    setvbuf(stderr, NULL, _IOLBF, 0);
    signal(SIGPIPE, SIG_IGN);
    struct sigaction sa;
    memset(&sa, 0, sizeof(sa));
    sa.sa_handler = on_signal;
    sigemptyset(&sa.sa_mask);
    sigaction(SIGTERM, &sa, NULL);
    sigaction(SIGINT, &sa, NULL);
    sigaction(SIGHUP, &sa, NULL);
    struct sigaction ssa;
    memset(&ssa, 0, sizeof(ssa));
    ssa.sa_sigaction = on_sigsys;
    ssa.sa_flags = SA_SIGINFO;
    sigemptyset(&ssa.sa_mask);
    sigaction(SIGSYS, &ssa, NULL);

    prctl(PR_SET_PDEATHSIG, SIGTERM);

    int port = atoi(port_text);
    if (port < 1024 || port > 65535) {
        log_msg("invalid port %s", port_text);
        return 2;
    }
    if (fcntl(USB_FD, F_GETFD) < 0) {
        log_msg("warning: USB fd %d is not inherited (%s)", USB_FD, strerror(errno));
    } else {
        char usb_link[256];
        ssize_t n = readlink("/proc/self/fd/198", usb_link, sizeof(usb_link) - 1);
        if (n > 0) {
            usb_link[n] = '\0';
            log_msg("USB fd %d -> %s", USB_FD, usb_link);
        } else {
            log_msg("USB fd %d inherited but readlink failed (%s)", USB_FD, strerror(errno));
        }
    }
    signal(SIGCHLD, SIG_DFL);

    if (mkdir(shm_dir, 0700) != 0 && errno != EEXIST) {
        log_msg("cannot create shm dir %s: %s", shm_dir, strerror(errno));
        return 3;
    }

    log_msg("starting service (shm=%s, lib=%s)", shm_dir, lib_dir);
    g_service_pid = spawn_service(loader, lib_dir, service_path, shm_dir);
    if (g_service_pid < 0) {
        log_msg("fork service failed: %s", strerror(errno));
        return 3;
    }
    /* Give sdrplay_apiService a moment to create its shared-memory blocks so
     * the first sdrplay_api_Open() succeeds without a noisy retry. */
    usleep(150000);

    memset(&g_bridge, 0, sizeof(g_bridge));
    pthread_mutex_init(&g_bridge.q_mu, NULL);
    g_bridge.q_next_reset = 1;
    g_bridge.q_seq = 1;
    g_bridge.rate = 2400000u;

    int rc = open_and_start(&g_bridge, shm_dir);
    if (rc != 0) {
        cleanup(&g_bridge);
        return 10 - rc;
    }

    int listen_fd = make_listen_socket((uint16_t)port);
    if (listen_fd < 0) {
        log_msg("cannot listen on 127.0.0.1:%d: %s", port, strerror(errno));
        cleanup(&g_bridge);
        return 4;
    }
    log_msg("listening on 127.0.0.1:%d", port);
    serve_forever(listen_fd);
    close(listen_fd);
    if (g_bridge.device_lost) {
        log_msg("device lost; shutting down");
    }
    cleanup(&g_bridge);
    log_msg("exit");
    return 0;
}
