# SPDX-License-Identifier: GPL-3.0-or-later
import json
import time
import urllib.request

BASE = "http://127.0.0.1:47391"


def api(path, data=None):
    url = BASE + path
    if data is None:
        return json.load(urllib.request.urlopen(url, timeout=8))
    req = urllib.request.Request(
        url, data=json.dumps(data).encode(), method="POST",
        headers={"Content-Type": "application/json"},
    )
    return json.load(urllib.request.urlopen(req, timeout=8))


backup = api("/api/profile")
with open(r"D:\sdrscan\dist\profile-backup.json", "w", encoding="utf-8") as fh:
    json.dump(backup, fh, ensure_ascii=False, indent=2)
print("backup:", backup.get("name"), len(backup.get("entries", [])))

before = {row["id"] for row in api("/api/recordings")}

test = {
    "name": "duration-test",
    "entries": [
        {"kind": "freq", "freq": 88_012_500, "mode": "wfm", "name": "dur6"}
    ],
    "squelch_db": 6.0,
    "min_signal_ms": 250,
    "hang_ms": 600,
    "settle_ms": 40,
    "measure_ms": 120,
    "max_record_seconds": 6,
}
api("/api/profile", test)
print("test profile applied, waiting 14 s")
time.sleep(14)

rows = api("/api/recordings")
new = [row for row in rows if row["id"] not in before]
for row in new:
    print(" ", row["name"], row["freq"], row["mode"], row["duration_ms"], "ms")

api("/api/profile", backup)
print("profile restored:", backup.get("name"))
