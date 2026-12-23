/* SPDX-License-Identifier: GPL-3.0-or-later */
/*
 * Minimal ncurses header for the SDR Scan Android DSD-FME build.
 *
 * The interactive ncurses front end (dsd_ncurses_*.c) is not compiled on
 * Android; SDR Scan controls DSD-FME over stdin/stdout pipes.  Only the
 * ncursesPrinter/ncursesOpen/ncursesClose entry points referenced from the
 * decoder are provided as no-op stubs.
 */
#ifndef SDRSCAN_NCURSES_STUB_H
#define SDRSCAN_NCURSES_STUB_H

#include <stdbool.h>

#ifndef TRUE
#define TRUE 1
#endif
#ifndef FALSE
#define FALSE 0
#endif

#endif
