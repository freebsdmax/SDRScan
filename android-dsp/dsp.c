// SPDX-License-Identifier: GPL-3.0-or-later
// Fast DSP kernels for the Android server Python core.
// Loaded with ctypes from app/tuners/rtltcp.py; the pure-NumPy path remains
// the fallback for desktop builds and tests.

#include <stddef.h>

void sdr_cu8_to_cf32(const unsigned char *raw, int n_samples, float *out) {
    const float scale = 1.0f / 127.5f;
    const int n = n_samples * 2;
    for (int i = 0; i < n; ++i) {
        out[i] = ((float) raw[i] - 127.5f) * scale;
    }
}

// Complex FIR with real taps.  taps_rev is the reversed tap table so both
// buffers can be read forward (the loop auto-vectorizes on NEON ABIs).
void sdr_fir_cf32(
    const float *buf,
    int n_buf,
    const float *taps_rev,
    int h_len,
    float *out,
    int out_len
) {
    (void) n_buf;
    for (int n = 0; n < out_len; ++n) {
        const float *x = buf + (size_t) n * 2;
        float sr = 0.0f;
        float si = 0.0f;
        for (int k = 0; k < h_len; ++k) {
            const float c = taps_rev[k];
            sr += x[2 * k] * c;
            si += x[2 * k + 1] * c;
        }
        out[2 * n] = sr;
        out[2 * n + 1] = si;
    }
}

// Complex FIR + integer decimation (polyphase equivalent): one output every
// `decim` complex samples, using the combined prototype filter.
void sdr_fir_decimate_cf32(
    const float *buf,
    int n_buf,
    const float *taps_rev,
    int h_len,
    int decim,
    float *out,
    int out_len
) {
    (void) n_buf;
    for (int n = 0; n < out_len; ++n) {
        const float *x = buf + (size_t) n * decim * 2;
        float sr = 0.0f;
        float si = 0.0f;
        for (int k = 0; k < h_len; ++k) {
            const float c = taps_rev[k];
            sr += x[2 * k] * c;
            si += x[2 * k + 1] * c;
        }
        out[2 * n] = sr;
        out[2 * n + 1] = si;
    }
}

// Real FIR, valid mode.
void sdr_fir_f32(
    const float *buf,
    int n_buf,
    const float *taps_rev,
    int h_len,
    float *out,
    int out_len
) {
    (void) n_buf;
    for (int n = 0; n < out_len; ++n) {
        const float *x = buf + n;
        float s = 0.0f;
        for (int k = 0; k < h_len; ++k) {
            s += x[k] * taps_rev[k];
        }
        out[n] = s;
    }
}

// Real FIR evaluated only at selected output indices:
// out[q] = dot(buf[start + q*step .. +h_len], taps_rev).  Used to fuse the
// audio low-pass with decimation (compute only the kept 16 kHz samples).
void sdr_fir_f32_strided(
    const float *buf,
    int n_buf,
    const float *taps_rev,
    int h_len,
    int start,
    int step,
    int count,
    float *out
) {
    (void) n_buf;
    for (int q = 0; q < count; ++q) {
        const float *x = buf + start + q * step;
        float s = 0.0f;
        for (int k = 0; k < h_len; ++k) {
            s += x[k] * taps_rev[k];
        }
        out[q] = s;
    }
}

// Rolling morphological opening (min then max, edge-clamped) used to flatten
// the panorama baseline.  n <= 4096 and window odd.
void sdr_morph_open_f32(const float *in, int n, int window, float *out) {
    if (n <= 0 || n > 4096) return;
    int pad = window / 2;
    float low[4096];
    for (int i = 0; i < n; ++i) {
        int lo = i - pad;
        int hi = i + pad;
        if (lo < 0) lo = 0;
        if (hi >= n) hi = n - 1;
        float m = in[lo];
        for (int j = lo + 1; j <= hi; ++j) {
            const float v = in[j];
            if (v < m) m = v;
        }
        low[i] = m;
    }
    for (int i = 0; i < n; ++i) {
        int lo = i - pad;
        int hi = i + pad;
        if (lo < 0) lo = 0;
        if (hi >= n) hi = n - 1;
        float m = low[lo];
        for (int j = lo + 1; j <= hi; ++j) {
            const float v = low[j];
            if (v > m) m = v;
        }
        out[i] = m;
    }
}

// Broadcast FM one-pole de-emphasis with 0.9 gain and +-1 clip, in place.
void sdr_deemph_f32(float *buf, int n, float alpha, float *state) {
    float s = *state;
    for (int i = 0; i < n; ++i) {
        s += alpha * (buf[i] - s);
        float y = s * 0.9f;
        if (y > 1.0f) y = 1.0f;
        if (y < -1.0f) y = -1.0f;
        buf[i] = y;
    }
    *state = s;
}
