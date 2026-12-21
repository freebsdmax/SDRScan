# Bundled glibc runtime for the Android SDRplay bridge (arm64)

These files are taken unmodified (except the two small binary patches applied at
build time by `tools/build_sdrplay_android.py`) from the Ubuntu 22.04.5 arm64
base rootfs:

- https://cdimage.ubuntu.com/ubuntu-base/releases/22.04/release/ubuntu-base-22.04.5-base-arm64.tar.gz

Included runtime files:

- `ld-linux-aarch64.so.1` — glibc 2.35 dynamic loader
- `libc.so.6`, `libm.so.6`, `libdl.so.2`, `libpthread.so.0`, `librt.so.1`,
  `libgcc_s.so.1`, `libstdc++.so.6.0.30` (GCC 12 runtime)
- `sdrplay_linux_api_arm64/` — SDRplay API 3.15 Linux arm64 release files
  (`libsdrplay_api.so.3.15`, `sdrplay_apiService`, public headers and the
  SDRplay EULA).  The API is proprietary; its use is governed by
  `LICENSE-sdrplay.txt`, which also restricts redistribution.

## Android app-seccomp patches (applied to the copies in `build/`)

Android's `untrusted_app` seccomp policy delivers `SIGSYS` to app processes that
invoke certain syscalls.  The inherited filter cannot be removed by the app, so
the bundled glibc is patched in the build output only (the originals here stay
unmodified):

- `ld-linux-aarch64.so.1` at offset `0x120fc`: `svc #0` (set_robust_list) → `nop`
- `libc.so.6` at offset `0x7d410`: `svc #0` (set_robust_list in early init) → `nop`
- `libc.so.6` at offset `0xb6fb8`: `svc #0` (set_robust_list in `_Fork`) → `nop`
- `libc.so.6` at offset `0xd80d4`: `faccessat2` syscall number 439 → 48
  (legacy `faccessat`, allowed by bionic/app seccomp)

`rseq` (syscall 293) is not patched: it is disabled through the standard glibc
tunable `GLIBC_TUNABLES=glibc.pthread.rseq=0` set by the JNI launcher.

libusb (`libsdrusb_glibc.so`) is built from the LGPL-2.1 source already present
in `android-usb/src/libusb-1.0.27` (patched with `TERMUX_USB_FD` support); its
source is available in this repository.
