/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Minimal libusb configuration for Android / bionic.
 *
 * This replaces the config.h that autotools would generate.  Only the POSIX /
 * Linux usbfs backend is enabled; udev is intentionally absent.
 */
#ifndef SDRSCAN_LIBUSB_CONFIG_H
#define SDRSCAN_LIBUSB_CONFIG_H

#define _GNU_SOURCE 1

#define PLATFORM_POSIX 1
#define ENABLE_LOGGING 1
#define DEFAULT_VISIBILITY __attribute__((visibility("default")))
#define PRINTF_FORMAT(a, b) __attribute__((__format__(__printf__, a, b)))

#define HAVE_ASM_TYPES_H 1
#define HAVE_CLOCK_GETTIME 1
#define HAVE_DLFCN_H 1
#define HAVE_EVENTFD 1
#define HAVE_DECL_EFD_CLOEXEC 1
#define HAVE_DECL_EFD_NONBLOCK 1
#define HAVE_DECL_TFD_CLOEXEC 1
#define HAVE_DECL_TFD_NONBLOCK 1
#define HAVE_INTTYPES_H 1
#define HAVE_PIPE2 1
#define HAVE_PTHREAD_SETNAME_NP 1
#define HAVE_STDINT_H 1
#define HAVE_STDIO_H 1
#define HAVE_STDLIB_H 1
#define HAVE_STRINGS_H 1
#define HAVE_STRING_H 1
#define HAVE_STRUCT_TIMESPEC 1
#define HAVE_SYS_STAT_H 1
#define HAVE_SYS_TIME_H 1
#define HAVE_SYS_TYPES_H 1
#define HAVE_TIMERFD 1
#define HAVE_UNISTD_H 1

#define PACKAGE "libusb-1.0"
#define PACKAGE_NAME "libusb"
#define PACKAGE_VERSION "1.0.27"
#define VERSION "1.0.27"

#endif
