# SPDX-License-Identifier: GPL-3.0-or-later
import os
import sqlite3

path = os.path.expandvars(r"%LOCALAPPDATA%\SdrScan\data\sdrscan.sqlite3")
print("db:", path, os.path.getsize(path))
con = sqlite3.connect(path)
tables = [row[0] for row in con.execute(
    "select name from sqlite_master where type='table'")]
print("tables:", tables)
for table in tables:
    try:
        count = con.execute(f'select count(*) from "{table}"').fetchone()[0]
        print(f"{table}: {count}")
    except Exception as exc:  # noqa: BLE001
        print(table, "error:", exc)
con.close()
