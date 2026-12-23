/* SPDX-License-Identifier: GPL-3.0-or-later */
#include <pulse/pulseaudio.h>
#include <stdlib.h>

struct pa_simple {
    int unused;
};

pa_simple *pa_simple_new(const char *server, const char *name,
                         pa_stream_direction_t dir, const char *dev,
                         const char *stream_name, const pa_sample_spec *ss,
                         const pa_channel_map *map, const pa_buffer_attr *attr,
                         int *error)
{
    (void)server;
    (void)name;
    (void)dir;
    (void)dev;
    (void)stream_name;
    (void)ss;
    (void)map;
    (void)attr;
    if (error) {
        *error = 1;
    }
    return NULL;
}

void pa_simple_free(pa_simple *s)
{
    free(s);
}

int pa_simple_write(pa_simple *s, const void *data, size_t bytes, int *error)
{
    (void)s;
    (void)data;
    (void)bytes;
    if (error) {
        *error = 1;
    }
    return -1;
}

int pa_simple_read(pa_simple *s, void *data, size_t bytes, int *error)
{
    (void)s;
    (void)data;
    (void)bytes;
    if (error) {
        *error = 1;
    }
    return -1;
}

pa_usec_t pa_simple_get_latency(pa_simple *s, int *error)
{
    (void)s;
    if (error) {
        *error = 1;
    }
    return 0;
}

const char *pa_strerror(int error)
{
    (void)error;
    return "PulseAudio is not available on Android (stdin/stdout mode only)";
}

int pulse_list(void)
{
    return 1;
}
