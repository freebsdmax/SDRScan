# SPDX-License-Identifier: GPL-3.0-or-later
"""ProScan frequency list import/export (Python port of shared/ProScanList.cs).

Understood layout (CSV and HTML "export list" produced by ProScan):

    Channel Name,Avoid,Frequency
    "MP Marina 02.12.26","Off","112.300000"

Both the Linux GTK client and the Linux GTK server window use this module.
"""
from __future__ import annotations

import html as _html
import os
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable, Mapping

MAX_EXPORT_CHANNELS = 10_000

IMPORT_FILTER = "ProScan (*.csv;*.html;*.htm)|*.csv;*.html;*.htm"
EXPORT_FILTER = "ProScan CSV (*.csv)|*.csv|ProScan HTML (*.html)|*.html"


@dataclass
class ProScanChannel:
    name: str = ""
    frequency_hz: int = 0
    avoid: bool = False


def _read_text(path: str | Path) -> str:
    data = Path(path).read_bytes()
    for encoding in ("utf-8-sig", "utf-16", "cp1251", "latin-1"):
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, UnicodeError):
            continue
    return data.decode("utf-8", "replace")


def import_channels(source: str | Path) -> list[ProScanChannel]:
    """Import ProScan channels from a CSV/HTML file (or from raw text)."""
    if isinstance(source, Path):
        path: Path | None = source
        text = _read_text(path)
        name = path.name.lower()
    elif (
        isinstance(source, str)
        and "\n" not in source
        and len(source) < 4096
        and os.path.isfile(source)
    ):
        path = Path(source)
        text = _read_text(path)
        name = path.name.lower()
    else:
        text = str(source)
        name = ""

    is_html = name.endswith((".html", ".htm")) or text.lstrip().startswith("<")
    channels = _parse_html(text) if is_html else _parse_csv(text)
    if not channels and is_html:
        channels = _parse_csv(_strip_tags(text))
    if not channels:
        raise ValueError(
            "У файлі не знайдено таблиці з колонками <Channel Name> і <Frequency>."
        )
    return channels


def _strip_tags(text: str) -> str:
    return _html.unescape(re.sub(r"<[^>]+>", " ", text))


def _html_cells(row: str) -> list[str]:
    cells: list[str] = []
    for match in re.finditer(r"<t[hd]\b[^>]*>(.*?)</t[hd]>", row, re.I | re.S):
        value = re.sub(r"<[^>]+>", " ", match.group(1))
        value = _html.unescape(value).replace("\u00a0", " ")
        cells.append(re.sub(r"\s+", " ", value).strip())
    return cells


def _parse_html(text: str) -> list[ProScanChannel]:
    rows = [m.group(0) for m in re.finditer(r"<tr\b.*?</tr>", text, re.I | re.S)]
    header_index = -1
    name_col = freq_col = avoid_col = -1
    for index, row in enumerate(rows):
        cells = [c for c in _html_cells(row) if c]
        name = _col_index(cells, ("Channel Name", "Name"))
        freq = _col_index(cells, ("Frequency", "Freq"))
        if name < 0 or freq < 0:
            continue
        header_index = index
        name_col = name
        freq_col = freq
        avoid_col = _col_index(cells, ("Avoid", "Lockout"))
        break
    if header_index < 0:
        return []

    result: list[ProScanChannel] = []
    for row in rows[header_index + 1:]:
        cells = [c for c in _html_cells(row) if c]
        if any(c.lower() == "channel name" for c in cells):
            break
        if len(cells) <= freq_col:
            continue
        hz = _parse_mhz(cells[freq_col])
        if hz is None:
            continue
        name = cells[name_col].strip() if 0 <= name_col < len(cells) else ""
        avoid = (
            avoid_col >= 0
            and avoid_col < len(cells)
            and cells[avoid_col].strip().lower() == "on"
        )
        result.append(ProScanChannel(name=name, frequency_hz=hz, avoid=avoid))
    return result


def _parse_csv(text: str) -> list[ProScanChannel]:
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    for header_index, header_line in enumerate(lines):
        if not header_line.strip():
            continue
        head = _split_csv(header_line)
        name_col = _col_index(head, ("Channel Name", "Name"))
        freq_col = _col_index(head, ("Frequency", "Freq"))
        if freq_col < 0:
            continue
        avoid_col = _col_index(head, ("Avoid", "Lockout"))
        result: list[ProScanChannel] = []
        for line in lines[header_index + 1:]:
            if not line.strip():
                break
            cells = _split_csv(line)
            if len(cells) <= freq_col:
                continue
            hz = _parse_mhz(cells[freq_col])
            if hz is None:
                continue
            name = cells[name_col].strip() if 0 <= name_col < len(cells) else ""
            avoid = (
                avoid_col >= 0
                and avoid_col < len(cells)
                and cells[avoid_col].strip().lower() == "on"
            )
            result.append(ProScanChannel(name=name, frequency_hz=hz, avoid=avoid))
        return result
    return []


def _split_csv(line: str) -> list[str]:
    fields: list[str] = []
    field: list[str] = []
    quoted = False
    i = 0
    while i < len(line):
        ch = line[i]
        if quoted:
            if ch == '"':
                if i + 1 < len(line) and line[i + 1] == '"':
                    field.append('"')
                    i += 1
                else:
                    quoted = False
            else:
                field.append(ch)
        elif ch == '"':
            quoted = True
        elif ch == ",":
            fields.append("".join(field))
            field = []
        else:
            field.append(ch)
        i += 1
    fields.append("".join(field))
    return fields


def _col_index(cells: Iterable[str], names: Iterable[str]) -> int:
    wanted = [n.lower() for n in names]
    for index, cell in enumerate(cells):
        if cell.strip().lower() in wanted:
            return index
    return -1


def _parse_mhz(text: str) -> int | None:
    clean = text.strip().replace(",", ".")
    clean = re.sub(r"(?i)\s*mhz\s*$", "", clean).strip()
    try:
        mhz = float(clean)
    except ValueError:
        return None
    if not (0.1 <= mhz <= 2000.0):
        return None
    hz = int(round(mhz * 1_000_000))
    return hz if 100_000 <= hz <= 2_000_000_000 else None


def _entry_get(entry, key, default=None):
    if isinstance(entry, Mapping):
        return entry.get(key, default)
    return getattr(entry, key, default)


def expand(entries: Iterable) -> tuple[list[ProScanChannel], int]:
    """Expand profile entries (single frequencies and ranges) into channels."""
    skipped = 0
    channels: list[ProScanChannel] = []
    for entry in entries:
        kind = str(_entry_get(entry, "kind", "freq") or "freq")
        enabled = bool(_entry_get(entry, "enabled", True))
        name = str(_entry_get(entry, "name") or "").strip()
        freq = _entry_get(entry, "freq")
        if kind == "freq" and freq:
            freq = int(freq)
            channels.append(
                ProScanChannel(
                    name=name or default_name(freq),
                    frequency_hz=freq,
                    avoid=not enabled,
                )
            )
            continue

        start = _entry_get(entry, "start")
        end = _entry_get(entry, "end")
        step = int(_entry_get(entry, "step", 12_500) or 0)
        if kind != "range" or start is None or end is None:
            skipped += 1
            continue
        start, end = int(start), int(end)
        if end <= start or step < 1000:
            skipped += 1
            continue
        count = (end - start) // step + 1
        if count <= 0 or len(channels) + count > MAX_EXPORT_CHANNELS:
            skipped += 1
            continue
        hz = start
        while hz <= end:
            label = f"{name} {format_mhz(hz)}" if name else default_name(hz)
            channels.append(
                ProScanChannel(name=label, frequency_hz=hz, avoid=not enabled)
            )
            hz += step
    return channels, skipped


def covers(entries: Iterable, hz: int) -> bool:
    """True when the frequency is already covered by an entry or range step."""
    for entry in entries:
        kind = str(_entry_get(entry, "kind", "freq") or "freq")
        if kind == "freq":
            freq = _entry_get(entry, "freq")
            if freq is not None and abs(int(freq) - hz) < 1:
                return True
            continue
        start = _entry_get(entry, "start")
        end = _entry_get(entry, "end")
        step = int(_entry_get(entry, "step", 0) or 0)
        if start is None or end is None or step <= 0:
            continue
        if int(start) <= hz <= int(end) and (hz - int(start)) % step == 0:
            return True
    return False


def merge_import(entries: list[dict], channels: Iterable[ProScanChannel]) -> tuple[list[dict], int, int]:
    """Return (new_entries, added, duplicates) for imported channels."""
    added: list[dict] = []
    duplicates = 0
    combined = list(entries)
    for channel in channels:
        if covers(combined, channel.frequency_hz) or covers(added, channel.frequency_hz):
            duplicates += 1
            continue
        added.append(
            {
                "kind": "freq",
                "freq": int(channel.frequency_hz),
                "step": 12_500,
                "mode": guess_mode(channel.frequency_hz),
                "name": channel.name,
                "enabled": not channel.avoid,
            }
        )
    return added, len(added), duplicates


def guess_mode(hz: int) -> str:
    mhz = hz / 1e6
    if 108.0 <= mhz <= 137.0:
        return "am"
    if 225.0 <= mhz <= 400.0:
        return "am"
    return "nfm"


def format_mhz(hz: int) -> str:
    return f"{hz / 1e6:.4f}"


def default_name(hz: int) -> str:
    return f"{format_mhz(hz)} MHz"


def _quote(value: str) -> str:
    return '"' + (value or "").replace('"', '""') + '"'


def export_channels(
    path: str | Path,
    profile_name: str,
    channels: Iterable[ProScanChannel],
    when: datetime | None = None,
) -> None:
    channels = list(channels)
    when = when or datetime.now()
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.suffix.lower() in (".html", ".htm"):
        text = _build_html(profile_name, channels, when)
    else:
        text = _build_csv(profile_name, channels, when)
    target.write_bytes(text.encode("utf-8-sig"))


def _build_csv(profile_name: str, channels: list[ProScanChannel], when: datetime) -> str:
    lines: list[str] = []
    add = lines.append
    add("ProScan")
    add("")
    add(f"Date Generated: {when:%d/%m/%y}  {when:%H:%M:%S}")
    add("Scanner Type: SDS200")
    add(f"Database File: {profile_name}.cfg")
    add("")
    add("Number Tags")
    add("Favorite #,Favorite Name,System #,System Name,Channel #,Channel Name")
    add('"None","Favorite 001","None","","None",""')
    for channel in channels:
        add(f'"None","Favorite 001","None","System 001","None",{_quote(channel.name)}')
    add("")
    add("Favorites / Systems")
    add("Favorite Name,Location Control,Quick Key,Number Tag")
    add('"Favorite 001","Off","None","None"')
    add("")
    add("System Name,Type,Avoid,Quick Key,Number Tag")
    add('"System 001","Conventional","Off","None","None"')
    add("")
    add("Department Name,Avoid,Quick Key")
    add('"Department 0001","Off","None"')
    add("")
    add("Channel Name,Avoid,Frequency")
    for channel in channels:
        avoid = "On" if channel.avoid else "Off"
        name = channel.name.strip() or default_name(channel.frequency_hz)
        add(f"{_quote(name)},{_quote(avoid)},{_quote(format_mhz(channel.frequency_hz))}")
    add("")
    return "\r\n".join(lines) + "\r\n"


def _build_html(profile_name: str, channels: list[ProScanChannel], when: datetime) -> str:
    esc = lambda v: _html.escape(str(v), quote=True)  # noqa: E731
    lines: list[str] = []
    add = lines.append
    add("<html>")
    add("<head>")
    add("<meta charset='utf-8'>")
    add("<title>ProScan</title>")
    add("<style type='text/css'>")
    add("body { font-family: Verdana,Arial,Helvetica,sans-serif; background-color:#FFFFFF; }")
    add("th { text-align:left; font-size:13px; padding:3px 12px 3px 0; }")
    add("td { text-align:left; font-size:13px; padding:1px 12px 1px 0; }")
    add("h1 { font-size:18px; color:#0000FF; }")
    add("h2 { font-size:15px; color:#0000FF; margin-top:18px; }")
    add("</style>")
    add("</head>")
    add("<body>")
    add("<h1>ProScan</h1>")
    add(f"<div>Date Generated:&nbsp;&nbsp;{when:%d/%m/%y} {when:%H:%M:%S}</div>")
    add("<div>Scanner Type: SDS200</div>")
    add(f"<div>Database File: {esc(profile_name)}.cfg</div>")
    add("")
    add("<h2>Number Tags</h2>")
    add("<table>")
    add("<tr><th>Favorite #</th><th>Favorite Name</th><th>System #</th>"
        "<th>System Name</th><th>Channel #</th><th>Channel Name</th></tr>")
    add("<tr><td class='td2'>None</td><td>Favorite 001</td><td>None</td><td></td>"
        "<td>None</td><td></td></tr>")
    for channel in channels:
        add("<tr><td class='td2'>None</td><td>Favorite 001</td><td>None</td>"
            "<td>System 001</td><td>None</td>"
            f"<td>{esc(channel.name)}</td></tr>")
    add("</table>")
    add("")
    add("<h2>Favorites / Systems</h2>")
    add("<table>")
    add("<tr><th>Favorite Name</th><th>Location Control</th><th>Quick Key</th>"
        "<th>Number Tag</th></tr>")
    add("<tr><td>Favorite 001</td><td>Off</td><td>None</td><td>None</td></tr>")
    add("<tr><th>System Name</th><th>Type</th><th>Avoid</th><th>Quick Key</th>"
        "<th>Number Tag</th></tr>")
    add("<tr><td>System 001</td><td>Conventional</td><td>Off</td><td>None</td>"
        "<td>None</td></tr>")
    add("<tr><th>Department Name</th><th>Avoid</th><th>Quick Key</th></tr>")
    add("<tr><td>Department 0001</td><td>Off</td><td>None</td></tr>")
    add("</table>")
    add("")
    add("<h2>Channels</h2>")
    add("<table>")
    add("<tr><th>Channel Name</th><th>Avoid</th><th>Frequency</th></tr>")
    for channel in channels:
        name = channel.name.strip() or default_name(channel.frequency_hz)
        avoid = "On" if channel.avoid else "Off"
        add(f"<tr><td>{esc(name)}</td><td>{avoid}</td>"
            f"<td>{format_mhz(channel.frequency_hz)}</td></tr>")
    add("</table>")
    add("</body>")
    add("</html>")
    return "\n".join(lines) + "\n"


__all__ = [
    "ProScanChannel",
    "import_channels",
    "merge_import",
    "expand",
    "covers",
    "guess_mode",
    "format_mhz",
    "default_name",
    "export_channels",
    "IMPORT_FILTER",
    "EXPORT_FILTER",
]
