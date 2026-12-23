/* SPDX-License-Identifier: GPL-3.0-or-later */
#ifndef SDRSCAN_NATIVE_STREAM_H
#define SDRSCAN_NATIVE_STREAM_H

#include <stddef.h>

#ifdef __cplusplus
extern "C" {
#endif

int native_stream_start(int usb_fd, int port, int sample_rate, int frequency,
                        int gain, int ppm);
int native_stream_start_fake(int port, int sample_rate);
void native_stream_stop(void);
int native_stream_running(void);
void native_stream_error(char *out, size_t out_len);

#ifdef __cplusplus
}
#endif

#endif
