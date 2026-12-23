/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Wire protocol between the glibc SDRplay helper process and the Android
 * server's Python client.  All integers are little-endian (aarch64). */
#ifndef SDRSCAN_SDRPLAY_BRIDGE_PROTOCOL_H
#define SDRSCAN_SDRPLAY_BRIDGE_PROTOCOL_H

#include <stdint.h>

#define SDRPB_PROTOCOL_VERSION 1u
#define SDRPB_HELLO_SIZE 92u
#define SDRPB_FRAME_HEADER_SIZE 16u
#define SDRPB_CMD_SIZE 8u

/* Client -> helper commands: 8-byte records (uint32 cmd, uint32 value). */
#define SDRPB_CMD_SET_FREQ 1u
#define SDRPB_CMD_SET_RATE 2u
#define SDRPB_CMD_SET_GAIN_MODE 3u
#define SDRPB_CMD_SET_GAIN 4u
#define SDRPB_CMD_SET_PPM 5u

/* Helper -> client IQ frame: 16-byte header (magic "SPQ1", count, flags,
 * sequence) followed by count int16 little-endian I samples and count int16
 * little-endian Q samples (planar). */
#define SDRPB_FRAME_MAGIC "SPQ1"
#define SDRPB_FRAME_FLAG_RESET 1u

#endif
