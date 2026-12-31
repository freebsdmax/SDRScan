/* SPDX-License-Identifier: GPL-3.0-or-later */
/* JNI bridge for the Android USB SDR backends.
 *
 * Variant A: fork/exec a bundled rtl_tcp binary with TERMUX_USB_FD pointing at
 *            the USB file descriptor owned by the app.  No root, no Termux.
 * Variant B: run a rtl_tcp-compatible server inside the app process, backed by
 *            librtlsdr and the same patched libusb.
 */
#include <errno.h>
#include <fcntl.h>
#include <jni.h>
#include <limits.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

#include "rtl-sdr.h"
#include "native_stream.h"

#define USB_CHILD_FD 198

extern char **environ;

static char g_error[256];

static void set_error(const char *text) {
    snprintf(g_error, sizeof(g_error), "%s", text ? text : "");
}

/* ------------------------------------------------------------------ helpers */

static int resolve_usbfs(int fd, char *out, size_t out_len) {
    char proc_path[64];
    char target[PATH_MAX];
    snprintf(proc_path, sizeof(proc_path), "/proc/self/fd/%d", fd);
    ssize_t len = readlink(proc_path, target, sizeof(target) - 1);
    if (len <= 0)
        return -1;
    target[len] = '\0';
    if (out && out_len)
        snprintf(out, out_len, "%s", target);
    if (strncmp(target, "/dev/bus/usb/", 13) != 0)
        return -2;
    return 0;
}

static char **build_env(const char *usb_fd_text) {
    size_t count = 0;
    while (environ && environ[count])
        count++;

    char **envp = (char **)calloc(count + 2, sizeof(char *));
    if (!envp)
        return NULL;

    size_t out = 0;
    for (size_t i = 0; i < count; i++) {
        if (strncmp(environ[i], "TERMUX_USB_FD=", 14) == 0)
            continue;
        envp[out++] = environ[i];
    }

    static char usb_env[32];
    snprintf(usb_env, sizeof(usb_env), "TERMUX_USB_FD=%s", usb_fd_text);
    envp[out++] = usb_env;
    envp[out] = NULL;
    return envp;
}

/* ------------------------------------------------------- SDRplay bridge */

static char *make_env_item(const char *key, const char *value) {
    size_t key_len = strlen(key);
    size_t val_len = strlen(value);
    char *item = (char *)malloc(key_len + val_len + 2);
    if (!item)
        return NULL;
    memcpy(item, key, key_len);
    item[key_len] = '=';
    memcpy(item + key_len + 1, value, val_len + 1);
    return item;
}

static char **build_sdrplay_env(const char *shm_dir, const char *preload) {
    size_t count = 0;
    while (environ && environ[count])
        count++;
    char **envp = (char **)calloc(count + 6, sizeof(char *));
    if (!envp)
        return NULL;
    size_t out = 0;
    for (size_t i = 0; i < count; i++) {
        if (strncmp(environ[i], "TERMUX_USB_FD=", 14) == 0 ||
            strncmp(environ[i], "SDRPLAY_SHM_DIR=", 16) == 0 ||
            strncmp(environ[i], "GLIBC_TUNABLES=", 15) == 0 ||
            strncmp(environ[i], "LD_PRELOAD=", 11) == 0)
            continue;
        envp[out++] = environ[i];
    }
    char *items[4] = {
        make_env_item("TERMUX_USB_FD", "198"),
        make_env_item("SDRPLAY_SHM_DIR", shm_dir ? shm_dir : ""),
        // Android's app seccomp policy kills the rseq syscall with SIGSYS;
        // glibc 2.35 supports disabling its rseq registration via tunable.
        make_env_item("GLIBC_TUNABLES", "glibc.pthread.rseq=0"),
        make_env_item("LD_PRELOAD", preload ? preload : ""),
    };
    for (int k = 0; k < 4; k++) {
        if (items[k])
            envp[out++] = items[k];
    }
    envp[out] = NULL;
    return envp;
}

JNIEXPORT jint JNICALL
Java_com_sdrscan_server_NativeUsb_sdrplayStart(JNIEnv *env, jclass clazz, jint usb_fd,
                                               jint port, jstring loader_path,
                                               jstring helper_path, jstring lib_dir,
                                               jstring service_path, jstring shm_dir,
                                               jstring log_path, jstring preload_path) {
    (void)clazz;
    const char *loader = (*env)->GetStringUTFChars(env, loader_path, NULL);
    const char *helper = (*env)->GetStringUTFChars(env, helper_path, NULL);
    const char *libdir = (*env)->GetStringUTFChars(env, lib_dir, NULL);
    const char *service = (*env)->GetStringUTFChars(env, service_path, NULL);
    const char *shm = (*env)->GetStringUTFChars(env, shm_dir, NULL);
    const char *log = (*env)->GetStringUTFChars(env, log_path, NULL);
    const char *preload = (*env)->GetStringUTFChars(env, preload_path, NULL);
    int rc = -1;
    if (!loader || !helper || !libdir || !service || !shm || !log || !preload) {
        set_error("out of memory");
        rc = -1;
        goto done;
    }

    char resolved[PATH_MAX];
    if ((int)usb_fd >= 0) {
        int check = resolve_usbfs((int)usb_fd, resolved, sizeof(resolved));
        if (check != 0) {
            char msg[192];
            snprintf(msg, sizeof(msg), "fd %d is not a USB device (%s)", (int)usb_fd,
                     check == -1 ? "readlink failed" : resolved);
            set_error(msg);
            rc = -2;
            goto done;
        }
    } else {
        resolved[0] = '\0';
    }

    char port_text[16];
    snprintf(port_text, sizeof(port_text), "%d", (int)port);
    char *argv[] = {
        (char *)loader, "--library-path", (char *)libdir, (char *)helper,
        port_text, (char *)shm, (char *)loader, (char *)libdir,
        (char *)service, (char *)log, NULL,
    };
    char **envp = build_sdrplay_env(shm, preload);
    if (!envp) {
        set_error("cannot build environment");
        rc = -1;
        goto done;
    }

    pid_t pid = fork();
    if (pid < 0) {
        int err = errno;
        char msg[96];
        snprintf(msg, sizeof(msg), "fork failed (errno %d)", err);
        set_error(msg);
        rc = -err;
        goto done;
    }
    if (pid == 0) {
        prctl(PR_SET_PDEATHSIG, SIGTERM);
        if (getppid() == 1)
            _exit(1);
        int log_fd = open(log, O_WRONLY | O_CREAT | O_APPEND, 0600);
        if (log_fd >= 0) {
            dup2(log_fd, STDOUT_FILENO);
            dup2(log_fd, STDERR_FILENO);
            if (log_fd > 2)
                close(log_fd);
        }
        int devnull = open("/dev/null", O_RDONLY);
        if (devnull >= 0) {
            dup2(devnull, STDIN_FILENO);
            if (devnull > 2)
                close(devnull);
        }
        if ((int)usb_fd >= 0) {
            fcntl((int)usb_fd, F_SETFD, 0);
            if (dup2((int)usb_fd, 198) >= 0)
                fcntl(198, F_SETFD, 0);
        }
        execve(loader, argv, envp);
        _exit(127);
    }

    usleep(80000);
    int status = 0;
    pid_t reaped = waitpid(pid, &status, WNOHANG);
    if (reaped == pid) {
        char msg[192];
        if (WIFEXITED(status))
            snprintf(msg, sizeof(msg), "SDRplay bridge exited immediately (code %d)",
                     WEXITSTATUS(status));
        else
            snprintf(msg, sizeof(msg), "SDRplay bridge was killed (signal %d)",
                     WIFSIGNALED(status) ? WTERMSIG(status) : 0);
        set_error(msg);
        rc = -3;
        goto done;
    }
    set_error("");
    rc = (jint)pid;

done:
    if (loader) (*env)->ReleaseStringUTFChars(env, loader_path, loader);
    if (helper) (*env)->ReleaseStringUTFChars(env, helper_path, helper);
    if (libdir) (*env)->ReleaseStringUTFChars(env, lib_dir, libdir);
    if (service) (*env)->ReleaseStringUTFChars(env, service_path, service);
    if (shm) (*env)->ReleaseStringUTFChars(env, shm_dir, shm);
    if (log) (*env)->ReleaseStringUTFChars(env, log_path, log);
    if (preload) (*env)->ReleaseStringUTFChars(env, preload_path, preload);
    return rc;
}

/* ------------------------------------------------ B200 / UHD glibc bridge */

static char **build_uhd_env(const char *images_dir) {
    size_t count = 0;
    while (environ && environ[count])
        count++;
    char **envp = (char **)calloc(count + 6, sizeof(char *));
    if (!envp)
        return NULL;
    size_t out = 0;
    for (size_t i = 0; i < count; i++) {
        if (strncmp(environ[i], "TERMUX_USB_FD=", 14) == 0 ||
            strncmp(environ[i], "GLIBC_TUNABLES=", 15) == 0 ||
            strncmp(environ[i], "LD_PRELOAD=", 11) == 0 ||
            strncmp(environ[i], "UHD_IMAGES_DIR=", 15) == 0)
            continue;
        envp[out++] = environ[i];
    }
    char *items[3] = {
        make_env_item("TERMUX_USB_FD", "198"),
        make_env_item("GLIBC_TUNABLES", "glibc.pthread.rseq=0"),
        make_env_item("UHD_IMAGES_DIR", images_dir ? images_dir : ""),
    };
    for (int k = 0; k < 3; k++) {
        if (items[k])
            envp[out++] = items[k];
    }
    envp[out] = NULL;
    return envp;
}

JNIEXPORT jint JNICALL
Java_com_sdrscan_server_NativeUsb_b200Start(JNIEnv *env, jclass clazz, jint usb_fd,
                                            jstring loader_path, jstring helper_path,
                                            jstring lib_dir, jint ctrl_port, jint data_port,
                                            jstring images_dir, jstring log_path) {
    (void)clazz;
    const char *loader = (*env)->GetStringUTFChars(env, loader_path, NULL);
    const char *helper = (*env)->GetStringUTFChars(env, helper_path, NULL);
    const char *libdir = (*env)->GetStringUTFChars(env, lib_dir, NULL);
    const char *images = (*env)->GetStringUTFChars(env, images_dir, NULL);
    const char *log = (*env)->GetStringUTFChars(env, log_path, NULL);
    int rc = -1;
    if (!loader || !helper || !libdir || !images || !log) {
        set_error("out of memory");
        goto done;
    }
    char resolved[PATH_MAX];
    int check = resolve_usbfs((int)usb_fd, resolved, sizeof(resolved));
    if (check != 0) {
        char msg[192];
        snprintf(msg, sizeof(msg), "fd %d is not a USB device (%s)", (int)usb_fd,
                 check == -1 ? "readlink failed" : resolved);
        set_error(msg);
        rc = -2;
        goto done;
    }
    char ctrl_text[16];
    char data_text[16];
    snprintf(ctrl_text, sizeof(ctrl_text), "%d", (int)ctrl_port);
    snprintf(data_text, sizeof(data_text), "%d", (int)data_port);
    char *argv[] = {
        (char *)loader, "--library-path", (char *)libdir, (char *)helper,
        "--ctrl-port", ctrl_text, "--data-port", data_text, NULL,
    };
    char **envp = build_uhd_env(images);
    if (!envp) {
        set_error("cannot build environment");
        rc = -1;
        goto done;
    }
    pid_t pid = fork();
    if (pid < 0) {
        int err = errno;
        char msg[96];
        snprintf(msg, sizeof(msg), "fork failed (errno %d)", err);
        set_error(msg);
        free(envp);
        rc = -err;
        goto done;
    }
    if (pid == 0) {
        prctl(PR_SET_PDEATHSIG, SIGTERM);
        if (getppid() == 1)
            _exit(1);
        int log_fd = open(log, O_WRONLY | O_CREAT | O_APPEND, 0600);
        if (log_fd >= 0) {
            dup2(log_fd, STDOUT_FILENO);
            dup2(log_fd, STDERR_FILENO);
            if (log_fd > 2)
                close(log_fd);
        }
        int devnull = open("/dev/null", O_RDONLY);
        if (devnull >= 0) {
            dup2(devnull, STDIN_FILENO);
            if (devnull > 2)
                close(devnull);
        }
        fcntl((int)usb_fd, F_SETFD, 0);
        if (dup2((int)usb_fd, 198) >= 0)
            fcntl(198, F_SETFD, 0);
        execve(loader, argv, envp);
        _exit(127);
    }
    free(envp);
    usleep(80000);
    int status = 0;
    pid_t reaped = waitpid(pid, &status, WNOHANG);
    if (reaped == pid) {
        char msg[192];
        if (WIFEXITED(status))
            snprintf(msg, sizeof(msg), "B200 bridge exited immediately (code %d)",
                     WEXITSTATUS(status));
        else
            snprintf(msg, sizeof(msg), "B200 bridge was killed (signal %d)",
                     WIFSIGNALED(status) ? WTERMSIG(status) : 0);
        set_error(msg);
        rc = -3;
        goto done;
    }
    set_error("");
    rc = (jint)pid;
done:
    if (loader) (*env)->ReleaseStringUTFChars(env, loader_path, loader);
    if (helper) (*env)->ReleaseStringUTFChars(env, helper_path, helper);
    if (libdir) (*env)->ReleaseStringUTFChars(env, lib_dir, libdir);
    if (images) (*env)->ReleaseStringUTFChars(env, images_dir, images);
    if (log) (*env)->ReleaseStringUTFChars(env, log_path, log);
    return rc;
}

/* ------------------------------------------- long-running native daemon */

JNIEXPORT jint JNICALL
Java_com_sdrscan_server_NativeUsb_daemonStart(JNIEnv *env, jclass clazz,
                                              jstring exec_path, jstring log_path) {
    (void)clazz;
    const char *path = (*env)->GetStringUTFChars(env, exec_path, NULL);
    const char *log = (*env)->GetStringUTFChars(env, log_path, NULL);
    if (!path || !log) {
        set_error("out of memory");
        if (path) (*env)->ReleaseStringUTFChars(env, exec_path, path);
        if (log) (*env)->ReleaseStringUTFChars(env, log_path, log);
        return -1;
    }
    char *argv[] = {(char *)path, NULL};
    pid_t pid = fork();
    if (pid < 0) {
        set_error("fork failed");
        (*env)->ReleaseStringUTFChars(env, exec_path, path);
        (*env)->ReleaseStringUTFChars(env, log_path, log);
        return -1;
    }
    if (pid == 0) {
        prctl(PR_SET_PDEATHSIG, SIGTERM);
        if (getppid() == 1)
            _exit(1);
        int log_fd = open(log, O_WRONLY | O_CREAT | O_APPEND, 0600);
        if (log_fd >= 0) {
            dup2(log_fd, STDOUT_FILENO);
            dup2(log_fd, STDERR_FILENO);
            if (log_fd > 2)
                close(log_fd);
        }
        int devnull = open("/dev/null", O_RDONLY);
        if (devnull >= 0) {
            dup2(devnull, STDIN_FILENO);
            if (devnull > 2)
                close(devnull);
        }
        execv(path, argv);
        _exit(127);
    }
    usleep(80000);
    int status = 0;
    pid_t reaped = waitpid(pid, &status, WNOHANG);
    if (reaped == pid) {
        char msg[192];
        if (WIFEXITED(status))
            snprintf(msg, sizeof(msg), "daemon exited immediately (code %d)",
                     WEXITSTATUS(status));
        else
            snprintf(msg, sizeof(msg), "daemon was killed (signal %d)",
                     WIFSIGNALED(status) ? WTERMSIG(status) : 0);
        set_error(msg);
        (*env)->ReleaseStringUTFChars(env, exec_path, path);
        (*env)->ReleaseStringUTFChars(env, log_path, log);
        return -3;
    }
    set_error("");
    (*env)->ReleaseStringUTFChars(env, exec_path, path);
    (*env)->ReleaseStringUTFChars(env, log_path, log);
    return (jint)pid;
}

/* --------------------------------------------------------------- variant A */

JNIEXPORT jint JNICALL
Java_com_sdrscan_server_NativeUsb_rtlTcpStart(JNIEnv *env, jclass clazz, jint usb_fd,
                                              jstring exec_path, jint port,
                                              jint sample_rate, jstring log_path) {
    (void)clazz;
    const char *path = (*env)->GetStringUTFChars(env, exec_path, NULL);
    const char *log = (*env)->GetStringUTFChars(env, log_path, NULL);
    if (!path || !log) {
        set_error("out of memory");
        if (path) (*env)->ReleaseStringUTFChars(env, exec_path, path);
        if (log) (*env)->ReleaseStringUTFChars(env, log_path, log);
        return -1;
    }

    char resolved[PATH_MAX];
    int check = resolve_usbfs((int)usb_fd, resolved, sizeof(resolved));
    if (check != 0) {
        char msg[192];
        snprintf(msg, sizeof(msg), "fd %d is not a USB device (%s)", (int)usb_fd,
                 check == -1 ? "readlink failed" : resolved);
        set_error(msg);
        (*env)->ReleaseStringUTFChars(env, exec_path, path);
        (*env)->ReleaseStringUTFChars(env, log_path, log);
        return -2;
    }

    char port_text[16];
    char rate_text[16];
    snprintf(port_text, sizeof(port_text), "%d", (int)port);
    snprintf(rate_text, sizeof(rate_text), "%d", (int)sample_rate);

    char *argv[] = {(char *)path, "-a", "127.0.0.1", "-p", port_text,
                    "-s",        rate_text, "-d", "0", NULL};

    char **envp = build_env("198");
    if (!envp) {
        set_error("cannot build environment");
        (*env)->ReleaseStringUTFChars(env, exec_path, path);
        (*env)->ReleaseStringUTFChars(env, log_path, log);
        return -1;
    }

    pid_t pid = fork();
    if (pid < 0) {
        int err = errno;
        set_error("fork failed");
        free(envp);
        (*env)->ReleaseStringUTFChars(env, exec_path, path);
        (*env)->ReleaseStringUTFChars(env, log_path, log);
        return -err;
    }

    if (pid == 0) {
        /* child: only async-signal-safe work until execve() */
        prctl(PR_SET_PDEATHSIG, SIGTERM); /* die with the app, release the dongle */
        if (getppid() == 1)
            _exit(1);
        int log_fd = open(log, O_WRONLY | O_CREAT | O_APPEND, 0600);
        if (log_fd >= 0) {
            dup2(log_fd, STDOUT_FILENO);
            dup2(log_fd, STDERR_FILENO);
        }
        int devnull = open("/dev/null", O_RDONLY);
        if (devnull >= 0)
            dup2(devnull, STDIN_FILENO);

        fcntl((int)usb_fd, F_SETFD, 0);
        if (dup2((int)usb_fd, USB_CHILD_FD) >= 0)
            fcntl(USB_CHILD_FD, F_SETFD, 0);

        execve(path, argv, envp);
        _exit(127);
    }

    free(envp);

    /* Give the child a moment to fail early (bad binary, no permission). */
    usleep(80000);
    int status = 0;
    pid_t reaped = waitpid(pid, &status, WNOHANG);
    if (reaped == pid) {
        char msg[192];
        if (WIFEXITED(status))
            snprintf(msg, sizeof(msg), "rtl_tcp exited immediately (code %d)",
                     WEXITSTATUS(status));
        else
            snprintf(msg, sizeof(msg), "rtl_tcp was killed (signal %d)",
                     WIFSIGNALED(status) ? WTERMSIG(status) : 0);
        set_error(msg);
        (*env)->ReleaseStringUTFChars(env, exec_path, path);
        (*env)->ReleaseStringUTFChars(env, log_path, log);
        return -3;
    }

    set_error("");
    (*env)->ReleaseStringUTFChars(env, exec_path, path);
    (*env)->ReleaseStringUTFChars(env, log_path, log);
    return (jint)pid;
}

JNIEXPORT jboolean JNICALL
Java_com_sdrscan_server_NativeUsb_rtlTcpAlive(JNIEnv *env, jclass clazz, jint pid) {
    (void)env;
    (void)clazz;
    if (pid <= 0)
        return JNI_FALSE;
    int status = 0;
    pid_t r = waitpid((pid_t)pid, &status, WNOHANG);
    /* r == 0: still running (and not reaped).  r == pid: exited and now reaped. */
    return (r == 0) ? JNI_TRUE : JNI_FALSE;
}

JNIEXPORT void JNICALL
Java_com_sdrscan_server_NativeUsb_rtlTcpStop(JNIEnv *env, jclass clazz, jint pid) {
    (void)env;
    (void)clazz;
    if (pid <= 0)
        return;

    int status = 0;
    pid_t r = waitpid((pid_t)pid, &status, WNOHANG);
    if (r != 0)
        return; /* already reaped, or not our child: never signal a reused pid */

    kill((pid_t)pid, SIGTERM);
    for (int i = 0; i < 40; i++) {
        r = waitpid((pid_t)pid, &status, WNOHANG);
        if (r != 0)
            return;
        usleep(20000);
    }
    kill((pid_t)pid, SIGKILL);
    waitpid((pid_t)pid, &status, 0);
}

/* --------------------------------------------------------------- variant B */

JNIEXPORT jint JNICALL
Java_com_sdrscan_server_NativeUsb_nativeStart(JNIEnv *env, jclass clazz, jint usb_fd,
                                              jint port, jint sample_rate,
                                              jint frequency, jint gain, jint ppm) {
    (void)env;
    (void)clazz;

    char resolved[PATH_MAX];
    int check = resolve_usbfs((int)usb_fd, resolved, sizeof(resolved));
    if (check != 0) {
        char msg[192];
        snprintf(msg, sizeof(msg), "fd %d is not a USB device (%s)", (int)usb_fd,
                 check == -1 ? "readlink failed" : resolved);
        set_error(msg);
        return -2;
    }

    int rc = native_stream_start((int)usb_fd, (int)port, (int)sample_rate,
                                 (int)frequency, (int)gain, (int)ppm);
    if (rc != 0) {
        char buf[256];
        native_stream_error(buf, sizeof(buf));
        if (buf[0])
            set_error(buf);
    } else {
        set_error("");
    }
    return rc;
}

JNIEXPORT jint JNICALL
Java_com_sdrscan_server_NativeUsb_nativeFakeStart(JNIEnv *env, jclass clazz,
                                                  jint port, jint sample_rate) {
    (void)env;
    (void)clazz;
    int rc = native_stream_start_fake((int)port, (int)sample_rate);
    if (rc != 0) {
        char buf[256];
        native_stream_error(buf, sizeof(buf));
        if (buf[0])
            set_error(buf);
    } else {
        set_error("");
    }
    return rc;
}

JNIEXPORT void JNICALL
Java_com_sdrscan_server_NativeUsb_nativeStop(JNIEnv *env, jclass clazz) {
    (void)env;
    (void)clazz;
    native_stream_stop();
}

JNIEXPORT jboolean JNICALL
Java_com_sdrscan_server_NativeUsb_nativeRunning(JNIEnv *env, jclass clazz) {
    (void)env;
    (void)clazz;
    return native_stream_running() ? JNI_TRUE : JNI_FALSE;
}

/* -------------------------------------------------------------- diagnostics */

JNIEXPORT jboolean JNICALL
Java_com_sdrscan_server_NativeUsb_fdIsUsbDevice(JNIEnv *env, jclass clazz, jint fd) {
    (void)env;
    (void)clazz;
    return resolve_usbfs((int)fd, NULL, 0) == 0 ? JNI_TRUE : JNI_FALSE;
}

JNIEXPORT jstring JNICALL
Java_com_sdrscan_server_NativeUsb_fdTarget(JNIEnv *env, jclass clazz, jint fd) {
    (void)clazz;
    char target[PATH_MAX];
    if (resolve_usbfs((int)fd, target, sizeof(target)) == 0)
        return (*env)->NewStringUTF(env, target);
    return (*env)->NewStringUTF(env, "");
}

JNIEXPORT jstring JNICALL
Java_com_sdrscan_server_NativeUsb_lastError(JNIEnv *env, jclass clazz) {
    (void)clazz;
    return (*env)->NewStringUTF(env, g_error);
}

JNIEXPORT jstring JNICALL
Java_com_sdrscan_server_NativeUsb_selfTest(JNIEnv *env, jclass clazz) {
    (void)clazz;
    char buf[256];
    unsetenv("TERMUX_USB_FD");
    int count = rtlsdr_get_device_count();
    snprintf(buf, sizeof(buf), "librtlsdr OK, пристроїв: %d", count);
    return (*env)->NewStringUTF(env, buf);
}

/* Runs the bundled executable without USB and returns its exit code.  Used by
 * the UI self-test: it proves that nativeLibraryDir extraction + exec works on
 * this device, even when no dongle is attached. */
JNIEXPORT jint JNICALL
Java_com_sdrscan_server_NativeUsb_execProbe(JNIEnv *env, jclass clazz,
                                            jstring exec_path, jstring log_path) {
    (void)clazz;
    const char *path = (*env)->GetStringUTFChars(env, exec_path, NULL);
    const char *log = (*env)->GetStringUTFChars(env, log_path, NULL);
    if (!path || !log) {
        set_error("out of memory");
        if (path) (*env)->ReleaseStringUTFChars(env, exec_path, path);
        if (log) (*env)->ReleaseStringUTFChars(env, log_path, log);
        return -1;
    }

    char *argv[] = {(char *)path, "-a", "127.0.0.1", "-p", "1234", "-s", "240000",
                    "-d",        "0", NULL};

    pid_t pid = fork();
    if (pid < 0) {
        set_error("fork failed");
        (*env)->ReleaseStringUTFChars(env, exec_path, path);
        (*env)->ReleaseStringUTFChars(env, log_path, log);
        return -1;
    }

    if (pid == 0) {
        prctl(PR_SET_PDEATHSIG, SIGTERM);
        if (getppid() == 1)
            _exit(1);
        int log_fd = open(log, O_WRONLY | O_CREAT | O_APPEND, 0600);
        if (log_fd >= 0) {
            dup2(log_fd, STDOUT_FILENO);
            dup2(log_fd, STDERR_FILENO);
        }
        int devnull = open("/dev/null", O_RDONLY);
        if (devnull >= 0)
            dup2(devnull, STDIN_FILENO);
        execv(path, argv);
        _exit(127);
    }

    /* rtl_tcp exits by itself when no dongle is present; wait at most 3 s. */
    int status = 0;
    for (int i = 0; i < 150; i++) {
        if (waitpid(pid, &status, WNOHANG) == pid) {
            (*env)->ReleaseStringUTFChars(env, exec_path, path);
            (*env)->ReleaseStringUTFChars(env, log_path, log);
            return WIFEXITED(status) ? WEXITSTATUS(status) : -2;
        }
        usleep(20000);
    }

    kill(pid, SIGKILL);
    waitpid(pid, NULL, 0);
    (*env)->ReleaseStringUTFChars(env, exec_path, path);
    (*env)->ReleaseStringUTFChars(env, log_path, log);
    return 100; /* still running after 3 s */
}
