/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Minimal pthread compatibility layer for building libhackrf with MSVC.
 * Implements only the primitives used by hackrf.c (mutex, condition
 * variable, thread create/join) on top of the Win32 API. */
#ifndef SDRSCAN_WIN_PTHREAD_SHIM_H
#define SDRSCAN_WIN_PTHREAD_SHIM_H

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <process.h>
#include <stdint.h>
#include <stdlib.h>

typedef struct {
    CRITICAL_SECTION cs;
} pthread_mutex_t;

typedef struct {
    CONDITION_VARIABLE cv;
} pthread_cond_t;

typedef HANDLE pthread_t;

static __inline int pthread_mutex_init(pthread_mutex_t *m, const void *attr)
{
    (void)attr;
    InitializeCriticalSection(&m->cs);
    return 0;
}

static __inline int pthread_mutex_destroy(pthread_mutex_t *m)
{
    DeleteCriticalSection(&m->cs);
    return 0;
}

static __inline int pthread_mutex_lock(pthread_mutex_t *m)
{
    EnterCriticalSection(&m->cs);
    return 0;
}

static __inline int pthread_mutex_unlock(pthread_mutex_t *m)
{
    LeaveCriticalSection(&m->cs);
    return 0;
}

static __inline int pthread_cond_init(pthread_cond_t *c, const void *attr)
{
    (void)attr;
    InitializeConditionVariable(&c->cv);
    return 0;
}

static __inline int pthread_cond_destroy(pthread_cond_t *c)
{
    (void)c;
    return 0;
}

static __inline int pthread_cond_wait(pthread_cond_t *c, pthread_mutex_t *m)
{
    return SleepConditionVariableCS(&c->cv, &m->cs, INFINITE) ? 0 : -1;
}

static __inline int pthread_cond_broadcast(pthread_cond_t *c)
{
    WakeAllConditionVariable(&c->cv);
    return 0;
}

typedef struct {
    void *(*start)(void *);
    void *arg;
} sdrscan_pthread_start_t;

static __inline unsigned __stdcall sdrscan_pthread_trampoline(void *p)
{
    sdrscan_pthread_start_t *s = (sdrscan_pthread_start_t *)p;
    void *(*start)(void *) = s->start;
    void *arg = s->arg;
    free(s);
    start(arg);
    return 0;
}

static __inline int pthread_create(
    pthread_t *thread, const void *attr, void *(*start)(void *), void *arg)
{
    sdrscan_pthread_start_t *s;
    uintptr_t handle;
    (void)attr;
    s = (sdrscan_pthread_start_t *)malloc(sizeof(*s));
    if (!s) return -1;
    s->start = start;
    s->arg = arg;
    handle = _beginthreadex(NULL, 0, sdrscan_pthread_trampoline, s, 0, NULL);
    if (!handle) {
        free(s);
        return -1;
    }
    *thread = (HANDLE)handle;
    return 0;
}

static __inline int pthread_join(pthread_t thread, void **retval)
{
    DWORD wait_result;
    if (retval) *retval = NULL;
    wait_result = WaitForSingleObject(thread, INFINITE);
    CloseHandle(thread);
    return wait_result == WAIT_OBJECT_0 ? 0 : -1;
}

#endif
