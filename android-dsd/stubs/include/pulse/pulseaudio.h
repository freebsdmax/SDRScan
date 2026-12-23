/* SPDX-License-Identifier: GPL-3.0-or-later */
/*
 * Minimal PulseAudio header for the SDR Scan Android DSD-FME build.
 *
 * SDR Scan always runs DSD-FME in stdin/stdout mode (-i - -o -), so PulseAudio
 * is never opened.  These declarations only let the unmodified DSD-FME source
 * compile and link; pulse_stubs.c returns errors for every call.
 */
#ifndef SDRSCAN_PULSE_STUB_H
#define SDRSCAN_PULSE_STUB_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct pa_simple pa_simple;
typedef struct pa_context pa_context;
typedef struct pa_mainloop pa_mainloop;
typedef struct pa_mainloop_api pa_mainloop_api;
typedef struct pa_operation pa_operation;
typedef struct pa_channel_map pa_channel_map;
typedef struct pa_sink_info pa_sink_info;
typedef struct pa_source_info pa_source_info;
typedef uint64_t pa_usec_t;

typedef enum {
    PA_SAMPLE_S16NE = 3,
    PA_SAMPLE_FLOAT32NE = 5
} pa_sample_format_t;

typedef struct pa_sample_spec {
    pa_sample_format_t format;
    uint32_t rate;
    uint8_t channels;
} pa_sample_spec;

typedef struct pa_buffer_attr {
    uint32_t maxlength;
    uint32_t tlength;
    uint32_t prebuf;
    uint32_t minreq;
    uint32_t fragsize;
} pa_buffer_attr;

typedef enum {
    PA_STREAM_PLAYBACK = 1,
    PA_STREAM_RECORD = 2
} pa_stream_direction_t;

typedef enum {
    PA_CONTEXT_UNCONNECTED = 0,
    PA_CONTEXT_CONNECTING,
    PA_CONTEXT_AUTHORIZING,
    PA_CONTEXT_SETTING_NAME,
    PA_CONTEXT_READY,
    PA_CONTEXT_FAILED,
    PA_CONTEXT_TERMINATED
} pa_context_state_t;

pa_simple *pa_simple_new(const char *server, const char *name,
                         pa_stream_direction_t dir, const char *dev,
                         const char *stream_name, const pa_sample_spec *ss,
                         const pa_channel_map *map, const pa_buffer_attr *attr,
                         int *error);
void pa_simple_free(pa_simple *s);
int pa_simple_write(pa_simple *s, const void *data, size_t bytes, int *error);
int pa_simple_read(pa_simple *s, void *data, size_t bytes, int *error);
pa_usec_t pa_simple_get_latency(pa_simple *s, int *error);
const char *pa_strerror(int error);

#ifdef __cplusplus
}
#endif

#endif
