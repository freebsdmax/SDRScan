#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Build the Android SDRplay bridge (glibc helper, shim, patched libusb).

The SDRplay Linux ARM64 API is glibc-only, so the helper is cross-linked with
the NDK clang against an Ubuntu 22.04 arm64 sysroot (headers + CRT objects).
The runtime shared libraries are vendored under android-usb/sdrplay/vendor and
copied into jniLibs under Android-friendly lib*.so names.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
USB = ROOT / "android-usb"
SDRPLAY = USB / "sdrplay"
VENDOR = SDRPLAY / "vendor"
API_VENDOR = VENDOR / "sdrplay_linux_api_arm64"
GLIBC_VENDOR = VENDOR / "glibc_arm64"
LIBUSB_SRC = USB / "src" / "libusb-1.0.27"
NATIVE_INC = USB / "native"
STAGE = SDRPLAY / "build"
JNI_OUT = ROOT / "server" / "android-app" / "app" / "src" / "main" / "jniLibs" / "arm64-v8a"

SDK = Path(os.environ.get("ANDROID_SDK_ROOT") or os.environ.get("ANDROID_HOME") or Path.home() / "AppData/Local/Android/Sdk")
NDK_ROOT = SDK / "ndk"
if not NDK_ROOT.is_dir():
    raise SystemExit(f"Android NDK not found under {NDK_ROOT}")
NDK = sorted(p for p in NDK_ROOT.iterdir() if p.is_dir())[-1]
CLANG = NDK / "toolchains/llvm/prebuilt/windows-x86_64/bin/clang.exe"
if not CLANG.is_file():
    CLANG = NDK / "toolchains/llvm/prebuilt/linux-x86_64/bin/clang"
if not CLANG.is_file():
    raise SystemExit(f"clang not found under {NDK}")

SYSROOT = Path(
    os.environ.get("SDRPLAY_GLIBC_SYSROOT")
    or r"C:\Users\Max\AppData\Local\Temp\opencode\sdrplay_glibc\root"
)
GLIBC_LIBDIR = SYSROOT / "usr/lib/aarch64-linux-gnu"
if not (GLIBC_LIBDIR / "crt1.o").is_file():
    raise SystemExit(
        f"glibc cross sysroot not found at {SYSROOT}; "
        "set SDRPLAY_GLIBC_SYSROOT to an extracted Ubuntu 22.04 arm64 sysroot"
    )


def run(args: list[str], cwd: Path | None = None) -> None:
    print("+", " ".join(str(a) for a in args[:8]), "..." if len(args) > 8 else "")
    res = subprocess.run([str(a) for a in args], cwd=str(cwd) if cwd else None)
    if res.returncode != 0:
        raise SystemExit(res.returncode)


def base_flags() -> list[str]:
    return [
        str(CLANG), "--target=aarch64-linux-gnu", f"--sysroot={SYSROOT}",
        "-fuse-ld=lld", "-O2", "-g0", "-nostdlib",
        "-L", str(GLIBC_LIBDIR),
        f"-Wl,-rpath-link,{GLIBC_LIBDIR}",
    ]


def patch_glibc_for_android(data: bytes) -> bytes:
    """Patch three hot spots in Ubuntu 22.04 arm64 glibc 2.35 for app seccomp.

    Android's untrusted_app seccomp policy kills the process with SIGSYS when
    glibc calls set_robust_list (99) or faccessat2 (439).  The app cannot lift
    its inherited seccomp filter, so the bundled libc is patched in place:

    * 0x7d410  early thread init: set_robust_list -> nop
    * 0xb6fb8  _Fork child: set_robust_list -> nop
    * 0xd80d4  faccessat wrapper: syscall 439 -> 48 (legacy faccessat)

    Robust-mutex owner-death recovery is not used by the SDRplay helper; the
    legacy faccessat syscall is allowed and matches bionic's access() path.
    rseq (293) is disabled with GLIBC_TUNABLES=glibc.pthread.rseq=0.
    """
    buf = bytearray(data)
    svc = bytes.fromhex("010000d4")
    nop = bytes.fromhex("1f2003d5")

    def expect(off: int, old: bytes, what: str) -> None:
        if bytes(buf[off : off + len(old)]) != old:
            raise SystemExit(f"glibc patch mismatch at {off:#x} ({what})")

    for off, what in ((0x7D410, "early set_robust_list"), (0xB6FB8, "_Fork set_robust_list")):
        expect(off, svc, what)
        buf[off : off + 4] = nop
    old_faccessat2 = (0xD2800000 | (0x1B7 << 5) | 8).to_bytes(4, "little")
    new_faccessat = (0xD2800000 | (0x30 << 5) | 8).to_bytes(4, "little")
    expect(0xD80D4, old_faccessat2, "faccessat2")
    buf[0xD80D4 : 0xD80D8] = new_faccessat
    return bytes(buf)


def patch_ld_for_android(data: bytes) -> bytes:
    """Patch ld.so 2.35: its early TLS init calls set_robust_list (blocked)."""
    buf = bytearray(data)
    off = 0x120FC
    svc = bytes.fromhex("010000d4")
    nop = bytes.fromhex("1f2003d5")
    if bytes(buf[off : off + 4]) != svc:
        raise SystemExit(f"ld.so patch mismatch at {off:#x}")
    buf[off : off + 4] = nop
    return bytes(buf)


def build() -> None:
    STAGE.mkdir(parents=True, exist_ok=True)

    # 1) glibc shm_open/shm_unlink redirection
    run(base_flags() + [
        "-shared", "-fPIC", "-Wl,-soname,libsdrshim.so",
        "-o", str(STAGE / "libsdrshim.so"), str(SDRPLAY / "shim.c"),
        "-lc",
    ])

    # 2) patched libusb (TERMUX_USB_FD inherited-fd support) for glibc
    usbfs_tmp = STAGE / "linux_usbfs_glibc.c"
    usbfs_text = (LIBUSB_SRC / "libusb/os/linux_usbfs.c").read_text(encoding="utf-8")
    if "TERMUX_USB_FD" not in usbfs_text:
        raise SystemExit("android-usb libusb source is not Termux-patched")
    # glibc rejects direct <bits/fcntl.h>; this include only exists for bionic.
    usbfs_text = usbfs_text.replace("#include <bits/fcntl.h>\n", "")
    # Our glibc binary is not built with __ANDROID__/libudev, but it still runs
    # inside an Android app where /dev/bus/usb cannot be opened directly.  Make
    # find_usbfs_path() assume /dev/bus/usb like it already does for bionic;
    # actual access then goes through TERMUX_USB_FD.
    marker = "#if defined(HAVE_LIBUDEV) || defined(__ANDROID__)"
    idx = usbfs_text.find(marker)
    if idx < 0:
        raise SystemExit("cannot find usbfs Android fallback in libusb source")
    end = usbfs_text.find("#endif", idx)
    usbfs_text = usbfs_text[:idx] + "\treturn USB_DEVTMPFS_PATH;" + usbfs_text[end + len("#endif"):]
    usbfs_tmp.write_text(usbfs_text, encoding="utf-8")
    sources = [
        "libusb/core.c", "libusb/descriptor.c", "libusb/hotplug.c", "libusb/io.c",
        "libusb/strerror.c", "libusb/sync.c", "libusb/os/events_posix.c",
        "libusb/os/threads_posix.c", "libusb/os/linux_netlink.c",
    ]
    compat_inc = STAGE / "compat"
    (compat_inc / "android").mkdir(parents=True, exist_ok=True)
    (compat_inc / "android" / "log.h").write_text(
        "/* stub for libusb core.c when built with -D__ANDROID__ */\n", encoding="utf-8"
    )
    libusb_args = base_flags() + [
        # Defined only for the glibc build of the Android USB backend: makes
        # libusb skip netlink hotplug (blocked by app SELinux) and assume
        # /dev/bus/usb; real access still goes through TERMUX_USB_FD.
        "-shared", "-fPIC", "-D_GNU_SOURCE", "-D__ANDROID__=1",
        f"-I{compat_inc}",
        "-Wl,-soname,libusb-1.0.so.0",
        f"-I{NATIVE_INC}", f"-I{LIBUSB_SRC / 'libusb'}",
        f"-I{LIBUSB_SRC / 'libusb/os'}", f"-I{LIBUSB_SRC}",
        "-o", str(STAGE / "libsdrusb_glibc.so"),
    ]
    libusb_args += [str(LIBUSB_SRC / s) for s in sources] + [str(usbfs_tmp)]
    libusb_args += ["-lc", "-lpthread", "-ldl", "-lrt"]
    run(libusb_args)

    # 3) SDRplay bridge helper (glibc executable, packaged with .so suffix)
    helper = STAGE / "libsdrplay_bridge_glibc.so"
    run(base_flags() + [
        "-nostartfiles",
        "-I", str(API_VENDOR / "inc"),
        "-I", str(SDRPLAY),
        "-L", str(API_VENDOR),
        "-o", str(helper),
        str(GLIBC_LIBDIR / "crt1.o"),
        str(GLIBC_LIBDIR / "crti.o"),
        str(SDRPLAY / "bridge.c"),
        str(GLIBC_LIBDIR / "crtn.o"),
        "-l:libsdrplay_api.so.3.15", "-lc", "-lm", "-lpthread", "-lrt", "-ldl",
    ])

    # 4) runtime files copied from vendor under APK-friendly names
    copies = {
        "libsdrplay_api_3.so": API_VENDOR / "libsdrplay_api.so.3.15",
        "libsdrplay_apiService.so": API_VENDOR / "sdrplay_apiService",
        "libld_glibc.so": GLIBC_VENDOR / "ld-linux-aarch64.so.1",
        "libc_glibc.so": GLIBC_VENDOR / "libc.so.6",
        "libm_glibc.so": GLIBC_VENDOR / "libm.so.6",
        "libdl_glibc.so": GLIBC_VENDOR / "libdl.so.2",
        "libgcc_s_glibc.so": GLIBC_VENDOR / "libgcc_s.so.1",
        "libpthread_glibc.so": GLIBC_VENDOR / "libpthread.so.0",
        "librt_glibc.so": GLIBC_VENDOR / "librt.so.1",
        "libstdcpp_glibc.so": GLIBC_VENDOR / "libstdc++.so.6.0.30",
    }
    for name, src in copies.items():
        if not src.is_file():
            raise SystemExit(f"missing vendor file {src}")
        if name == "libc_glibc.so":
            (STAGE / name).write_bytes(patch_glibc_for_android(src.read_bytes()))
        elif name == "libld_glibc.so":
            (STAGE / name).write_bytes(patch_ld_for_android(src.read_bytes()))
        else:
            shutil.copy2(src, STAGE / name)

    # 5) publish into jniLibs
    JNI_OUT.mkdir(parents=True, exist_ok=True)
    publish = [
        "libsdrshim.so", "libsdrusb_glibc.so", "libsdrplay_bridge_glibc.so",
        *copies.keys(),
    ]
    for name in publish:
        shutil.copy2(STAGE / name, JNI_OUT / name)
        print(f"  {name:32s} {os.path.getsize(JNI_OUT / name):>9,d} bytes")
    print("SDRplay bridge assets copied to", JNI_OUT)


if __name__ == "__main__":
    build()
