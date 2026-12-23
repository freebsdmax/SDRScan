# SPDX-License-Identifier: GPL-3.0-or-later
cmake_minimum_required(VERSION 3.20)
project(sdrscandsp C)

add_library(sdrscan_dsp SHARED dsp.c)
target_compile_options(sdrscan_dsp PRIVATE -O3 -ffast-math -funroll-loops)
if(ANDROID_ABI STREQUAL "armeabi-v7a")
    # NDK defaults 32-bit ARM to vfpv3-d16 without NEON; all Android 8+
    # armeabi-v7a devices in practice have NEON (and this TV box needs it).
    target_compile_options(sdrscan_dsp PRIVATE -mfpu=neon-vfpv4 -mfloat-abi=softfp)
endif()
target_link_options(sdrscan_dsp PRIVATE "-Wl,--build-id=none")
