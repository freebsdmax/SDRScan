#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Builds the annotated interface guide from tools/ui_docs/ui_docs_data.py.

Outputs (all relative to the repository root):
  docs/screenshots/<name>.png        annotated screenshots (via annotate_ui_docs)
  docs/help/src/img/<name>.png       copies for the help site / PDF / CHM
  docs/wiki/Interface-Guide.md       overview page (wiki)
  docs/wiki/Interface-Client.md      client tabs + dialogs (wiki)
  docs/wiki/Interface-Server.md      server tabs (wiki)
  docs/help/src/interface.html       overview page (help site)
  docs/help/src/interface-client.html
  docs/help/src/interface-server.html

Usage:
  python tools/ui_docs/build_ui_docs.py             # annotate + write pages
  python tools/ui_docs/build_ui_docs.py --no-annotate   # reuse existing PNGs

Requires PySide6 unless --no-annotate is passed.
"""
from __future__ import annotations

import argparse
import html
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import ui_docs_data as D  # noqa: E402

WIKI_DIR = ROOT / "docs" / "wiki"
HELP_SRC = ROOT / "docs" / "help" / "src"
SHOTS_DIR = ROOT / "docs" / "screenshots"


# ---------------------------------------------------------------------------
# Markdown helpers (for the generated wiki pages)
# ---------------------------------------------------------------------------
def md_inline(text: str) -> str:
    """Inlines are already written in Markdown; return as-is."""
    return text


def md_table(screen: dict) -> str:
    lines = ["| № | Елемент | Що це і за що відповідає |", "|---:|---|---|"]
    for num, key, _x, _y in screen["points"]:
        title, desc = D.DESC[key]
        lines.append(f"| {num} | **{title}** | {desc} |")
    return "\n".join(lines)


def render_wiki_screen(screen: dict) -> str:
    parts = [
        f'### <a id="{screen["id"]}"></a>{screen["title"]}',
        "",
        f'![{screen["title"]}](../screenshots/{screen["out"]})',
        "",
    ]
    extra = D.EXTRAS.get(screen["id"])
    if extra:
        parts += [extra, ""]
    parts += [md_table(screen), ""]
    return "\n".join(parts)


def render_wiki_group(page: dict) -> str:
    screens = [s for s in D.SCREENS if s["group"] == page["group"]]
    tabs = [s for s in screens if "dialog" not in s["id"]]
    dialogs = [s for s in screens if "dialog" in s["id"]]
    out = [
        f"# {page['title']}",
        "",
        "> **Скріншоти:** Windows WPF. Linux Qt має ті самі вкладки, поля й діалоги — "
        "нумерація спільна для обох платформ (див. [огляд](Interface-Guide)).",
        "",
        page["lead"],
        "",
        "## Зміст",
        "",
    ]
    if tabs:
        out.append("**Вкладки й налаштування:**")
        out.append("")
        out += [f"- [{s['title']}](#{s['id']})" for s in tabs]
        out.append("")
    if dialogs:
        out.append("**Діалоги:**")
        out.append("")
        out += [f"- [{s['title']}](#{s['id']})" for s in dialogs]
        out.append("")
    if tabs:
        out += ["---", "", "## Вкладки й налаштування", ""]
        for s in tabs:
            out.append(render_wiki_screen(s))
    if dialogs:
        out += ["---", "", "## Діалоги", ""]
        for s in dialogs:
            out.append(render_wiki_screen(s))
    out += [
        "---",
        "",
        "## Див. також",
        "",
        "- [Огляд інтерфейсу й відмінності платформ](Interface-Guide)",
        "- [Інтерфейс клієнта](Interface-Client)",
        "- [Інтерфейс сервера](Interface-Server)",
        "- [Оновлення та перевстановлення](Updates)",
        "",
    ]
    return "\n".join(out)


def md_escape_cell(text: str) -> str:
    return text.replace("|", "\\|")


def render_wiki_overview() -> str:
    client = D.PAGES["client"]
    server = D.PAGES["server"]
    out = [
        "# Інтерфейс: путівник по вікнах і параметрах",
        "",
        D.OVERVIEW["intro"],
        "",
        D.OVERVIEW["source"],
        "",
        "## Зміст",
        "",
        "| Розділ | Що всередині |",
        "|---|---|",
        f"| [{client['title']}](Interface-Client) | {len([s for s in D.SCREENS if s['group'] == 'wc'])} екранів: "
        "вкладки «Сканер», «Спектр», «Пристрої», «UVD-декодер», «Аналіз записів», "
        "налаштування частот і 6 діалогів |",
        f"| [{server['title']}](Interface-Server) | {len([s for s in D.SCREENS if s['group'] == 'ws'])} екранів: "
        "вкладки «Сервер», «Сканування», «Пристрої», «UVD-декодер», «Налаштування» |",
        "| [Оновлення та перевстановлення](Updates) | Канали оновлень, кнопки «Оновити» / «Перевстановити», "
        "тихе оновлення сервера й клієнта |",
        "",
        "## Як читати позначки",
        "",
        D.OVERVIEW["howto"],
        "",
        "## Швидкий погляд",
        "",
        "| Клієнт: вкладка «Сканер» | Клієнт: вкладка «Спектр» |",
        "|---|---|",
        "| ![Сканер](../screenshots/client-windows-scanner.png) | ![Спектр](../screenshots/client-windows-spectrum.png) |",
        "",
        "| Сервер: вкладка «Сервер» | Сервер: вкладка «Налаштування» |",
        "|---|---|",
        "| ![Сервер](../screenshots/server-windows-server.png) | ![Налаштування сервера](../screenshots/server-windows-settings.png) |",
        "",
        "## Один інтерфейс для Windows і Linux Qt",
        "",
        D.PLATFORM_NOTE,
        "",
        "### Відмінності платформ",
        "",
    ]
    for name, desc in D.DIFFERENCES:
        out.append(f"- **{name}.** {desc}")
    out += [
        "",
        "## Див. також",
        "",
        "- [Інтерфейс клієнта](Interface-Client)",
        "- [Інтерфейс сервера](Interface-Server)",
        "- [Оновлення та перевстановлення](Updates)",
        "- [Сканер і частоти](Scanner)",
        "- [Спектр та IQ](Spectrum-and-IQ)",
        "- [Записи й аналіз](Recordings-and-Analysis)",
        "- [Сервер](Server)",
        "- [Клієнти](Clients)",
        "- [Довідник і типові проблеми](Reference-and-Troubleshooting)",
        "",
    ]
    return "\n".join(out)


# ---------------------------------------------------------------------------
# HTML helpers (for docs/help/src and PDF/CHM)
# ---------------------------------------------------------------------------
def html_inline(text: str) -> str:
    text = html.escape(text)
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"`(.+?)`", r"<code>\1</code>", text)
    text = re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", r'<a href="\2">\1</a>', text)
    return text


def html_table(screen: dict) -> str:
    rows = [
        '<table class="ui-params"><thead><tr><th class="num">№</th><th>Елемент</th>'
        "<th>Що це і за що відповідає</th></tr></thead><tbody>"
    ]
    for num, key, _x, _y in screen["points"]:
        title, desc = D.DESC[key]
        rows.append(
            f'<tr><td class="num"><span class="callout-num">{num}</span></td>'
            f"<td><b>{html.escape(title)}</b></td><td>{html_inline(desc)}</td></tr>"
        )
    rows.append("</tbody></table>")
    return "\n".join(rows)


def render_html_screen(screen: dict) -> str:
    parts = [
        f'<h3 id="{screen["id"]}">{html.escape(screen["title"])}</h3>',
        '<div class="shot">',
        f'<img src="img/{screen["out"]}" alt="{html.escape(screen["title"])}">',
        f'<div class="cap"><b>{html.escape(screen["title"])}.</b> Номери на скріншоті розшифровано в таблиці нижче.</div>',
        "</div>",
    ]
    extra = D.EXTRAS.get(screen["id"])
    if extra:
        parts.append(f'<p class="shot-note">{html_inline(extra)}</p>')
    parts.append(html_table(screen))
    return "\n".join(parts)


def render_html_group(page: dict) -> str:
    screens = [s for s in D.SCREENS if s["group"] == page["group"]]
    tabs = [s for s in screens if "dialog" not in s["id"]]
    dialogs = [s for s in screens if "dialog" in s["id"]]
    out = [
        f"<h1>{html.escape(page['title'])}: усі вкладки та діалоги</h1>",
        f'<p class="lead">{html_inline(page["lead"])}</p>',
        '<div class="tip"><b>Уніфіковані скріншоти.</b> Показано Windows-версію (WPF); '
        "Linux Qt має ті самі вкладки, поля, кнопки й діалоги, тому нумерація спільна "
        'для обох платформ. <a href="interface.html">Огляд інтерфейсу й відмінності платформ</a>.</div>',
    ]
    toc = []
    if tabs:
        toc += [f'<a href="#{s["id"]}">{html.escape(s["title"])}</a>' for s in tabs]
    if dialogs:
        toc += [f'<a href="#{s["id"]}">{html.escape(s["title"])}</a>' for s in dialogs]
    out.append('<div class="guide-toc">' + "".join(toc) + "</div>")
    if tabs:
        out += ["<h2>Вкладки й налаштування</h2>"]
        for s in tabs:
            out.append(render_html_screen(s))
    if dialogs:
        out += ["<h2>Діалоги</h2>"]
        for s in dialogs:
            out.append(render_html_screen(s))
    out += [
        "<h2>Див. також</h2>",
        "<ul>",
        '<li><a href="interface.html">Огляд інтерфейсу й відмінності платформ</a></li>',
        '<li><a href="interface-client.html">Інтерфейс клієнта</a></li>',
        '<li><a href="interface-server.html">Інтерфейс сервера</a></li>',
        '<li><a href="updates.html">Оновлення та перевстановлення</a></li>',
        "</ul>",
    ]
    return "\n".join(out)


def render_html_overview() -> str:
    client = D.PAGES["client"]
    server = D.PAGES["server"]
    n_client = len([s for s in D.SCREENS if s["group"] == "wc"])
    n_server = len([s for s in D.SCREENS if s["group"] == "ws"])
    out = [
        "<h1>Інтерфейс: путівник по вікнах і параметрах</h1>",
        f'<p class="lead">{html_inline(D.OVERVIEW["intro"])}</p>',
        f'<p class="lead">{html_inline(D.OVERVIEW["source"])}</p>',
        '<div class="guide-cards">',
        f'<a class="guide-card" href="interface-client.html"><span class="gc-kicker">Клієнт · {n_client} екранів</span>'
        f'<b>{html.escape(client["title"])}</b><span class="gc-desc">{html_inline(client["lead"])}</span>'
        '<span class="gc-more">Відкрити розділ →</span></a>',
        f'<a class="guide-card" href="interface-server.html"><span class="gc-kicker">Сервер · {n_server} екранів</span>'
        f'<b>{html.escape(server["title"])}</b><span class="gc-desc">{html_inline(server["lead"])}</span>'
        '<span class="gc-more">Відкрити розділ →</span></a>',
        '<a class="guide-card" href="updates.html"><span class="gc-kicker">Оновлення</span>'
        "<b>Оновлення та перевстановлення</b>"
        '<span class="gc-desc">Канали стабільний/бета, оновлення клієнта й сервера, кнопка «Перевстановити» для тієї самої версії.</span>'
        '<span class="gc-more">Відкрити розділ →</span></a>',
        "</div>",
        "<h2>Як читати позначки</h2>",
        f'<p>{html_inline(D.OVERVIEW["howto"])}</p>',
        "<h2>Один інтерфейс для Windows і Linux Qt</h2>",
        f'<div class="tip"><b>Уніфіковані скріншоти.</b> {html_inline(D.PLATFORM_NOTE)}</div>',
        '<table class="ui-params"><thead><tr><th>Що</th><th>Як у Windows і Linux Qt</th></tr></thead><tbody>',
    ]
    for name, desc in D.DIFFERENCES:
        out.append(f"<tr><td><b>{html.escape(name)}</b></td><td>{html_inline(desc)}</td></tr>")
    out += [
        "</tbody></table>",
        "<h2>Швидкий погляд</h2>",
        '<div class="shot-grid">',
        '<div><div class="shot"><img src="img/client-windows-scanner.png" alt="Клієнт — Сканер">'
        '<div class="cap"><b>Клієнт.</b> Вкладка «Сканер».</div></div></div>',
        '<div><div class="shot"><img src="img/client-windows-spectrum.png" alt="Клієнт — Спектр">'
        '<div class="cap"><b>Клієнт.</b> Вкладка «Спектр».</div></div></div>',
        '<div><div class="shot"><img src="img/server-windows-server.png" alt="Сервер — Сервер">'
        '<div class="cap"><b>Сервер.</b> Вкладка «Сервер».</div></div></div>',
        '<div><div class="shot"><img src="img/server-windows-settings.png" alt="Сервер — Налаштування">'
        '<div class="cap"><b>Сервер.</b> Вкладка «Налаштування».</div></div></div>',
        "</div>",
        "<h2>Див. також</h2>",
        "<ul>",
        '<li><a href="updates.html">Оновлення та перевстановлення</a></li>',
        '<li><a href="usage.html">Робота з програмою</a></li>',
        '<li><a href="server-windows.html">Сервер · Windows</a>, <a href="server-linux.html">Linux</a>, <a href="server-android.html">Android</a></li>',
        '<li><a href="client-windows.html">Клієнт · Windows</a>, <a href="client-linux.html">Linux</a>, <a href="client-android.html">Android</a></li>',
        "</ul>",
    ]
    return "\n".join(out)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-annotate", action="store_true", help="reuse existing annotated PNGs")
    args = parser.parse_args()

    if not args.no_annotate:
        import annotate_ui_docs

        annotate_ui_docs.annotate_all()
    else:
        for s in D.SCREENS:
            if not (SHOTS_DIR / s["out"]).exists():
                raise SystemExit(f"missing annotated screenshot (run without --no-annotate): {s['out']}")

    WIKI_DIR.mkdir(parents=True, exist_ok=True)
    HELP_SRC.mkdir(parents=True, exist_ok=True)

    (WIKI_DIR / "Interface-Guide.md").write_text(render_wiki_overview() + "\n", "utf-8")
    (WIKI_DIR / "Interface-Client.md").write_text(render_wiki_group(D.PAGES["client"]) + "\n", "utf-8")
    (WIKI_DIR / "Interface-Server.md").write_text(render_wiki_group(D.PAGES["server"]) + "\n", "utf-8")
    (HELP_SRC / "interface.html").write_text(render_html_overview() + "\n", "utf-8")
    (HELP_SRC / "interface-client.html").write_text(render_html_group(D.PAGES["client"]) + "\n", "utf-8")
    (HELP_SRC / "interface-server.html").write_text(render_html_group(D.PAGES["server"]) + "\n", "utf-8")

    print("wrote wiki: Interface-Guide.md, Interface-Client.md, Interface-Server.md")
    print("wrote help: interface.html, interface-client.html, interface-server.html")


if __name__ == "__main__":
    main()
