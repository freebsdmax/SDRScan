# SPDX-License-Identifier: GPL-3.0-or-later
"""System/process monitor tests (standalone script, no pytest).

Run with:
    server\\windows\\.venv\\Scripts\\python.exe -X utf8 tests\\test_sysmon.py
"""
from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "core"))

from app import sysmon  # noqa: E402
from app.main import TrafficCounterMiddleware, app, system_stats  # noqa: E402

HOST_KEYS = {
    "ts", "hostname", "os", "cpu_count", "cpu_percent", "mem_total", "mem_used",
    "mem_percent", "net_rx_mbps", "net_tx_mbps", "disk_read_mbps", "disk_write_mbps",
    "processes",
}
PROC_KEYS = {
    "pid", "name", "cpu_percent", "mem_bytes", "mem_percent", "disk_read_mbps",
    "disk_write_mbps", "net_rx_mbps", "net_tx_mbps",
}


def _is_num(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value == value


def _validate(snap: dict) -> dict[int, dict]:
    assert isinstance(snap, dict), type(snap)
    missing = HOST_KEYS - set(snap)
    assert not missing, f"missing host keys: {missing}"
    assert isinstance(snap["ts"], int) and snap["ts"] > 1_500_000_000_000, snap["ts"]
    assert isinstance(snap["hostname"], str) and snap["hostname"], snap["hostname"]
    assert snap["os"] in ("windows", "linux", "android"), snap["os"]
    assert isinstance(snap["cpu_count"], int) and snap["cpu_count"] >= 1, snap["cpu_count"]
    for key in ("cpu_percent", "mem_percent"):
        assert _is_num(snap[key]) and 0.0 <= snap[key] <= 100.0, (key, snap[key])
    assert isinstance(snap["mem_total"], int) and snap["mem_total"] > 0, snap["mem_total"]
    assert isinstance(snap["mem_used"], int), type(snap["mem_used"])
    assert 0 <= snap["mem_used"] <= snap["mem_total"], snap["mem_used"]
    for key in ("net_rx_mbps", "net_tx_mbps", "disk_read_mbps", "disk_write_mbps"):
        assert _is_num(snap[key]) and snap[key] >= 0.0, (key, snap[key])

    procs = snap["processes"]
    assert isinstance(procs, list) and procs, "processes must be a non-empty list"
    by_pid: dict[int, dict] = {}
    for proc in procs:
        missing = PROC_KEYS - set(proc)
        assert not missing, f"missing process keys: {missing} in {proc}"
        assert isinstance(proc["pid"], int) and proc["pid"] > 0, proc["pid"]
        assert isinstance(proc["name"], str) and proc["name"], proc["name"]
        assert _is_num(proc["cpu_percent"]) and 0.0 <= proc["cpu_percent"] <= 100.0, proc
        assert isinstance(proc["mem_bytes"], int) and proc["mem_bytes"] >= 0, proc
        assert _is_num(proc["mem_percent"]) and 0.0 <= proc["mem_percent"] <= 100.0, proc
        assert _is_num(proc["disk_read_mbps"]) and proc["disk_read_mbps"] >= 0.0, proc
        assert _is_num(proc["disk_write_mbps"]) and proc["disk_write_mbps"] >= 0.0, proc
        for key in ("net_rx_mbps", "net_tx_mbps"):
            assert proc[key] is None or (_is_num(proc[key]) and proc[key] >= 0.0), (key, proc)
        assert proc["pid"] not in by_pid, f"duplicate pid {proc['pid']}"
        by_pid[proc["pid"]] = proc
    return by_pid


def test_traffic_counters() -> None:
    rx0, tx0 = sysmon.traffic_totals()
    sysmon.add_rx(1234)
    sysmon.add_tx(5678)
    rx1, tx1 = sysmon.traffic_totals()
    assert rx1 - rx0 == 1234, (rx0, rx1)
    assert tx1 - tx0 == 5678, (tx0, tx1)
    sysmon.add_rx(0)
    sysmon.add_rx(-10)
    sysmon.add_tx(0)
    assert sysmon.traffic_totals() == (rx1, tx1)


def test_asgi_middleware() -> None:
    async def run_http() -> None:
        chunks = [b"abc", b"defgh"]
        sent: list[dict] = []

        async def receive():
            if chunks:
                body = chunks.pop(0)
                return {"type": "http.request", "body": body, "more_body": bool(chunks)}
            return {"type": "http.disconnect"}

        async def send(message):
            sent.append(message)

        async def inner(scope, receive, send):
            while True:
                message = await receive()
                if message["type"] != "http.request" or not message.get("more_body"):
                    break
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"x" * 100})
            await send({"type": "http.response.body", "body": b"y" * 50, "more_body": False})

        before_rx, before_tx = sysmon.traffic_totals()
        await TrafficCounterMiddleware(inner)(
            {"type": "http", "method": "POST", "path": "/echo", "headers": [], "query_string": b""},
            receive,
            send,
        )
        after_rx, after_tx = sysmon.traffic_totals()
        assert after_rx - before_rx == 8, (before_rx, after_rx)
        assert after_tx - before_tx == 150, (before_tx, after_tx)
        assert [m["type"] for m in sent] == [
            "http.response.start", "http.response.body", "http.response.body",
        ]

    async def run_ws() -> None:
        incoming = [
            {"type": "websocket.connect"},
            {"type": "websocket.receive", "text": "hello"},
            {"type": "websocket.receive", "bytes": b"\x00\x01\x02\x03"},
            {"type": "websocket.receive", "text": "привет"},  # 12 UTF-8 bytes
            {"type": "websocket.disconnect", "code": 1000},
        ]
        sent: list[dict] = []

        async def receive():
            return incoming.pop(0)

        async def send(message):
            sent.append(message)

        async def inner(scope, receive, send):
            await send({"type": "websocket.accept"})
            for _ in range(4):
                await receive()
            await send({"type": "websocket.send", "text": "world"})
            await send({"type": "websocket.send", "bytes": b"12345"})

        before_rx, before_tx = sysmon.traffic_totals()
        await TrafficCounterMiddleware(inner)(
            {"type": "websocket", "path": "/ws", "headers": [], "query_string": b""},
            receive,
            send,
        )
        after_rx, after_tx = sysmon.traffic_totals()
        assert after_rx - before_rx == 5 + 4 + len("привет".encode("utf-8")), (before_rx, after_rx)
        assert after_tx - before_tx == 5 + 5, (before_tx, after_tx)
        assert sent[0]["type"] == "websocket.accept"
        assert sent[1] == {"type": "websocket.send", "text": "world"}
        assert sent[2] == {"type": "websocket.send", "bytes": b"12345"}

    asyncio.run(run_http())
    asyncio.run(run_ws())


def test_snapshot_structure_and_traffic() -> None:
    own_pid = os.getpid()
    sysmon.reset()

    started = time.monotonic()
    first = sysmon.snapshot()
    warmup = time.monotonic() - started
    assert warmup >= 0.15, f"first snapshot should warm up (~0.2 s), took {warmup:.3f}s"
    by_pid = _validate(first)
    assert own_pid in by_pid, "own pid missing from process list"
    own = by_pid[own_pid]
    assert own["mem_bytes"] > 0, own
    assert _is_num(own["net_rx_mbps"]) and own["net_rx_mbps"] >= 0.0, own
    assert _is_num(own["net_tx_mbps"]) and own["net_tx_mbps"] >= 0.0, own
    for pid, proc in by_pid.items():
        if pid != own_pid:
            assert proc["net_rx_mbps"] is None and proc["net_tx_mbps"] is None, proc

    # Own-process traffic counters show up as positive rates on the next delta.
    sysmon.add_rx(1_000_000)
    sysmon.add_tx(2_000_000)
    time.sleep(0.05)
    started = time.monotonic()
    second = sysmon.snapshot()
    delta_time = time.monotonic() - started
    assert delta_time < 0.15, f"second snapshot should not warm up again ({delta_time:.3f}s)"
    by_pid2 = _validate(second)
    assert second["ts"] >= first["ts"]
    assert own_pid in by_pid2
    assert by_pid2[own_pid]["net_rx_mbps"] > 0.0, by_pid2[own_pid]
    assert by_pid2[own_pid]["net_tx_mbps"] > 0.0, by_pid2[own_pid]
    assert by_pid2[own_pid]["mem_bytes"] > 0
    for pid, proc in by_pid2.items():
        if pid != own_pid:
            assert proc["net_rx_mbps"] is None and proc["net_tx_mbps"] is None, proc


def test_route_and_endpoint() -> None:
    paths = {getattr(route, "path", None) for route in app.routes}
    assert "/api/system" in paths, sorted(p for p in paths if p)
    result = asyncio.run(system_stats())
    by_pid = _validate(result)
    assert os.getpid() in by_pid
    print(f"  host: os={result['os']} cpu={result['cpu_percent']}% "
          f"mem={result['mem_percent']}% ({result['mem_used']}/{result['mem_total']}) "
          f"procs={len(result['processes'])}")


def main() -> None:
    test_traffic_counters()
    print("OK traffic counters")
    test_asgi_middleware()
    print("OK ASGI middleware (HTTP bodies + WS text/bytes frames)")
    test_snapshot_structure_and_traffic()
    print("OK sysmon snapshot structure, own pid and per-process traffic")
    test_route_and_endpoint()
    print("OK route /api/system endpoint")
    print("OK test_sysmon")


if __name__ == "__main__":
    main()
