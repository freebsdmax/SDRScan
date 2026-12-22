# SDR Scan server - Android (Termux)

Android is supported as a **best-effort** server host. It works, but the PC
or a Raspberry Pi is the recommended place for the server. Typical limits:
battery/thermal throttling, USB OTG power, and aggressive Android background
killing.

## 1. Install Termux

Install Termux from F-Droid (the Play Store build is outdated and broken for
this use case).

## 2. Install the server

```bash
cd /sdcard/sdrscan/server/android      # or wherever you copied the project
chmod +x *.sh
./install-termux.sh
```

## 3. Keep it alive

```bash
termux-wake-lock
```

Also open Android Settings -> Apps -> Termux -> Battery -> "Unrestricted".
Some vendors (Xiaomi, Samsung) need an extra "Autostart" permission.

## 4. Run the demo

```bash
./run-mock.sh
```

Open the native client on another device and enter the phone IP and the port
from `server/config.json` (default `47391`).

## 5. Connect a real RTL-SDR dongle

Termux ships a patched libusb that can hand USB devices to native programs:

```bash
termux-usb -l                       # list USB devices
termux-usb -r -e rtl_tcp            # grant access and start rtl_tcp
```

In another Termux session:

```bash
SDRSCAN_BACKEND=rtltcp ./run.sh
```

Notes:

- Use a USB-C OTG adapter. Bus-powered dongles may brown out on phones -
  an OTG Y-cable with external power is more reliable.
- If `termux-usb` reports "permission denied", re-run it and confirm the
  Android USB permission dialog.
- Only one process can own the dongle at a time.

## 5b. RigExpert Fobos SDR (Termux, experimental)

Install the libusb package and start the server under `termux-usb` so the
patched libusb receives the USB file descriptor:

```bash
pkg install libusb
./run-fobos.sh                       # run under termux-usb -r -e ./run-fobos.sh <device>
```

The shared Python core implements the Fobos agile protocol directly (USB
`16d0:132e`, rev 2.x/3.x/4.x); the native Android app does not yet open Fobos
through its Kotlin USB layer, so on phones use Termux for this receiver for
now.

## 6. Autostart (optional)

Termux:Boot (F-Droid) can run a script at boot. Put this in
`~/.termux/boot/sdrscan.sh`:

```bash
#!/data/data/com.termux/files/usr/bin/sh
termux-wake-lock
cd /sdcard/sdrscan/server/android
exec ./run.sh
```

## Limitations

- No systemd; use Termux:Boot or a `nohup` loop.
- Android may kill background processes even with a wake lock on some ROMs.
- Storage: recordings go to the project `data/` folder - keep an eye on free
  space, lower `SDRSCAN_RETENTION_HOURS` if needed.
