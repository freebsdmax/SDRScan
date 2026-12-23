/* SPDX-License-Identifier: GPL-3.0-or-later */
/* rtl_tcp-compatible IQ streamer on top of librtlsdr (Android variant B).
 *
 * The Android app hands us the file descriptor of an opened USB device.  The
 * Termux-patched libusb picks it up from TERMUX_USB_FD, so librtlsdr works
 * without /dev/bus/usb permissions.  We then expose the very same wire
 * protocol as rtl_tcp on 127.0.0.1, which means the Python server does not
 * need to know whether variant A (external rtl_tcp) or B (this file) is used.
 */
#include "native_stream.h"

#include <arpa/inet.h>
#include <errno.h>
#include <math.h>
#include <netinet/in.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

#include "rtl-sdr.h"

#define IQ_BLOCK 16384

static rtlsdr_dev_t *g_dev;
static pthread_t g_worker;
static pthread_t g_reader;
static int g_listen = -1;
static int g_client = -1;
static volatile int g_running;
static volatile int g_session_alive;
static volatile int g_fake;
static int g_fake_rate = 240000;
static pthread_mutex_t g_state_lock = PTHREAD_MUTEX_INITIALIZER;
static char g_error[256];

static void set_error(const char *text) {
    pthread_mutex_lock(&g_state_lock);
    snprintf(g_error, sizeof(g_error), "%s", text ? text : "");
    pthread_mutex_unlock(&g_state_lock);
}

void native_stream_error(char *out, size_t out_len) {
    pthread_mutex_lock(&g_state_lock);
    snprintf(out, out_len, "%s", g_error);
    pthread_mutex_unlock(&g_state_lock);
}

static void record_error(const char *what, int rc) {
    char buf[192];
    snprintf(buf, sizeof(buf), "%s failed (%d)", what, rc);
    set_error(buf);
}

static void stream_cb(unsigned char *buf, uint32_t len, void *ctx) {
    (void)ctx;
    if (!g_session_alive || g_client < 0) {
        if (g_dev)
            rtlsdr_cancel_async(g_dev);
        return;
    }

    uint32_t sent = 0;
    while (sent < len && g_session_alive) {
        ssize_t n = send(g_client, buf + sent, len - sent, MSG_NOSIGNAL);
        if (n <= 0) {
            g_session_alive = 0;
            if (g_dev)
                rtlsdr_cancel_async(g_dev);
            return;
        }
        sent += (uint32_t)n;
    }
}

static void apply_command(unsigned char *cmd) {
    uint32_t param;
    memcpy(&param, cmd + 1, 4);
    param = ntohl(param);

    if (!g_dev)
        return;

    switch (cmd[0]) {
    case 0x01: /* center frequency */
        if (rtlsdr_set_center_freq(g_dev, param) < 0)
            set_error("set_center_freq failed");
        break;
    case 0x02: /* sample rate */
        if (rtlsdr_set_sample_rate(g_dev, param) < 0)
            set_error("set_sample_rate failed");
        break;
    case 0x03: /* gain mode: 0 = auto, 1 = manual */
        rtlsdr_set_tuner_gain_mode(g_dev, (int)param);
        break;
    case 0x04: /* manual gain in tenths of dB */
        rtlsdr_set_tuner_gain(g_dev, (int)param);
        break;
    case 0x05: /* frequency correction ppm */
        rtlsdr_set_freq_correction(g_dev, (int)param);
        break;
    case 0x08: /* AGC */
        rtlsdr_set_agc_mode(g_dev, (int)param);
        break;
    case 0x09: /* direct sampling */
        rtlsdr_set_direct_sampling(g_dev, (int)param);
        break;
    case 0x0a: /* offset tuning */
        rtlsdr_set_offset_tuning(g_dev, (int)param);
        break;
    case 0x0e: /* bias tee */
        rtlsdr_set_bias_tee(g_dev, (int)param);
        break;
    default:
        break;
    }
}

static void *command_reader(void *arg) {
    (void)arg;
    unsigned char cmd[5];

    while (g_running && g_session_alive) {
        ssize_t got = 0;
        while (got < 5) {
            ssize_t n = recv(g_client, cmd + got, (size_t)(5 - got), 0);
            if (n <= 0) {
                g_session_alive = 0;
                break;
            }
            got += n;
        }
        if (!g_session_alive)
            break;
        apply_command(cmd);
    }

    /* Stop the async reader; it would otherwise block forever on a dead
     * socket. */
    if (g_dev)
        rtlsdr_cancel_async(g_dev);
    return NULL;
}

static int write_all(int fd, const void *data, size_t len) {
    const unsigned char *p = data;
    while (len) {
        ssize_t n = send(fd, p, len, MSG_NOSIGNAL);
        if (n <= 0)
            return -1;
        p += n;
        len -= (size_t)n;
    }
    return 0;
}

/* Synthetic IQ source used by the on-device self-test.  It emits a 1 kHz FM
 * tone so the whole pipeline (rtl_tcp protocol → numpy demod → recorder) can be
 * exercised without an RTL-SDR dongle. */
static void fake_stream(int fd) {
    const double audio_hz = 1000.0;
    const double deviation_hz = 2500.0;
    const double rate = (double)(g_fake_rate > 0 ? g_fake_rate : 240000);
    unsigned char buf[IQ_BLOCK];
    double phase = 0.0;
    double t = 0.0;
    unsigned int seed = 12345;

    while (g_running && g_session_alive) {
        for (int i = 0; i < IQ_BLOCK; i += 2) {
            double mod = sin(2.0 * M_PI * audio_hz * t);
            phase += 2.0 * M_PI * deviation_hz * mod / rate;
            if (phase > 2.0 * M_PI)
                phase -= 2.0 * M_PI;
            if (phase < -2.0 * M_PI)
                phase += 2.0 * M_PI;
            t += 1.0 / rate;
            if (t > 1.0)
                t -= 1.0;

            seed = seed * 1103515245u + 12345u;
            int noise_i = (int)((seed >> 16) & 0x1f) - 16;
            seed = seed * 1103515245u + 12345u;
            int noise_q = (int)((seed >> 16) & 0x1f) - 16;

            int re = 127 + (int)(80.0 * cos(phase)) + noise_i;
            int im = 127 + (int)(80.0 * sin(phase)) + noise_q;
            buf[i] = (unsigned char)(re < 0 ? 0 : (re > 255 ? 255 : re));
            buf[i + 1] = (unsigned char)(im < 0 ? 0 : (im > 255 ? 255 : im));
        }

        if (write_all(fd, buf, sizeof(buf)) < 0) {
            g_session_alive = 0;
            break;
        }
        usleep((useconds_t)(1000000.0 * IQ_BLOCK / (rate * 2.0)));
    }
}

static void serve_client(int fd) {
    g_client = fd;
    g_session_alive = 1;

    unsigned char header[12];
    memcpy(header, "RTL0", 4);
    uint32_t tuner = htonl(g_fake ? 5u : (uint32_t)rtlsdr_get_tuner_type(g_dev));
    memcpy(header + 4, &tuner, 4);
    uint32_t gains = htonl(g_fake ? 29u : (uint32_t)rtlsdr_get_tuner_gains(g_dev, NULL));
    memcpy(header + 8, &gains, 4);

    if (write_all(fd, header, sizeof(header)) < 0) {
        close(fd);
        g_client = -1;
        return;
    }

    if (pthread_create(&g_reader, NULL, command_reader, NULL) != 0) {
        set_error("cannot start command thread");
        close(fd);
        g_client = -1;
        return;
    }

    if (g_fake) {
        fake_stream(fd);
    } else {
        rtlsdr_reset_buffer(g_dev);
        rtlsdr_read_async(g_dev, stream_cb, NULL, 4, IQ_BLOCK);
    }

    g_session_alive = 0;
    shutdown(fd, SHUT_RDWR);
    pthread_join(g_reader, NULL);
    close(fd);
    g_client = -1;
    if (g_dev)
        rtlsdr_reset_buffer(g_dev);
}

static void *listener_worker(void *arg) {
    (void)arg;
    while (g_running) {
        struct pollfd pfd = {.fd = g_listen, .events = POLLIN, .revents = 0};
        int rc = poll(&pfd, 1, 250);
        if (rc <= 0)
            continue;

        int fd = accept(g_listen, NULL, NULL);
        if (fd < 0)
            continue;
        serve_client(fd);
    }
    return NULL;
}

static int open_socket(int port) {
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0)
        return -1;

    int one = 1;
    setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));

    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_port = htons((uint16_t)port);
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);

    if (bind(fd, (struct sockaddr *)&addr, sizeof(addr)) < 0) {
        close(fd);
        return -1;
    }
    if (listen(fd, 1) < 0) {
        close(fd);
        return -1;
    }
    return fd;
}

static int start_listener(int port) {
    g_listen = open_socket(port);
    if (g_listen < 0) {
        record_error("listen", errno);
        g_running = 0;
        return -3;
    }

    if (pthread_create(&g_worker, NULL, listener_worker, NULL) != 0) {
        set_error("cannot start listener thread");
        g_running = 0;
        close(g_listen);
        g_listen = -1;
        return -4;
    }
    return 0;
}

int native_stream_start(int usb_fd, int port, int sample_rate, int frequency,
                        int gain, int ppm) {
    if (g_running)
        return -2;

    signal(SIGPIPE, SIG_IGN);
    set_error("");
    g_fake = 0;
    g_running = 1;

    char fd_text[16];
    snprintf(fd_text, sizeof(fd_text), "%d", usb_fd);
    setenv("TERMUX_USB_FD", fd_text, 1);

    int rc = rtlsdr_open(&g_dev, 0);
    if (rc < 0) {
        g_running = 0;
        record_error("rtlsdr_open", rc);
        return rc;
    }

    rtlsdr_set_center_freq(g_dev, (uint32_t)frequency);
    rtlsdr_set_sample_rate(g_dev, (uint32_t)sample_rate);
    if (gain >= 0) {
        rtlsdr_set_tuner_gain_mode(g_dev, 1);
        rtlsdr_set_tuner_gain(g_dev, gain);
    } else {
        rtlsdr_set_tuner_gain_mode(g_dev, 0);
    }
    if (ppm)
        rtlsdr_set_freq_correction(g_dev, ppm);

    rc = start_listener(port);
    if (rc != 0) {
        rtlsdr_close(g_dev);
        g_dev = NULL;
        return rc;
    }
    return 0;
}

int native_stream_start_fake(int port, int sample_rate) {
    if (g_running)
        return -2;

    signal(SIGPIPE, SIG_IGN);
    set_error("");
    g_fake = 1;
    g_fake_rate = sample_rate > 0 ? sample_rate : 240000;
    g_running = 1;

    int rc = start_listener(port);
    if (rc != 0)
        return rc;
    return 0;
}

void native_stream_stop(void) {
    if (!g_running)
        return;

    g_running = 0;

    if (g_dev)
        rtlsdr_cancel_async(g_dev);

    if (g_session_alive && g_client >= 0)
        shutdown(g_client, SHUT_RDWR);

    if (g_listen >= 0)
        shutdown(g_listen, SHUT_RDWR);

    pthread_join(g_worker, NULL);

    if (g_listen >= 0) {
        close(g_listen);
        g_listen = -1;
    }

    if (g_dev) {
        rtlsdr_close(g_dev);
        g_dev = NULL;
    }

    g_client = -1;
    g_session_alive = 0;
    g_fake = 0;
}

int native_stream_running(void) { return g_running ? 1 : 0; }
