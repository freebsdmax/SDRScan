/* SPDX-License-Identifier: GPL-3.0-or-later */
#include "dsd.h"

/* The ncurses UI is not compiled for Android (see stubs/include/ncurses.h). */
void ncursesOpen(dsd_opts *opts, dsd_state *state)
{
    (void)opts;
    (void)state;
}

void ncursesClose(void)
{
}

void ncursesPrinter(dsd_opts *opts, dsd_state *state)
{
    (void)opts;
    (void)state;
}

void ncursesMenu(dsd_opts *opts, dsd_state *state)
{
    (void)opts;
    (void)state;
}

uint8_t ncurses_input_handler(dsd_opts *opts, dsd_state *state, int c)
{
    (void)opts;
    (void)state;
    (void)c;
    return 0;
}
