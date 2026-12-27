#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Builds the SDR Scan documentation.

Outputs:
  * docs/help/site/          - static HTML help site for GitHub Pages (dark theme)
  * docs/help/out/SDRScan-Довідка.chm - HTML Help (compiled with chmkit)
  * docs/help/out/Інструкція_з_налаштування.pdf
  * docs/help/out/Опис_програми.pdf

Use ``--site-only`` to rebuild only the HTML help site (no Edge/PyMuPDF needed).

Requirements for full build: Microsoft Edge (headless print-to-pdf), Node.js +
chmkit (tools/chmkit), PyMuPDF (pip install pymupdf).
"""
from __future__ import annotations

import argparse
import datetime
import html
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "docs" / "help" / "src"
OUT = ROOT / "docs" / "help" / "out"
BUILD = ROOT / "docs" / "help" / "build"
SITE = ROOT / "docs" / "help" / "site"
GITHUB_URL = "https://github.com/freebsdmax/SDRScan"
WIKI_URL = f"{GITHUB_URL}/wiki"
SITE_URL = "https://freebsdmax.github.io/SDRScan/"
CHMKIT = ROOT / "tools" / "chmkit" / "node_modules" / "chmkit" / "dist" / "cjs" / "cli" / "index.js"
EDGE_CANDIDATES = [
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
]
FONT = Path(r"C:\Windows\Fonts\segoeui.ttf")


def _read_version() -> str:
    try:
        text = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        if text:
            return text
    except OSError:
        pass
    return "0.1.0"


DOC_VERSION = _read_version()
DOC_DATE = datetime.date.today().strftime("%d.%m.%Y")

# file, title, group
PAGES = [
    ("index.html", "Головна", "Старт"),
    ("quickstart.html", "Швидкий старт", "Старт"),
    ("interface.html", "Інтерфейс: огляд", "Інтерфейс"),
    ("interface-client.html", "Інтерфейс клієнта", "Інтерфейс"),
    ("interface-server.html", "Інтерфейс сервера", "Інтерфейс"),
    ("server-windows.html", "Сервер · Windows", "Сервер"),
    ("server-linux.html", "Сервер · Linux", "Сервер"),
    ("server-android.html", "Сервер · Android", "Сервер"),
    ("client-windows.html", "Клієнт · Windows", "Клієнт"),
    ("client-linux.html", "Клієнт · Linux", "Клієнт"),
    ("client-android.html", "Клієнт · Android", "Клієнт"),
    ("usage.html", "Робота з програмою", "Робота"),
    ("updates.html", "Оновлення та перевстановлення", "Робота"),
    ("detection.html", "Виявлення й запис сигналів", "Робота"),
    ("modes.html", "Режими та фільтр шуму", "Робота"),
    ("proscan.html", "Списки частот ProScan", "Робота"),
    ("description.html", "Опис програми", "Про програму"),
    ("reference.html", "Довідник", "Про програму"),
    ("troubleshooting.html", "Типові проблеми", "Робота"),
]

# Table of contents for the CHM: (name, local page or None for a folder, children)
TOC = [
    ("Головна", "index.html", []),
    ("Швидкий старт", "quickstart.html", []),
    ("Інтерфейс", None, [
        ("Огляд інтерфейсу", "interface.html", []),
        ("Клієнт: вкладки й діалоги", "interface-client.html", []),
        ("Сервер: вкладки", "interface-server.html", []),
    ]),
    ("Сервер", None, [
        ("Windows", "server-windows.html", []),
        ("Linux", "server-linux.html", []),
        ("Android", "server-android.html", []),
    ]),
    ("Клієнт", None, [
        ("Windows", "client-windows.html", []),
        ("Linux", "client-linux.html", []),
        ("Android", "client-android.html", []),
    ]),
    ("Робота з програмою", "usage.html", []),
    ("Оновлення та перевстановлення", "updates.html", []),
    ("Виявлення й запис сигналів", "detection.html", []),
    ("Режими та фільтр шуму", "modes.html", []),
    ("Списки частот ProScan", "proscan.html", []),
    ("Опис програми", "description.html", []),
    ("Довідник (API, конфігурація)", "reference.html", []),
    ("Типові проблеми", "troubleshooting.html", []),
]

INDEX = [
    ("автозапуск Android", "server-android.html"),
    ("автозапуск Windows", "server-windows.html"),
    ("автопідтвердження USB", "server-android.html"),
    ("Android-клієнт", "client-android.html"),
    ("Android-сервер", "server-android.html"),
    ("API REST", "reference.html"),
    ("API WebSocket", "reference.html"),
    ("config.json", "reference.html"),
    ("FM-мовлення (wfm)", "modes.html"),
    ("Linux-клієнт", "client-linux.html"),
    ("Linux-сервер", "server-linux.html"),
    ("ProScan, імпорт", "proscan.html"),
    ("RSSI, підсилення", "modes.html"),
    ("Windows-клієнт", "client-windows.html"),
    ("Windows-сервер", "server-windows.html"),
    ("Zadig, WinUSB", "server-windows.html"),
    ("виявлення сигналу, методика", "detection.html"),
    ("детектори голосу й тону", "detection.html"),
    ("запис ручний", "usage.html"),
    ("інтерфейс, огляд", "interface.html"),
    ("інтерфейс клієнта", "interface-client.html"),
    ("інтерфейс сервера", "interface-server.html"),
    ("записи, синхронізація", "usage.html"),
    ("оновлення, перевстановлення", "updates.html"),
    ("профіль сканування", "usage.html"),
    ("фільтр запису", "detection.html"),
    ("фільтр шуму", "modes.html"),
    ("широкосмуговий скан", "detection.html"),
]

INSTRUCTION_SECTIONS = [
    "quickstart.html",
    "interface.html",
    "interface-client.html",
    "interface-server.html",
    "server-windows.html",
    "server-linux.html",
    "server-android.html",
    "client-windows.html",
    "client-linux.html",
    "client-android.html",
    "usage.html",
    "updates.html",
    "detection.html",
    "modes.html",
    "proscan.html",
    "troubleshooting.html",
]

DESCRIPTION_SECTIONS = [
    "description.html",
    "reference.html",
]


def read(name: str) -> str:
    return (SRC / name).read_text(encoding="utf-8")


def write(path: Path, text: str, encoding: str = "utf-8") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding=encoding, newline="\n")


def wrap_page(title: str, group: str, content: str, prev: tuple[str, str] | None,
              nxt: tuple[str, str] | None) -> str:
    left = f'← <a href="{prev[1]}">{html.escape(prev[0])}</a>' if prev else ""
    right = f'<a href="{nxt[1]}">{html.escape(nxt[0])}</a> →' if nxt else ""
    return f"""<!doctype html>
<html lang="uk">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)} — SDR Scan</title>
<link rel="stylesheet" href="styles.css">
</head>
<body>
<div class="page">
  <div class="topbar"><div class="logo">SDR<span>Scan</span></div><div class="tag">Довідка</div>
    <div class="doc">{html.escape(group)}</div></div>
{content}
  <div class="footer-nav"><span>{left}</span><span>{right}</span></div>
</div>
</body>
</html>
"""


def build_chm_pages() -> None:
    chm_dir = BUILD / "chm-src"
    if chm_dir.exists():
        shutil.rmtree(chm_dir)
    chm_dir.mkdir(parents=True)
    shutil.copyfile(SRC / "styles.css", chm_dir / "styles.css")
    img_src = SRC / "img"
    if img_src.exists():
        shutil.copytree(img_src, chm_dir / "img")

    for i, (name, title, group) in enumerate(PAGES):
        prev = (PAGES[i - 1][1], PAGES[i - 1][0]) if i > 0 else None
        nxt = (PAGES[i + 1][1], PAGES[i + 1][0]) if i + 1 < len(PAGES) else None
        page = wrap_page(title, group, read(name), prev, nxt)
        write(chm_dir / name, page)

    def render_toc(items) -> str:
        out = ["<UL>"]
        for name, local, children in items:
            local_param = f'<param name="Local" value="{html.escape(local)}">' if local else ""
            out.append(
                '<LI><OBJECT type="text/sitemap">'
                f'<param name="Name" value="{html.escape(name)}">'
                f'{local_param}</OBJECT>'
            )
            if children:
                out.append(render_toc(children))
        out.append("</UL>")
        return "\n".join(out)

    def nav_html(items) -> str:
        return (
            '<!DOCTYPE HTML PUBLIC "-//IETF//DTD HTML//EN">\n'
            '<HTML><HEAD></HEAD><BODY>\n'
            + render_toc(items)
            + "\n</BODY></HTML>\n"
        )

    # The HTML Help viewer reads sitemap (.hhc/.hhk) files in the ANSI code page
    # of the CHM language (Ukrainian -> windows-1251), not in UTF-8.
    nav_encoding = "cp1251"
    write(chm_dir / "SdrScan.hhc", nav_html(TOC), encoding=nav_encoding)
    write(chm_dir / "SdrScan.hhk",
          nav_html([(name, local, []) for name, local in INDEX]), encoding=nav_encoding)


def cover_html(subtitle: str, title: str, lead: str, sections: list[str]) -> str:
    titles = {name: page_title for name, page_title, _ in PAGES}
    toc = "\n".join(
        f'<li><span class="n">{n:02d}</span> {html.escape(titles[s])}</li>'
        for n, s in enumerate(sections, start=1)
    )
    return f"""
<section class="cover">
  <div class="brand">SDR<span>Scan</span></div>
  <div class="sub">{html.escape(subtitle)}</div>
  <div class="rule"></div>
  <h1>{html.escape(title)}</h1>
  <p class="lead">{html.escape(lead)}</p>
  <ul class="toc-list">{toc}</ul>
  <div class="meta">
    Версія програми: <b>{DOC_VERSION}</b><br>
    Дата документа: <b>{DOC_DATE}</b><br>
    Платформи: <b>Windows 10/11 x64 · Linux · Android 8+</b><br>
    Порт сервера за замовчуванням: <b>47391</b>
  </div>
</section>
"""


def build_combined(name: str, subtitle: str, title: str, lead: str, sections: list[str]) -> Path:
    img_src = SRC / "img"
    if img_src.exists():
        shutil.copytree(img_src, BUILD / "img", dirs_exist_ok=True)
    parts = [cover_html(subtitle, title, lead, sections)]
    for i, section in enumerate(sections):
        cls = "section first" if i == 0 else "section"
        parts.append(f'<section class="{cls}">\n{read(section)}\n</section>')
    doc = f"""<!doctype html>
<html lang="uk">
<head>
<meta charset="utf-8">
<title>{html.escape(title)} — SDR Scan</title>
<style>
{read('styles.css')}
</style>
</head>
<body>
{''.join(parts)}
</body>
</html>
"""
    path = BUILD / f"{name}.html"
    write(path, doc)
    return path


def _site_nav(active_name: str) -> str:
    groups: list[str] = []
    for _name, _title, group in PAGES:
        if group not in groups:
            groups.append(group)
    blocks: list[str] = []
    for group in groups:
        links: list[str] = []
        for name, title, page_group in PAGES:
            if page_group != group:
                continue
            active = name == active_name
            classes = "nav-link active" if active else "nav-link"
            current = ' aria-current="page"' if active else ""
            links.append(
                f'<a class="{classes}" href="{html.escape(name)}"{current}>'
                f'<span class="nav-dot" aria-hidden="true"></span>'
                f'<span>{html.escape(title)}</span></a>'
            )
        blocks.append(
            '<div class="nav-group">'
            f'<div class="nav-title">{html.escape(group)}</div>'
            + "".join(links)
            + "</div>"
        )
    return "\n".join(blocks)


def _site_pager(index: int) -> str:
    prev_item = PAGES[index - 1] if index > 0 else None
    next_item = PAGES[index + 1] if index + 1 < len(PAGES) else None
    parts = ['<nav class="pager" aria-label="Навігація між сторінками">']
    if prev_item:
        name, title, _group = prev_item
        parts.append(
            f'<a class="pager-prev" href="{html.escape(name)}">'
            '<span class="pager-label">← Попередня</span>'
            f'<span class="pager-title">{html.escape(title)}</span></a>'
        )
    if next_item:
        name, title, _group = next_item
        parts.append(
            f'<a class="pager-next" href="{html.escape(name)}">'
            '<span class="pager-label">Наступна →</span>'
            f'<span class="pager-title">{html.escape(title)}</span></a>'
        )
    parts.append("</nav>")
    return "".join(parts)


def wrap_site_page(title: str, group: str, name: str, content: str, index: int) -> str:
    nav = _site_nav(name)
    pager = _site_pager(index)
    return f"""<!doctype html>
<html lang="uk">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="dark">
<meta name="theme-color" content="#080d13">
<title>{html.escape(title)} · SDR Scan — довідка</title>
<link rel="stylesheet" href="site.css">
<script src="site.js" defer></script>
</head>
<body class="site-body">
<div class="site-shell">
  <aside class="sidebar" id="sidebar" aria-label="Навігація по довідці">
    <a class="brand" href="index.html" aria-label="SDR Scan — головна сторінка довідки">
      <span class="brand-icon" aria-hidden="true">S</span>
      <span class="brand-text">
        <span class="brand-title">SDR<span>Scan</span></span>
        <span class="brand-sub">Довідка користувача <span class="brand-ver">v{DOC_VERSION}</span></span>
      </span>
    </a>
    <div class="nav-search">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>
      <input id="nav-filter" type="search" placeholder="Пошук по меню…" aria-label="Пошук по меню" autocomplete="off">
    </div>
    <nav class="side-nav">
{nav}
      <div class="nav-empty" id="nav-empty">Нічого не знайдено</div>
    </nav>
    <div class="side-foot">
      SDR Scan {DOC_VERSION} · GPL-3.0-or-later<br>
      Офлайн-довідка: PDF і CHM у дистрибутиві.
      <div class="side-foot-links">
        <a href="{GITHUB_URL}">GitHub</a>
        <a href="{WIKI_URL}">Вікі</a>
        <a href="{SITE_URL}">HTML-довідка</a>
      </div>
    </div>
  </aside>
  <div class="sidebar-backdrop" id="sidebar-backdrop" aria-hidden="true"></div>
  <div class="main">
    <header class="topbar">
      <button class="menu-toggle" id="menu-toggle" type="button" aria-label="Відкрити меню" aria-controls="sidebar" aria-expanded="false">☰</button>
      <div class="crumb">Довідка <span aria-hidden="true">/</span> {html.escape(group)} <span aria-hidden="true">/</span> <b>{html.escape(title)}</b></div>
      <div class="top-actions">
        <a class="top-link" href="{GITHUB_URL}">GitHub</a>
        <a class="top-link" href="{WIKI_URL}">Вікі</a>
      </div>
    </header>
    <main class="content-wrap">
      <article class="doc">
{content}
      </article>
      {pager}
      <footer class="site-footer">
        <span>SDR Scan {DOC_VERSION} · Довідка користувача · GPL-3.0-or-later</span>
        <span><a href="{GITHUB_URL}">GitHub</a> · <a href="{WIKI_URL}">Вікі</a> · <a href="{GITHUB_URL}/releases/latest">Завантаження</a></span>
      </footer>
    </main>
  </div>
</div>
</body>
</html>
"""


def build_site() -> None:
    """Generate the GitHub Pages-friendly dark-themed static help site."""
    if SITE.exists():
        shutil.rmtree(SITE)
    SITE.mkdir(parents=True)
    for asset in ("site.css", "site.js"):
        shutil.copyfile(SRC / asset, SITE / asset)
    img_src = SRC / "img"
    if img_src.exists():
        shutil.copytree(img_src, SITE / "img")
    for index, (name, title, group) in enumerate(PAGES):
        page = wrap_site_page(title, group, name, read(name), index)
        write(SITE / name, page)
    print(f"site: {len(PAGES)} pages -> {SITE.relative_to(ROOT)}")


def find_edge() -> Path:
    for candidate in EDGE_CANDIDATES:
        if candidate.exists():
            return candidate
    raise SystemExit("Microsoft Edge not found")


def print_pdf(html_path: Path, pdf_path: Path) -> None:
    edge = find_edge()
    profile = BUILD / "edge-profile"
    profile.mkdir(parents=True, exist_ok=True)
    if pdf_path.exists():
        pdf_path.unlink()
    cmd = [
        str(edge),
        "--headless=new",
        "--disable-gpu",
        "--no-pdf-header-footer",
        "--disable-extensions",
        f"--user-data-dir={profile}",
        f"--print-to-pdf={pdf_path}",
        html_path.as_uri(),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180,
                          encoding="utf-8", errors="replace")
    if not pdf_path.exists() or pdf_path.stat().st_size < 10_000:
        raise SystemExit(
            f"Edge did not produce {pdf_path}\nstdout: {proc.stdout[-2000:]}\nstderr: {proc.stderr[-2000:]}"
        )


def stamp_page_numbers(pdf_path: Path) -> None:
    import pymupdf

    doc = pymupdf.open(str(pdf_path))
    total = doc.page_count
    if total <= 1:
        doc.close()
        return
    font_file = str(FONT) if FONT.exists() else None
    for index, page in enumerate(doc):
        if index == 0:
            continue  # no number on the cover
        text = f"{index} / {total - 1}"
        font = pymupdf.Font(fontfile=font_file) if font_file else pymupdf.Font("helv")
        tw = font.text_length(text, fontsize=8)
        rect = page.rect
        point = pymupdf.Point(rect.width / 2 - tw / 2, rect.height - 24)
        if font_file:
            page.insert_text(point, text, fontname="SdrScanFoot", fontfile=font_file,
                             fontsize=8, color=(0.42, 0.47, 0.53))
        else:
            page.insert_text(point, text, fontname="helv", fontsize=8,
                             color=(0.42, 0.47, 0.53))
    tmp = pdf_path.with_suffix(".tmp.pdf")
    doc.save(str(tmp), garbage=4, deflate=True)
    doc.close()
    tmp.replace(pdf_path)


def build_chm() -> Path:
    if not CHMKIT.exists():
        raise SystemExit(f"chmkit not installed: {CHMKIT}")
    out_chm = BUILD / "help.chm"
    if out_chm.exists():
        out_chm.unlink()
    # 0x0422 = Ukrainian (1058): the CHM viewer then reads the .hhc/.hhk
    # sitemap files in windows-1251 and shows Cyrillic correctly.
    packer = ROOT / "tools" / "chm_pack.js"
    # The window title comes from #SYSTEM (UTF-8 in chmkit, read as ANSI by
    # hh.exe), so keep it ASCII to avoid mojibake in the title bar.
    cmd = [
        "node", str(packer), str(BUILD / "chm-src"), str(out_chm),
        "SDR Scan - Dovidka", "index.html", "1058",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180,
                          encoding="utf-8", errors="replace")
    if not out_chm.exists() or out_chm.stat().st_size < 5_000:
        raise SystemExit(
            f"chmkit failed\nstdout: {proc.stdout[-2000:]}\nstderr: {proc.stderr[-2000:]}"
        )
    return out_chm


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--site-only", action="store_true",
        help="rebuild only the static HTML site (docs/help/site), skip PDF/CHM",
    )
    args = parser.parse_args()

    build_site()
    if args.site_only:
        return

    BUILD.mkdir(parents=True, exist_ok=True)
    OUT.mkdir(parents=True, exist_ok=True)

    build_chm_pages()

    instruction_html = build_combined(
        "instruction",
        "Сканування радіоефіру на RTL-SDR, SDRplay RSP, Fobos SDR і HackRF One",
        "Інструкція з налаштування",
        "Як встановити й налаштувати сервер із SDR-приймачем та клієнт на "
        "Windows, Linux і Android; повний розбір інтерфейсу й типових проблем.",
        INSTRUCTION_SECTIONS,
    )
    description_html = build_combined(
        "description",
        "Сканування радіоефіру на RTL-SDR, SDRplay RSP, Fobos SDR і HackRF One",
        "Опис програми",
        "Призначення, архітектура, можливості, технології та довідник API "
        "й налаштувань SDR Scan.",
        DESCRIPTION_SECTIONS,
    )

    instruction_pdf = BUILD / "instruction.pdf"
    description_pdf = BUILD / "description.pdf"
    print_pdf(instruction_html, instruction_pdf)
    stamp_page_numbers(instruction_pdf)
    print_pdf(description_html, description_pdf)
    stamp_page_numbers(description_pdf)

    chm = build_chm()

    shutil.copyfile(chm, OUT / "SDRScan-Довідка.chm")
    shutil.copyfile(instruction_pdf, OUT / "Інструкція_з_налаштування.pdf")
    shutil.copyfile(description_pdf, OUT / "Опис_програми.pdf")

    for item in OUT.iterdir():
        print(f"{item.name:40s} {item.stat().st_size / 1024:8.1f} KB")


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    main()
