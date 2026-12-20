# SDR Scan server - Linux

## Install the SDR tools and Python dependencies

```bash
sudo apt install rtl-sdr python3-venv python3-pip
cd /path/to/sdrscan/server/linux
chmod +x install.sh run.sh run-mock.sh run-rtl.sh run-sdrplay.sh
./install.sh
```

SDRplay RSP receivers are supported through the native SDRplay API 3.x
(`libsdrplay_api.so`); install the official SDRplay API Linux package. The
automatic `auto` mode discovers both RTL-SDR and SDRplay receivers.

## Run with real SDR hardware (automatic, default)

```bash
./run.sh
```

`run.sh` uses the default `"backend": "auto"`: it starts one local `rtl_tcp`
per detected RTL-SDR (`-d 0`, `-d 1`, …, free local ports starting at
`rtl_tcp_port`) and opens every SDRplay RSP through the API. Two or more
receivers are combined into one wider stitched panorama (RTL-SDR slices use
90 % of the sample rate, SDRplay 92 %; slices overlap and are level-aligned).
One receiver handles VFO/audio/scanning/recording while all receivers feed the
spectrum and waterfall. If no hardware can be opened the server falls back to
the mock generator. Set `SDRSCAN_AUTO_RTL=0` to skip RTL-SDR auto-start (for
example SDRplay-only).

## Explicit single-receiver modes (optional)

RTL-SDR through an external `rtl_tcp`:

```bash
rtl_tcp -a 127.0.0.1 -p 1234 &
./run-rtl.sh
```

Or point at `rtl_tcp` on another machine:

```bash
SDRSCAN_BACKEND=rtltcp SDRSCAN_RTL_TCP_HOST=192.168.1.50 ./run-rtl.sh
```

SDRplay RSP only: `./run-sdrplay.sh`.

## Run with the demo generator

```bash
./run-mock.sh
```

Open the native Linux client or enter the printed LAN IP and port (default
`47391`) in any client.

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
