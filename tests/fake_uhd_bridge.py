# SPDX-License-Identifier: GPL-3.0-or-later
"""Test double for native/uhd-bridge/sdrscan-uhd-bridge (no UHD required)."""
from __future__ import annotations

import argparse
import math
import os
import select
import socket
import struct
import sys
import time

HEADER = struct.Struct("<4sIII")


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--serial", default="")
    ap.add_argument("--args", default="")
    ap.add_argument("--antenna", default="")
    ap.add_argument("--rate", type=float, default=8_000_000.0)
    ap.add_argument("--freq", type=float, default=100_000_000.0)
    ap.add_argument("--gain", type=float, default=40.0)
    ap.add_argument("--bandwidth", type=float, default=0.0)
    return ap.parse_args()


def listen() -> tuple[socket.socket, int]:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("127.0.0.1", 0))
    s.listen(1)
    return s, int(s.getsockname()[1])


def main() -> int:
    opt = parse_args()
    if opt.list:
        if os.environ.get("FAKE_UHD_NO_DEVICES") == "1":
            return 0
        print("FAKE123456\tB200mini\tB200mini")
        return 0

    ctrl_l, ctrl_port = listen()
    data_l, data_port = listen()
    print(f"READY {ctrl_port} {data_port}", flush=True)
    ctrl_l.settimeout(5)
    ctrl, _ = ctrl_l.accept()
    data_l.settimeout(5)
    data, _ = data_l.accept()
    ctrl_l.close()
    data_l.close()

    rate = opt.rate
    freq = opt.freq
    gain = opt.gain
    antenna = opt.antenna or "RX2"
    serial = opt.serial or "FAKE123456"
    product = "B200mini"
    ctrl.sendall(
        f"OK connected rate={rate:.3f} freq={freq:.3f} gain={gain:.3f} "
        f"antenna={antenna} serial={serial} product={product}\n".encode()
    )

    buf = bytearray()
    seq = 0
    phase = 0.0
    next_frame = time.monotonic()
    try:
        while True:
            r, _, _ = select.select([ctrl], [], [], 0.0)
            if r:
                chunk = ctrl.recv(4096)
                if not chunk:
                    break
                buf.extend(chunk)
                while b"\n" in buf:
                    raw, _, rest = bytes(buf).partition(b"\n")
                    buf = bytearray(rest)
                    line = raw.decode("utf-8", "replace").strip()
                    if not line:
                        continue
                    cmd, _, arg = line.partition(" ")
                    cmd = cmd.upper()
                    if cmd == "PING":
                        reply = "OK pong"
                    elif cmd == "STATE":
                        reply = f"OK rate={rate:.3f} freq={freq:.3f} gain={gain:.3f} antenna={antenna}"
                    elif cmd == "TUNE":
                        freq = float(arg)
                        reply = f"OK {freq:.3f}"
                    elif cmd == "RATE":
                        rate = float(arg)
                        reply = f"OK {rate:.3f}"
                    elif cmd == "GAIN":
                        gain = float(arg)
                        reply = f"OK {gain:.3f}"
                    elif cmd == "ANTENNA":
                        if arg not in ("TX/RX", "RX2"):
                            reply = "ERR invalid antenna"
                        else:
                            antenna = arg
                            reply = f"OK {antenna}"
                    elif cmd == "QUIT":
                        ctrl.sendall(b"OK bye\n")
                        return 0
                    else:
                        reply = f"ERR unknown command {cmd}"
                    ctrl.sendall((reply + "\n").encode())

            now = time.monotonic()
            if now < next_frame:
                time.sleep(min(0.005, next_frame - now))
                continue
            next_frame = max(next_frame + 0.02, now)
            samples = max(1024, int(rate * 0.016))
            # 1 kHz-ish complex test tone derived from phase increment.
            step = 2.0 * math.pi * 25_000.0 / max(rate, 1.0)
            vals = []
            scale = 12000.0
            for _ in range(samples):
                vals.append(int(scale * math.cos(phase)))
                vals.append(int(scale * math.sin(phase)))
                phase += step
            payload = struct.pack(f"<{len(vals)}h", *vals)
            flags = 0
            if os.environ.get("FAKE_UHD_OVERFLOW") == "1" and seq == 2:
                flags = 1
            data.sendall(HEADER.pack(b"UHDB", samples, flags, seq) + payload)
            seq += 1
    except (BrokenPipeError, ConnectionResetError, OSError):
        pass
    finally:
        for s in (data, ctrl):
            try:
                s.close()
            except OSError:
                pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
