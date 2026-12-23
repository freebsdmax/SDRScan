# SPDX-License-Identifier: GPL-3.0-or-later
from pathlib import Path

path = Path(r"D:\sdrscan\android-usb\src\libusb-1.0.27\libusb\os\linux_usbfs.c")
text = path.read_text(encoding="utf-8")

if "TERMUX_USB_FD" in text:
    print("already patched")
    raise SystemExit(0)


def sub(old: str, new: str) -> None:
    global text
    assert text.count(old) == 1, (text.count(old), old[:60])
    text = text.replace(old, new, 1)


sub("#include <alloca.h>\n", "#include <alloca.h>\n#include <bits/fcntl.h>\n")
sub(
    '#define USB_DEVTMPFS_PATH\t"/dev/bus/usb"\n',
    '#define USB_DEVTMPFS_PATH\t"/dev/bus/usb"\n#define TERMUX_USB_ENV\t\t"TERMUX_USB_FD"\n',
)
sub(
    "static int linux_default_scan_devices(struct libusb_context *ctx);\n#endif\n",
    "static int linux_default_scan_devices(struct libusb_context *ctx);\n#endif\n\nstatic int linux_termux_scan_devices(struct libusb_context *ctx);\n",
)
sub(
    "\tint active_config; /* cache val for !sysfs_available  */\n",
    "\tint active_config; /* cache val for !sysfs_available  */\n\tint termux_fd;\n",
)
sub(
    "\tchar path[24];\n\tint fd;\n\n\tif (usbdev_names)\n",
    "\tchar path[24];\n\tint fd;\n\n"
    "\tstruct linux_device_priv *priv = usbi_get_device_priv(dev);\n\n"
    "\tif ((fd = priv->termux_fd) != -1) {\n"
    "\t\t/* The returned fd (from this function) might gets closed at some\n"
    "\t\t * point in the future when the user close the handle\n"
    "\t\t * Avoid touching the fd given by Android since we might want to close\n"
    "\t\t * and reopen the device again */\n"
    "\t\tif ((fd = dup(priv->termux_fd)) == -1) {\n"
    '\t\t\tusbi_err(ctx, "unable to duplicate termux usb fd: %s", strerror(errno));\n'
    "\t\t\treturn LIBUSB_ERROR_IO;\n"
    "\t\t}\n"
    "\t\t/* Android gives fd with O_RDWR by default, and changing the mode\n"
    "\t\t * of an fd is not possible at the moment */\n"
    '\t\tusbi_info(ctx, "setting fd mode for termux supplied usb device is unsupported, the fd will have mode O_RDWR instead");\n'
    "\n"
    "\t\treturn fd;\n"
    "\t}\n"
    "\n\tif (usbdev_names)\n",
)
sub(
    "\tusbi_mutex_static_lock(&linux_hotplug_lock);\n\n#if defined(HAVE_LIBUDEV)\n"
    "\tret = linux_udev_scan_devices(ctx);\n#else\n\tret = linux_default_scan_devices(ctx);\n#endif\n\n"
    "\tusbi_mutex_static_unlock(&linux_hotplug_lock);\n",
    "\tusbi_mutex_static_lock(&linux_hotplug_lock);\n\n"
    "\tif (getenv(TERMUX_USB_ENV)) {\n"
    "\t\tret = linux_termux_scan_devices(ctx);\n"
    "\t\tgoto out;\n"
    "\t}\n\n"
    "#if defined(HAVE_LIBUDEV)\n"
    "\tret = linux_udev_scan_devices(ctx);\n#else\n\tret = linux_default_scan_devices(ctx);\n#endif\n\n"
    "out:\n"
    "\tusbi_mutex_static_unlock(&linux_hotplug_lock);\n",
)
sub(
    "\tint fd, speed, r;\n\tssize_t nb;\n\n\tdev->bus_number = busnum;\n",
    "\tint fd, speed, r;\n\tssize_t nb;\n\n\tpriv->termux_fd = -1;\n\n\tdev->bus_number = busnum;\n",
)
sub(
    "#endif\n\nstatic int initialize_handle(struct libusb_device_handle *handle, int fd)\n",
    """#endif

static int linux_termux_get_devinfo(int fd, uint8_t *busnum, uint8_t *devaddr)
{
\tchar proc_path[PATH_MAX], usbfs_path[PATH_MAX];

\tsnprintf(proc_path, PATH_MAX, "/proc/self/fd/%u", fd);
\tif (readlink(proc_path, usbfs_path, PATH_MAX) < 0 ||
\t\tstrncmp("/dev/bus/usb/", usbfs_path, 12)) {
\t\treturn LIBUSB_ERROR_IO;
\t}

\tif (sscanf(usbfs_path, "/dev/bus/usb/%hhu/%hhu", busnum, devaddr) != 2)
\t\treturn LIBUSB_ERROR_IO;

\treturn LIBUSB_SUCCESS;
}

static int linux_termux_scan_devices(struct libusb_context *ctx)
{
\tstruct libusb_device *dev;
\tstruct linux_device_priv *priv;
\tuint8_t busnum, devaddr;
\tunsigned long session_id;
\tchar *envval, *envval_end;
\tint fd, r;

\tenvval = getenv(TERMUX_USB_ENV);

\tassert(envval);

\terrno = 0;
\tfd = strtol(envval, &envval_end, 10);
\tif (*envval == '\\0' || *envval_end != '\\0' || errno || fd < 0) {
\t\tusbi_err(ctx, "invalid usb fd in TERMUX_USB_FD");
\t\treturn LIBUSB_ERROR_NO_DEVICE;
\t}

\tr = linux_termux_get_devinfo(fd, &busnum, &devaddr);
\tif (r < 0) {
\t\tusbi_err(ctx, "unable to get device info from fd %d", fd);
\t\treturn r;
\t}

\tsession_id = busnum << 8 | devaddr;
\tusbi_dbg(ctx, "allocating new device for %u/%u (session %lu)",
\t\t busnum, devaddr, session_id);
\tdev = usbi_alloc_device(ctx, session_id);
\tif (!dev)
\t\treturn LIBUSB_ERROR_NO_MEM;

\tr = initialize_device(dev, busnum, devaddr, NULL, fd);
\tif (r < 0)
\t\tgoto out;
\tr = usbi_sanitize_device(dev);
\tif (r < 0)
\t\tgoto out;

\tpriv = usbi_get_device_priv(dev);
\tpriv->termux_fd = fd;

out:
\tif (r < 0)
\t\tlibusb_unref_device(dev);
\telse
\t\tusbi_connect_device(dev);

\treturn r;
}

static int initialize_handle(struct libusb_device_handle *handle, int fd)
""",
)

path.write_text(text, encoding="utf-8")
print("patched", path)
