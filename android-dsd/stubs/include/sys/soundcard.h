/* SPDX-License-Identifier: GPL-3.0-or-later */
/*
 * Minimal OSS soundcard constants for the SDR Scan Android DSD-FME build.
 *
 * Android does not ship <sys/soundcard.h>.  DSD-FME only needs these names to
 * compile its unused /dev/dsp code paths; SDR Scan uses stdin/stdout audio.
 */
#ifndef SDRSCAN_SOUNDCARD_STUB_H
#define SDRSCAN_SOUNDCARD_STUB_H

#define SNDCTL_DSP_RESET    0x5000
#define SNDCTL_DSP_SPEED    0x5002
#define SNDCTL_DSP_STEREO   0x5003
#define SNDCTL_DSP_SETFMT   0x5005
#define SNDCTL_DSP_CHANNELS 0x5006

#define AFMT_S16_LE 0x00000010

#endif
