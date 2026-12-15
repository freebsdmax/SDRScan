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
