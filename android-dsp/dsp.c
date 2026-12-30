// SPDX-License-Identifier: GPL-3.0-or-later
// Fast DSP kernels for the Android server Python core.
// Loaded with ctypes from app/tuners/rtltcp.py; the pure-NumPy path remains
// the fallback for desktop builds and tests.

#include <math.h>
#include <stddef.h>
#include <string.h>

#if defined(__AVX2__) || defined(_M_AVX2)
#include <immintrin.h>
#define SDR_HAVE_AVX2 1
#endif

#if defined(_WIN32)
#define SDR_API __declspec(dllexport)
#else
#define SDR_API
#endif

SDR_API void sdr_cu8_to_cf32(const unsigned char *raw, int n_samples, float *out) {
    const float scale = 1.0f / 127.5f;
    const int n = n_samples * 2;
    for (int i = 0; i < n; ++i) {
        out[i] = ((float) raw[i] - 127.5f) * scale;
    }
}

// Interleaved int16 IQ -> interleaved float32 IQ (complex64 layout).
SDR_API void sdr_i16_to_cf32(
    const short *raw, int n_words, float scale, float *out
) {
    for (int i = 0; i < n_words; ++i) {
        out[i] = (float) raw[i] * scale;
    }
}

// In-place removal of the complex mean (zero-IF LO leakage) from IQ.
SDR_API void sdr_dc_block_cf32(float *buf, int n_samples) {
    if (n_samples <= 0) return;
    double sum_i = 0.0, sum_q = 0.0;
    for (int i = 0; i < n_samples; ++i) {
        sum_i += buf[2 * i];
        sum_q += buf[2 * i + 1];
    }
    const float mean_i = (float) (sum_i / (double) n_samples);
    const float mean_q = (float) (sum_q / (double) n_samples);
    for (int i = 0; i < n_samples; ++i) {
        buf[2 * i] -= mean_i;
        buf[2 * i + 1] -= mean_q;
    }
}

// Fused B200 int16 IQ -> float32 IQ with DC removal (one native call).
SDR_API void sdr_i16_to_cf32_dc(
    const short *raw, int n_words, float scale, float *out
) {
    const int n_samples = n_words / 2;
    if (n_samples <= 0) return;
    double sum_i = 0.0, sum_q = 0.0;
    for (int i = 0; i < n_samples; ++i) {
        const float re = (float) raw[2 * i] * scale;
        const float im = (float) raw[2 * i + 1] * scale;
        out[2 * i] = re;
        out[2 * i + 1] = im;
        sum_i += re;
        sum_q += im;
    }
    const float mean_i = (float) (sum_i / (double) n_samples);
    const float mean_q = (float) (sum_q / (double) n_samples);
    for (int i = 0; i < n_samples; ++i) {
        out[2 * i] -= mean_i;
        out[2 * i + 1] -= mean_q;
    }
}

// Complex FIR with real taps.  taps_rev is the reversed tap table so both
// buffers can be read forward (the loop auto-vectorizes on NEON ABIs).
#ifdef SDR_HAVE_AVX2
static inline void sdr_store_re_im(__m256 acc, float *re, float *im) {
    /* acc lanes: [r0, i0, r1, i1, r2, i2, r3, i3] */
    __m128 s = _mm_add_ps(_mm256_castps256_ps128(acc), _mm256_extractf128_ps(acc, 1));
    float lanes[4];
    _mm_storeu_ps(lanes, s);
    *re = lanes[0] + lanes[2];
    *im = lanes[1] + lanes[3];
}
#endif

// Complex FIR with real taps, 4 outputs at a time with AVX2: each tap is
// reused for 4 sliding windows, so 16 complex MACs cost 4 FMAs.
SDR_API void sdr_fir_cf32(
    const float *buf,
    int n_buf,
    const float *taps_rev,
    int h_len,
    float *out,
    int out_len
) {
    (void) n_buf;
#ifdef SDR_HAVE_AVX2
    int n = 0;
    int k_vec = (h_len / 4) * 4;
    for (; n + 4 <= out_len; n += 4) {
        const float *x0 = buf + (size_t) n * 2;
        const float *x1 = x0 + 2;
        const float *x2 = x0 + 4;
        const float *x3 = x0 + 6;
        __m256 a0 = _mm256_setzero_ps();
        __m256 a1 = _mm256_setzero_ps();
        __m256 a2 = _mm256_setzero_ps();
        __m256 a3 = _mm256_setzero_ps();
        for (int k = 0; k < k_vec; k += 4) {
            const __m128 cv = _mm_loadu_ps(taps_rev + k);
            const __m128 lo = _mm_unpacklo_ps(cv, cv); /* c0,c0,c1,c1 */
            const __m128 hi = _mm_unpackhi_ps(cv, cv); /* c2,c2,c3,c3 */
            const __m256 vc = _mm256_insertf128_ps(_mm256_castps128_ps256(lo), hi, 1);
            a0 = _mm256_fmadd_ps(_mm256_loadu_ps(x0 + 2 * k), vc, a0);
            a1 = _mm256_fmadd_ps(_mm256_loadu_ps(x1 + 2 * k), vc, a1);
            a2 = _mm256_fmadd_ps(_mm256_loadu_ps(x2 + 2 * k), vc, a2);
            a3 = _mm256_fmadd_ps(_mm256_loadu_ps(x3 + 2 * k), vc, a3);
        }
        float re[4], im[4];
        sdr_store_re_im(a0, &re[0], &im[0]);
        sdr_store_re_im(a1, &re[1], &im[1]);
        sdr_store_re_im(a2, &re[2], &im[2]);
        sdr_store_re_im(a3, &re[3], &im[3]);
        for (int j = 0; j < 4; ++j) {
            const float *x = buf + (size_t) (n + j) * 2;
            float sr = re[j];
            float si = im[j];
            for (int k = k_vec; k < h_len; ++k) {
                const float c = taps_rev[k];
                sr += x[2 * k] * c;
                si += x[2 * k + 1] * c;
            }
            out[2 * (n + j)] = sr;
            out[2 * (n + j) + 1] = si;
        }
    }
    for (; n < out_len; ++n) {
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
#else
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
#endif
}

// Complex FIR + integer decimation (polyphase equivalent): one output every
// `decim` complex samples, using the combined prototype filter.
SDR_API void sdr_fir_decimate_cf32(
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

// Streaming complex polyphase decimator with complex coefficients.
//
// Matches the _FastDecimStage.process() matrix formulation used by the high
// sample-rate SDR path (VFO offset folded into the first stage taps).  Safe to
// call concurrently from Python threads: ctypes CDLL calls release the GIL,
// so one channel per worker really runs on separate CPU cores.
//
// x:          input complex64 samples (n_samples)
// coeffs:     (tpp + 1) * factor complex64 coefficients, row-major
// tail:       length = factor * tpp complex64 state, updated in place
// rel:        m0 * factor - prev (0 .. factor - 1)
// out_count:  number of output samples to produce
SDR_API void sdr_polyphase_decim_cf32(
    const float *x,
    int n_samples,
    const float *coeffs,
    int factor,
    int tpp,
    int rel,
    int out_count,
    float *tail,
    float *out
) {
    const int length = factor * tpp;
    const int factor2 = factor * 2;
    for (int j = 0; j < out_count; ++j) {
        float sr = 0.0f;
        float si = 0.0f;
#ifdef SDR_HAVE_AVX2
        __m256 vacc = _mm256_setzero_ps();
#endif
        for (int lag = 0; lag <= tpp; ++lag) {
            const float *c = coeffs + (size_t) lag * factor2;
            const int off = rel + (tpp - lag + j) * factor;
            const float *src = NULL;
            int count = 0;
            const float *src2 = NULL;
            int count2 = 0;
            const float *c2 = NULL;
            if (off >= length) {
                const int xi = off - length;
                if (xi >= n_samples) continue;
                src = x + (size_t) xi * 2;
                count = factor;
                if (xi + count > n_samples) count = n_samples - xi;
            } else if (off + factor <= length) {
                src = tail + (size_t) off * 2;
                count = factor;
            } else {
                const int first = length - off;
                src = tail + (size_t) off * 2;
                count = first;
                int rest = factor - first;
                if (rest > n_samples) rest = n_samples;
                src2 = x;
                count2 = rest;
                c2 = c + 2 * first;
            }
#ifdef SDR_HAVE_AVX2
            int q = 0;
            for (; q + 4 <= count; q += 4) {
                __m256 vx = _mm256_loadu_ps(src + 2 * q);
                __m256 vc = _mm256_loadu_ps(c + 2 * q);
                __m256 xr = _mm256_moveldup_ps(vx);
                __m256 xi = _mm256_movehdup_ps(vx);
                __m256 cs = _mm256_permute_ps(vc, 0xB1);
                __m256 prod = _mm256_fmaddsub_ps(xr, vc, _mm256_mul_ps(xi, cs));
                vacc = _mm256_add_ps(vacc, prod);
            }
            for (; q < count; ++q) {
                const float xr = src[2 * q];
                const float xim = src[2 * q + 1];
                const float cr = c[2 * q];
                const float ci = c[2 * q + 1];
                sr += xr * cr - xim * ci;
                si += xr * ci + xim * cr;
            }
            if (count2 > 0) {
                q = 0;
                for (; q + 4 <= count2; q += 4) {
                    __m256 vx = _mm256_loadu_ps(src2 + 2 * q);
                    __m256 vc = _mm256_loadu_ps(c2 + 2 * q);
                    __m256 xr = _mm256_moveldup_ps(vx);
                    __m256 xi = _mm256_movehdup_ps(vx);
                    __m256 cs = _mm256_permute_ps(vc, 0xB1);
                    __m256 prod = _mm256_fmaddsub_ps(xr, vc, _mm256_mul_ps(xi, cs));
                    vacc = _mm256_add_ps(vacc, prod);
                }
                for (; q < count2; ++q) {
                    const float xr = src2[2 * q];
                    const float xim = src2[2 * q + 1];
                    const float cr = c2[2 * q];
                    const float ci = c2[2 * q + 1];
                    sr += xr * cr - xim * ci;
                    si += xr * ci + xim * cr;
                }
            }
#else
            for (int q = 0; q < count; ++q) {
                const float xr = src[2 * q];
                const float xim = src[2 * q + 1];
                const float cr = c[2 * q];
                const float ci = c[2 * q + 1];
                sr += xr * cr - xim * ci;
                si += xr * ci + xim * cr;
            }
            for (int q = 0; q < count2; ++q) {
                const float xr = src2[2 * q];
                const float xim = src2[2 * q + 1];
                const float cr = c2[2 * q];
                const float ci = c2[2 * q + 1];
                sr += xr * cr - xim * ci;
                si += xr * ci + xim * cr;
            }
#endif
        }
#ifdef SDR_HAVE_AVX2
        {
            float lanes[8];
            _mm256_storeu_ps(lanes, vacc);
            sr += lanes[0] + lanes[2] + lanes[4] + lanes[6];
            si += lanes[1] + lanes[3] + lanes[5] + lanes[7];
        }
#endif
        out[2 * j] = sr;
        out[2 * j + 1] = si;
    }

    // _update_tail(x): keep the last length complex samples.
    if (n_samples >= length) {
        if (length > 0) {
            memcpy(tail, x + (size_t) (n_samples - length) * 2,
                   (size_t) length * 2 * sizeof(float));
        }
    } else if (n_samples > 0) {
        memmove(tail, tail + (size_t) n_samples * 2,
                (size_t) (length - n_samples) * 2 * sizeof(float));
        memcpy(tail + (size_t) (length - n_samples) * 2, x,
               (size_t) n_samples * 2 * sizeof(float));
    }
}

// Apply a residual software VFO rotation to a complex buffer in place.
// phase is the starting phase in radians (double) and is advanced by
// delta * n on return.  Used between two decimation stages where the buffer
// is still tens of thousands of samples per block.
SDR_API void sdr_mix_residual_cf32(
    float *buf,
    int n,
    double delta,
    double *phase
) {
    if (n <= 0) return;
    const double start = *phase;
    const double c = cos(delta);
    const double s = sin(delta);
    double zr = cos(start);
    double zi = sin(start);
    for (int i = 0; i < n; ++i) {
        const float xr = buf[2 * i];
        const float xi = buf[2 * i + 1];
        const float zrf = (float) zr;
        const float zif = (float) zi;
        buf[2 * i] = xr * zrf - xi * zif;
        buf[2 * i + 1] = xr * zif + xi * zrf;
        const double nr = zr * c - zi * s;
        const double ni = zr * s + zi * c;
        zr = nr;
        zi = ni;
        if ((i & 4095) == 4095) {
            const double mag = 1.0 / sqrt(zr * zr + zi * zi);
            zr *= mag;
            zi *= mag;
        }
    }
    double end = start + delta * (double) n;
    end = fmod(end, 6.283185307179586);
    if (end < 0.0) end += 6.283185307179586;
    *phase = end;
}

// Real FIR, valid mode.
SDR_API void sdr_fir_f32(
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
SDR_API void sdr_fir_f32_strided(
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
SDR_API void sdr_morph_open_f32(const float *in, int n, int window, float *out) {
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
SDR_API void sdr_deemph_f32(float *buf, int n, float alpha, float *state) {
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
