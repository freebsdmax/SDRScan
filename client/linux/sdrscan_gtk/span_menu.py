# SPDX-License-Identifier: GPL-3.0-or-later
"""Panorama span choices shared by the native Linux client.

Kept free of GTK imports so the menu rules can be unit-tested on any OS.
The same rules are used by the Windows and Android clients:

* one connected panorama receiver (role ``both``/``spectrum``) -> the classic
  sample-rate menu for that receiver even when other connected receivers are
  scanning or decoding UVD;
* two or more panorama receivers -> overlap choices (0/10/25/50 %) with total
  width;
* odd receiver counts (3, 5, ...) -> one fixed-width item because the centre
  receiver means overlap does not change the total width;
* no connected receivers -> a single waiting item.
"""
from __future__ import annotations

from typing import Any

SPAN_OPTIONS = [240_000, 480_000, 960_000, 1_200_000, 2_000_000, 2_400_000, 3_200_000]
FOBOS_RATES = [
    8_000_000, 10_000_000, 12_500_000, 16_000_000, 20_000_000,
    25_000_000, 32_000_000, 40_000_000, 50_000_000, 64_000_000,
]
HACKRF_RATES = [2_000_000, 4_000_000, 8_000_000, 10_000_000, 12_500_000, 16_000_000, 20_000_000]
MOCK_RATES = [
    240_000, 480_000, 960_000, 1_200_000, 2_000_000, 2_400_000, 3_200_000,
    4_800_000, 8_000_000, 10_000_000, 16_000_000, 20_000_000, 25_000_000,
    32_000_000, 40_000_000, 50_000_000,
]
B200_RATES = [
    1_000_000, 2_000_000, 4_000_000, 8_000_000, 12_500_000, 16_000_000,
    20_000_000, 25_000_000, 32_000_000, 40_000_000, 50_000_000, 56_000_000,
]
SDRPLAY_MIN_RATE = 2_000_000


def format_span_rate(rate: int) -> str:
    if rate < 1_000_000:
        return f"{rate / 1000:g} кГц ±{rate / 2000:g}"
    return f"{rate / 1e6:g} МГц ±{rate / 2e6:g}"


def format_span_short(hz: int) -> str:
    if hz >= 1_000_000:
        text = f"{hz / 1e6:.2f}".rstrip("0").rstrip(".")
        return f"{text}М"
    return f"{round(hz / 1000)}к"


def _opt(hz: int, label: str, kind: str, overlap: float | None = None) -> dict[str, Any]:
    return {
        "hz": int(hz),
        "label": label,
        "kind": kind,
        "overlap": overlap,
    }


def _rate_options(max_rate: int, driver: str) -> list[dict[str, Any]]:
    max_rate = max(240_000, int(max_rate or 3_200_000))
    if driver == "fobos":
        limit = max(8_000_000, min(64_000_000, max_rate))
        rates = [r for r in FOBOS_RATES if r <= limit]
        if not rates:
            rates = [8_000_000]
        return [_opt(r, format_span_rate(r), "rate") for r in rates]
    if driver == "hackrf":
        limit = max(2_000_000, min(20_000_000, max_rate))
        rates = [r for r in HACKRF_RATES if r <= limit]
        if not rates:
            rates = [2_000_000]
        return [_opt(r, format_span_rate(r), "rate") for r in rates]
    if driver == "mock":
        limit = max(240_000, min(50_000_000, max_rate))
        rates = [r for r in MOCK_RATES if r <= limit]
        if not rates:
            rates = [240_000]
        return [_opt(r, format_span_rate(r), "rate") for r in rates]
    if driver in ("b200", "uhd"):
        limit = max(1_000_000, min(56_000_000, max_rate))
        rates = [r for r in B200_RATES if r <= limit]
        if not rates:
            rates = [1_000_000]
        return [_opt(r, format_span_rate(r), "rate") for r in rates]
    rates = [r for r in SPAN_OPTIONS if r <= max_rate]
    if driver == "sdrplay":
        rates = [r for r in rates if r >= SDRPLAY_MIN_RATE]
    if not rates:
        rates = [max_rate]
    return [_opt(r, format_span_rate(r), "rate") for r in rates]


def _is_panorama_device(dev: dict[str, Any]) -> bool:
    role = str(dev.get("work_role") or "both").strip().lower()
    return role in ("both", "spectrum")


def _is_scan_device(dev: dict[str, Any]) -> bool:
    return str(dev.get("work_role") or "both").strip().lower() == "scan"


def _pick_rate(options: list[dict[str, Any]], wanted: int) -> int:
    for index, option in enumerate(options):
        if option["hz"] == wanted:
            return index
    candidates = [i for i, option in enumerate(options) if option["hz"] <= wanted]
    return candidates[-1] if candidates else 0


def build_span_options(
    *,
    driver: str = "",
    devices: list[dict[str, Any]] | None = None,
    hello_device: dict[str, Any] | None = None,
    sample_rate: int = 0,
    span_choices: list[dict[str, Any]] | None = None,
    overlap_percent: float = 25.0,
    current_span: int = 0,
) -> dict[str, Any]:
    """Return ``{"options": [...], "selected": index}`` for the span menu."""
    driver = str(driver or "").strip().lower()
    devices = list(devices or [])
    hello_device = dict(hello_device or {})
    choices = list(span_choices or [])
    connected = [d for d in devices if d.get("connected", True)]
    try:
        overlap = float(overlap_percent)
    except (TypeError, ValueError):
        overlap = 25.0
    wanted = int(sample_rate or current_span or 2_400_000)
    if wanted < 240_000:
        wanted = 240_000

    if driver == "multi":
        pano = [d for d in connected if _is_panorama_device(d)]
        if not pano:
            # Mirror MultiDevice._pano_slots(): scan-only receivers become
            # the panorama fallback when no both/spectrum receiver is assigned.
            pano = [d for d in connected if _is_scan_device(d)]
        if len(pano) >= 2:
            valid = []
            for item in choices:
                try:
                    pct = float(item.get("percent", 0.0))
                    span_hz = int(item.get("span_hz", 0))
                except (TypeError, ValueError):
                    continue
                if 0.0 <= pct <= 50.0 and span_hz > 0:
                    valid.append((pct, span_hz))
            valid = sorted(set(valid))
            if valid and len({span for _, span in valid}) == 1:
                span_hz = valid[0][1]
                label = f"{span_hz / 1e6:.2f} МГц (мульти, {len(pano)} SDR)"
                options = [_opt(span_hz, label, "fixed")]
                return {"options": options, "selected": 0}

            options = [
                _opt(span_hz, f"{span_hz / 1e6:.2f} МГц (мульти, {len(pano)} SDR, {pct:g}%)", "overlap", pct)
                for pct, span_hz in valid
            ]
            if not options:
                options = [_opt(wanted, f"{wanted / 1e6:.2f} МГц (мульти, {len(pano)} SDR)", "overlap", overlap)]
            selected = next(
                (
                    i
                    for i, option in enumerate(options)
                    if option["overlap"] is not None
                    and abs(float(option["overlap"]) - overlap) < 0.01
                ),
                0,
            )
            return {"options": options, "selected": selected}

        if len(pano) == 1:
            # Only one receiver feeds the panorama (other connected receivers
            # may be scanning or decoding UVD): use its own sample-rate menu.
            dev = pano[0]
            dev_driver = str(dev.get("driver") or driver).lower()
            max_rate = max(
                int(dev.get("max_sample_rate") or 0),
                int(dev.get("sample_rate") or 0),
            )
            options = _rate_options(max_rate, dev_driver)
            target = int(sample_rate or dev.get("sample_rate") or wanted)
            return {"options": options, "selected": _pick_rate(options, target)}

        waiting = wanted
        label = f"{waiting / 1e6:.2f} МГц (очікування SDR)"
        return {"options": [_opt(waiting, label, "waiting")], "selected": 0}

    # Explicit single-receiver backends (and older servers without devices).
    dev = connected[0] if connected else hello_device
    max_rate = max(
        int(dev.get("max_sample_rate") or 0),
        int(dev.get("sample_rate") or 0),
        3_200_000 if not dev else 0,
    )
    options = _rate_options(max_rate, str(driver or dev.get("driver") or "").lower())
    target = int(sample_rate or wanted)
    return {"options": options, "selected": _pick_rate(options, target)}
