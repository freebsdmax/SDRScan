#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Builds annotated screenshots for the signal-detection methodology page.

Sources are the clean raw Windows WPF screenshots in
``docs/screenshots/raw/``. Outputs go to ``docs/screenshots/detection-*.png``
and ``docs/help/src/img/`` (for the HTML help site, PDF and CHM).

Requires Pillow and the Segoe UI fonts available on Windows.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[2]
RAW = ROOT / "docs" / "screenshots" / "raw"
SHOTS = ROOT / "docs" / "screenshots"
HELP_IMG = ROOT / "docs" / "help" / "src" / "img"

BG = (12, 22, 32, 238)
FG = (236, 247, 255)
MUTED = (176, 198, 218)
GREEN = (57, 217, 138)
YELLOW = (245, 192, 74)
BLUE = (74, 163, 255)
ORANGE = (245, 165, 60)
PURPLE = (181, 140, 255)


def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    name = "segoeuib.ttf" if bold else "segoeui.ttf"
    path = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / name
    return ImageFont.truetype(str(path), size)


def _box(draw: ImageDraw.ImageDraw, xy, color, width=3, radius=14, fill=BG):
    x0, y0, x1, y1 = xy
    draw.rounded_rectangle((x0 + 2, y0 + 3, x1 + 2, y1 + 3), radius=radius,
                           fill=(0, 0, 0, 110))
    draw.rounded_rectangle((x0, y0, x1, y1), radius=radius, fill=fill,
                           outline=color, width=width)


def _arrow(draw: ImageDraw.ImageDraw, start, end, color, width=3):
    sx, sy = start
    ex, ey = end
    draw.line((sx, sy, ex, ey), fill=(0, 0, 0, 180), width=width + 3)
    draw.line((sx, sy, ex, ey), fill=color, width=width)
    r = 7
    draw.ellipse((ex - r - 2, ey - r - 2, ex + r + 2, ey + r + 2), fill=(0, 0, 0, 170))
    draw.ellipse((ex - r, ey - r, ex + r, ey + r), fill=color)
    # small arrow head at the target end
    import math
    ang = math.atan2(ey - sy, ex - sx)
    for delta in (2.6, -2.6):
        hx = ex + 15 * math.cos(ang + delta)
        hy = ey + 15 * math.sin(ang + delta)
        draw.line((ex, ey, hx, hy), fill=color, width=width)


def _label(canvas: Image.Image, x: int, y: int, title: str, sub: str, color,
           target: tuple[int, int] | None = None, width: int | None = None,
           align: str = "left"):
    draw = ImageDraw.Draw(canvas, "RGBA")
    f_title = _font(20, True)
    f_sub = _font(15)
    lines = []
    if sub:
        # simple manual wrap to about width
        max_w = (width - 36) if width else 460
        words = sub.split()
        line = []
        for word in words:
            trial = " ".join(line + [word])
            if draw.textlength(trial, font=f_sub) <= max_w or not line:
                line.append(word)
            else:
                lines.append(" ".join(line))
                line = [word]
        if line:
            lines.append(" ".join(line))
    w_title = draw.textlength(title, font=f_title)
    if width:
        w = width
    else:
        w = int(max(w_title, max((draw.textlength(l, font=f_sub) for l in lines), default=0)) + 36)
    h = 24 + 28 + (len(lines) * 21 if lines else 0)
    x0, y0 = x, y
    x1, y1 = x + int(w), y + h
    _box(draw, (x0, y0, x1, y1), color, width=2, radius=12)
    draw.text((x0 + 16, y0 + 10), title, font=f_title, fill=color)
    yy = y0 + 36
    for ln in lines:
        draw.text((x0 + 16, yy), ln, font=f_sub, fill=FG)
        yy += 21
    if target is not None:
        # start arrow from nearest box edge midpoint-ish
        tx, ty = target
        if tx < x0:
            sx = x0
        elif tx > x1:
            sx = x1
        else:
            sx = (x0 + x1) // 2
        if ty < y0:
            sy = y0
        elif ty > y1:
            sy = y1
        else:
            sy = (y0 + y1) // 2
        # avoid arrow starting right at text; keep simple
        _arrow(draw, (sx, sy), target, color)
    return (x0, y0, x1, y1)


def _badge(draw: ImageDraw.ImageDraw, x: int, y: int, text: str, color, r: int = 17):
    draw.ellipse((x - r - 2, y - r - 2, x + r + 2, y + r + 2), fill=(0, 0, 0, 170))
    draw.ellipse((x - r, y - r, x + r, y + r), fill=(10, 18, 27, 255), outline=color, width=2)
    f = _font(17, True)
    tw = draw.textlength(text, font=f)
    draw.text((x - tw / 2, y - 11), text, font=f, fill=FG)


def build_spectrum():
    img = Image.open(RAW / "wpf_client_spectrum.png").convert("RGBA")
    # chart sits at x 15..1755, y 137..480; waterfall starts at y~487
    _label(img, 35, 165, "Шумова дорожка", "Шум, виміряний по FFT; 0 дБ на панорамі = рівень шуму, а не абсолютна потужність.", BLUE, target=(270, 405), width=470)
    _label(img, 990, 165, "Поріг SNR 6.5 дБ", "Жовта пунктирна лінія = squelch_db. Пік нижче неї не вважається сигналом.", YELLOW, target=(1350, 313), width=470)
    _label(img, 565, 232, "Пік вище порогу", "Видима висота піка над 0 дБ — це spectral_snr кандидата.", GREEN, target=(888, 352), width=360)
    _label(img, 1015, 560, "Смуга каналу WFM 200 кГц", "Помаранчеві пунктирні лінії — межі смуги навколо VFO (біла лінія).", ORANGE, target=(952, 640), width=430)
    _label(img, 75, 560, "Водоспад", "Часова історія тієї ж смуги: сигнал, що триває, лишає яскраву смугу.", BLUE, target=(420, 497), width=470)
    return img.convert("RGB")


def build_thresholds():
    img = Image.open(RAW / "wpf_client_scanner_settings.png").convert("RGBA")
    # crop the wideband + threshold parameter row (y 628..684)
    crop = img.crop((0, 628, 1920, 684)).convert("RGBA")
    top = 56
    bottom = 200
    out = Image.new("RGBA", (1920, crop.height + top + bottom), (12, 20, 30, 255))
    out.paste(crop, (0, top))
    d = ImageDraw.Draw(out, "RGBA")
    groups = [
        ("1", 23, 206, GREEN, "1 — Каналів ШС: скільки каналів одночасно демодулює широкосмуговий скан (типово 3 для RTL-SDR, 10 для Fobos/HackRF)"),
        ("2", 210, 444, GREEN, "2 — Ширина плитки, %: частка смуги приймача на один тайл (0 = авто)"),
        ("3", 468, 682, GREEN, "3 — Частота найближче до піка: вибирати точку сітки біля центру видимого піка"),
        ("4", 686, 888, YELLOW, "4 — Поріг SNR, дБ: мінімальне перевищення над шумом (squelch_db)"),
        ("5", 892, 1128, YELLOW, "5 — Мін. сигнал, мс: коротші записи видаляються (min_signal_ms)"),
        ("6", 1132, 1416, YELLOW, "6 — Утримання, мс: скільки тримати канал/запис після зникнення сигналу"),
        ("7", 1420, 1906, YELLOW, "7 — Макс. запис, с: 0 = серверне значення (типове 300 с)"),
    ]
    for n, x0, x1, color, _txt in groups:
        d.rounded_rectangle((x0, top + 4, min(x1, 1910), top + crop.height - 4),
                            radius=8, outline=color, width=2)
        _badge(d, x0 + 12, top - 12, n, color, r=13)
    f = _font(15, True)
    y = top + crop.height + 14
    for i, (_n, _x0, _x1, color, txt) in enumerate(groups):
        d.text((20, y + i * 24), txt, font=f, fill=color)
    return out.convert("RGB")


def build_record_filter():
    img = Image.open(RAW / "wpf_dialog_record_filter.png").convert("RGBA")
    bottom = 176
    out = Image.new("RGBA", (img.width, img.height + bottom), (12, 20, 30, 255))
    out.paste(img, (0, 0))
    d = ImageDraw.Draw(out, "RGBA")
    panels = [
        ("A", (14, 235, 710, 420), GREEN, "A — Голос / музика: std гучності ≥ 3.2 дБ, дрижання ≥ 1.8 дБ, спектр і ритм 2–8.5 Гц"),
        ("B", (14, 427, 710, 582), YELLOW, "B — Тон / несуча: ±4 біни ≥ 0.94 потужності, плоскість ≤ 0.025"),
        ("C", (722, 235, 1336, 606), PURPLE, "C — Слабкий голос у шумі: 8 підсумків 300–3600 Гц модулюються разом (corr ≥ 0.10, частка пар ≥ 0.50)"),
        ("D", (14, 589, 710, 700), BLUE, "D — Частка блоків: скільки блоків мають бути сигналом для старту й утримання (33 %)"),
    ]
    for letter, box, color, _txt in panels:
        d.rounded_rectangle(box, radius=10, outline=color, width=3)
        _badge(d, box[0] + 2, box[1] + 2, letter, color, r=15)
    f = _font(15, True)
    y = img.height + 16
    for i, (_letter, _box, color, txt) in enumerate(panels):
        d.text((20, y + i * 36), txt, font=f, fill=color)
    return out.convert("RGB")


def _wrap(draw, text: str, font, max_w: int) -> list[str]:
    out, line = [], []
    for word in text.split():
        trial = " ".join(line + [word])
        if draw.textlength(trial, font=font) <= max_w or not line:
            line.append(word)
        else:
            out.append(" ".join(line))
            line = [word]
    if line:
        out.append(" ".join(line))
    return out


def _step_box(draw, xy, title, sub, color, *, title_size=20, sub_size=15):
    x0, y0, x1, y1 = xy
    _box(draw, xy, color, width=2, radius=14)
    ft = _font(title_size, True)
    fs = _font(sub_size)
    lines = _wrap(draw, sub, fs, x1 - x0 - 36)
    total_h = 26 + len(lines) * 20
    ty = y0 + max(10, (y1 - y0 - total_h) // 2)
    draw.text((x0 + 18, ty), title, font=ft, fill=color)
    yy = ty + 28
    for ln in lines:
        draw.text((x0 + 18, yy), ln, font=fs, fill=FG)
        yy += 20


def _down_arrow(draw, x, y0, y1, color=GREEN):
    draw.line((x, y0, x, y1), fill=color, width=3)
    draw.polygon([(x, y1 + 10), (x - 8, y1 - 5), (x + 8, y1 - 5)], fill=color)


def _side_arrow(draw, x0, y, x1, label, color=ORANGE):
    draw.line((x0, y, x1, y), fill=color, width=3)
    draw.polygon([(x1 + 10, y), (x1 - 5, y - 8), (x1 - 5, y + 8)], fill=color)
    f = _font(14, True)
    draw.text(((x0 + x1) / 2 - 8, y - 22), label, font=f, fill=color)


def build_flow():
    W, H = 1600, 1235
    img = Image.new("RGBA", (W, H), (11, 20, 30, 255))
    d = ImageDraw.Draw(img, "RGBA")
    d.text((40, 24), "Як сервер виявляє й записує канал: логіка рішення", font=_font(28, True), fill=FG)
    d.text((40, 62), "Послідовний скан (широкосмуговий використовує ту саму машину станів після вибору каналу з панорами)", font=_font(16), fill=MUTED)
    mx0, mx1 = 300, 980
    cx = (mx0 + mx1) // 2
    bx0, bx1 = 1070, 1560
    y = 100

    def step(title, sub, color, h=88, side=None, side_label="НІ", side_color=ORANGE):
        nonlocal y
        _step_box(d, (mx0, y, mx1, y + h), title, sub, color)
        if side:
            sy = y + h // 2
            _box(d, (bx0, sy - 32, bx1, sy + 32), side_color, width=2, radius=12)
            f = _font(16, True)
            lines = _wrap(d, side, f, bx1 - bx0 - 32)
            ty = sy - (len(lines) * 21) // 2
            for ln in lines:
                d.text((bx0 + 16, ty), ln, font=f, fill=side_color)
                ty += 21
            _side_arrow(d, mx1, sy, bx0, side_label, side_color)
        y += h

    def arrow(gap=20):
        nonlocal y
        _down_arrow(d, cx, y + 2, y + gap - 10)
        y += gap

    def decision(title, sub="", side=None, side_label="НІ", side_color=ORANGE):
        nonlocal y
        h = 62
        _box(d, (mx0 + 40, y, mx1 - 40, y + h), YELLOW, width=2, radius=16)
        ft = _font(19, True)
        fs = _font(14)
        if sub:
            t = title + "  "
            tw = d.textlength(t, font=ft)
            sw = d.textlength(sub, font=fs)
            start = cx - (tw + sw) / 2
            d.text((start, y + 18), title, font=ft, fill=YELLOW)
            d.text((start + tw, y + 22), sub, font=fs, fill=MUTED)
        else:
            tw = d.textlength(title, font=ft)
            d.text((cx - tw / 2, y + 18), title, font=ft, fill=YELLOW)
        if side:
            sy = y + h // 2
            _box(d, (bx0, sy - 30, bx1, sy + 30), side_color, width=2, radius=12)
            f = _font(15, True)
            lines = _wrap(d, side, f, bx1 - bx0 - 32)
            ty = sy - (len(lines) * 21) // 2
            for ln in lines:
                d.text((bx0 + 16, ty), ln, font=f, fill=side_color)
                ty += 21
            _side_arrow(d, mx1 - 40, sy, bx0, side_label, side_color)
        y += h

    step("1. ПЛАН ПРОФІЛЮ",
         "Точки freq і діапазони range (до 20 000 точок); крок діапазону ущільнюється до смуга_режиму / 2", BLUE)
    arrow()
    step("2. ПЕРЕСТРОЙКА Й ОЧИЩЕННЯ",
         "tune(freq, mode) → пауза settle_ms (типово 60 мс) → drain() зливає застарілий IQ попередньої частоти", BLUE)
    arrow()
    step("3. ВИМІРЮВАННЯ",
         "Мінімум 2 блоки й measure_ms (типово 80 мс). Для аналогового режиму з фільтром шуму вікно довше: "
         "voice_window_ms + 0.5 с (0.82 с), до weak_wait_ms (1.3 с) для слабкого голосу", BLUE, h=108)
    arrow()
    decision("4. SNR ≥ squelch_db?", "(типово 8.5 дБ над шумом)",
             "Наступна частота: пік нижче порогу — не сигнал", side_color=ORANGE)
    arrow()
    step("5. КЛАСИФІКАЦІЯ ЗВУКУ",
         "Аналог і noise_gate: AudioWindow → tone / voice / noise; потрібна частка сигнальних блоків ≥ "
         "confirm_percent (33 %). Цифрові режими — лише SNR", PURPLE, h=100)
    arrow()
    decision("6. Підтвердження другим блоком?", "",
             "Чекати hang_ms і далі; цифрові: лише SNR", side_color=ORANGE)
    arrow()
    step("7. КАНДИДАТ (0.3 с посл. / ≥0.6 с ШС)",
         "WAV пишеться одразу (pre-roll у послідовному скані), але клієнтам не анонсується; частка сигналу "
         "зважується за тривалістю аудіо, тож хибний сплеск у шумі відсіюється й файл видаляється", GREEN, h=100)
    arrow()
    decision("8. Кандидат підтверджено?", "",
             "Файл видалено — клієнти нічого не бачили", side_color=ORANGE)
    arrow()
    step("9. ЗАПИС",
         "signal_start → потік WAV; активність далі тримається за SNR (поріг − 2 дБ), а не за класифікатором; "
         "після зникнення сигналу утримання hang_ms, стеля max_record_seconds (типово 300 с)", GREEN, h=100)
    arrow()
    decision("10. Тривалість ≥ min_signal_ms?", "(типово 400 мс)",
             "signal_discard: файл видалено", side_color=ORANGE)
    arrow(22)
    # final success box
    _step_box(d, (mx0, y, mx1, y + 62), "signal_end → SQLite і список записів", "", GREEN)
    img.save(SHOTS / "detection-flow.png", optimize=True)
    return img.convert("RGB")


def main():
    builders = {
        "detection-flow.png": build_flow,
        "detection-spectrum.png": build_spectrum,
        "detection-thresholds.png": build_thresholds,
        "detection-record-filter.png": build_record_filter,
    }
    HELP_IMG.mkdir(parents=True, exist_ok=True)
    for name, fn in builders.items():
        image = fn()
        target = SHOTS / name
        image.save(target, optimize=True)
        shutil.copyfile(target, HELP_IMG / name)
        print(f"{name}: {image.size[0]}x{image.size[1]}")


if __name__ == "__main__":
    main()
