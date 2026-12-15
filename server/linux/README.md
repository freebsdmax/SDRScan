# SDR Scan server - Linux

## Install the SDR tools and Python dependencies

```bash
sudo apt install rtl-sdr python3-venv python3-pip
cd /path/to/sdrscan/server/linux
chmod +x install.sh run.sh run-mock.sh run-rtl.sh
./install.sh
```

For SDRplay/Airspy instead of an RTL dongle, install the matching driver and
SoapySDR - the `rtltcp` backend expects an `rtl_tcp`-compatible server, which
is the simplest common denominator.

## Run with the demo generator

```bash
./run-mock.sh
```

Open the native Linux client or enter the printed LAN IP and port (default
`47391`) in any client.

## Run with a real RTL-SDR

One command, with rtl_tcp in the same shell:

```bash
rtl_tcp -a 127.0.0.1 -p 1234 &
./run-rtl.sh
```

Or point at rtl_tcp on another machine:

```bash
SDRSCAN_RTL_TCP_HOST=192.168.1.50 ./run-rtl.sh
```

## Configure locally

```bash
./configure.sh
```

Edits `server/config.json` (host, port, backend, rtl_tcp, retention).
Restart the service afterwards.

## Run as a service

Copy `sdrscan.service` to `/etc/systemd/system/`, adjust `User` and the paths,
then:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now sdrscan
journalctl -u sdrscan -f
```

## udev permissions (optional)

If `rtl_tcp` needs root to access the dongle, add the udev rule from the
rtl-sdr package and add your user to the `plugdev` group.

## Notes

- The server keeps scanning and recording without clients (shadow mode).
- Recordings older than `SDRSCAN_RETENTION_HOURS` (default 72) are purged.
- Data lives in `D:\sdrscan\data` (or `SDRSCAN_DATA`).
