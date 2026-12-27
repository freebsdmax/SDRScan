# SPDX-License-Identifier: GPL-3.0-or-later
"""Dark Qt style for the SDR Scan Server Linux control window (Qt 6 / PySide6).

The palette matches the existing Qt client (client/linux/sdrscan_qt) and the
dark card look of the GTK4 server window (server/linux/sdrscan_server_gtk).
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication

ASSETS = Path(__file__).resolve().parent / "assets"

BG = "#0b1016"
HEADER_BG = "#0d141c"
CARD = "#141c26"
CARD2 = "#1b2532"
LINE = "#24313f"
TEXT = "#e6edf3"
MUTED = "#8b98a5"
ACCENT = "#39d98a"
PRIMARY_BG = "#2aa76b"
PRIMARY_FG = "#04110a"
DANGER = "#ff5d5d"
SELECTED_BG = "#1f3a2c"
SELECTED_LINE = "#2f6f4e"
HOVER_BG = "#243140"
PRESSED_BG = "#2b3b4e"
INNER_CARD = "#0f1822"
LOG_BG = "#0c141d"
LOG_FG = "#dbe5f0"
TITLE_COLOR = "#93a4b6"
STATUS_BG = "#0b1219"
STATUS_FG = "#7f90a2"

# Same monospace stack as the Linux Qt client (Consolas on Windows, DejaVu /
# Liberation Mono on Linux, generic monospace as the last resort).
MONO_STACK = '"Consolas", "DejaVu Sans Mono", "Liberation Mono", monospace'


def build_qss() -> str:
    return f"""
* {{
    outline: none;
}}
QMainWindow, QDialog, QWidget#AppRoot {{
    background-color: {BG};
    color: {TEXT};
}}
QWidget {{
    color: {TEXT};
    font-size: 13px;
}}
QFrame#HeaderBar {{
    background-color: {CARD};
    border: none;
    border-bottom: 1px solid #1c2937;
}}
QFrame#StatusBar {{
    background-color: {STATUS_BG};
    border: none;
    border-top: 1px solid #1c2937;
}}
QLabel#StatusLabel {{
    color: {STATUS_FG};
    font-size: 12px;
}}
QLabel[brand="true"] {{
    color: {STATUS_FG};
    font-size: 11px;
    font-weight: 700;
}}
QLabel[dot="true"] {{
    font-size: 14px;
}}
QLabel[hint="true"] {{
    color: {MUTED};
    font-size: 11px;
}}
QLabel[tiny="true"] {{
    color: {MUTED};
    font-size: 10px;
}}
QLabel[pageTitle="true"] {{
    color: {TEXT};
    font-size: 20px;
    font-weight: 600;
}}
QLabel[sectionTitle="true"] {{
    color: {MUTED};
    font-size: 12px;
    font-weight: 600;
}}
QLabel[tinyTitle="true"] {{
    color: {TITLE_COLOR};
    font-size: 10px;
    font-weight: 700;
}}
QLabel[section="true"] {{
    font-weight: 700;
}}
QLabel[muted="true"] {{
    color: {MUTED};
}}
QLabel[accent="true"], QLabel[ok="true"] {{
    color: {ACCENT};
}}
QLabel[err="true"] {{
    color: {DANGER};
}}
QLabel[mono="true"] {{
    font-family: {MONO_STACK};
}}
QFrame[card="true"] {{
    background-color: {CARD};
    border: 1px solid #1f2d3d;
    border-radius: 12px;
}}
QFrame[innerCard="true"] {{
    background-color: {INNER_CARD};
    border: 1px solid #1d2b3a;
    border-radius: 10px;
}}
QPushButton {{
    background-color: {CARD2};
    color: {TEXT};
    border: 1px solid #263547;
    border-radius: 8px;
    min-height: 28px;
    padding: 2px 10px;
}}
QPushButton:hover {{ background-color: {HOVER_BG}; }}
QPushButton:pressed {{ background-color: {PRESSED_BG}; }}
QPushButton:disabled {{
    color: #617183;
    background-color: #16202b;
    border-color: #1c2937;
}}
QPushButton[winBtn="true"] {{
    background-color: transparent;
    border: none;
    border-radius: 0;
    min-height: 0;
    padding: 0;
    color: #b8c7d6;
    font-size: 13px;
    font-weight: 400;
}}
QPushButton[winBtn="true"]:hover {{
    background-color: #243244;
    color: #f2f6fa;
}}
QPushButton[winBtn="true"]:pressed {{ background-color: #2b3b4e; }}
QPushButton[winBtn="true"][winClose="true"]:hover {{
    background-color: #c42b1c;
    color: #ffffff;
}}
QPushButton[start="true"] {{
    background-color: #2e8b62;
    color: #f0fff7;
    border-color: {ACCENT};
    font-weight: 700;
    padding: 2px 16px;
    min-height: 32px;
}}
QPushButton[start="true"]:hover {{ background-color: #34996d; }}
QPushButton[start="true"]:disabled {{
    background-color: #1c3a2d;
    color: #6f8f80;
    border-color: #245040;
}}
QPushButton[stop="true"] {{
    padding: 2px 16px;
    min-height: 32px;
}}
QPushButton[primary="true"] {{
    background-color: {ACCENT};
    color: {PRIMARY_FG};
    border-color: {ACCENT};
    font-weight: 700;
}}
QPushButton[primary="true"]:hover {{ background-color: #4be39a; }}
QPushButton[save="true"] {{
    background-color: #2aa76b;
    color: #04110a;
    border-color: #2aa76b;
    font-weight: 600;
    padding: 4px 16px;
    min-height: 32px;
}}
QPushButton[save="true"]:hover {{ background-color: #33b878; }}
QPushButton[danger="true"] {{
    border-color: {DANGER};
    color: #ffb3b3;
}}
QPushButton[danger="true"]:hover {{ background-color: #3a2024; }}
QPushButton[updateAvailable="true"] {{
    color: {ACCENT};
    border-color: {SELECTED_LINE};
    font-weight: 700;
}}
QPushButton[updateAvailable="true"]:hover {{ background-color: {SELECTED_BG}; }}
QPushButton[tab="true"] {{
    background-color: transparent;
    border: none;
    border-bottom: 2px solid transparent;
    border-radius: 8px;
    min-height: 30px;
    padding: 4px 10px;
    color: #b8c7d6;
    font-weight: 600;
    font-size: 13px;
}}
QPushButton[tab="true"]:hover {{
    background-color: #131d28;
    color: {TEXT};
}}
QPushButton[tab="true"]:checked {{
    background-color: #161f2a;
    color: #f2f6fa;
    font-weight: 600;
    border-bottom: 2px solid {ACCENT};
}}
QLineEdit {{
    background-color: {CARD2};
    color: {TEXT};
    border: 1px solid #263547;
    border-radius: 8px;
    min-height: 26px;
    padding: 1px 8px;
    selection-background-color: #1f6f4e;
}}
QLineEdit:focus {{ border-color: {ACCENT}; }}
QLineEdit:disabled {{
    color: #617183;
    background-color: #16202b;
}}
QPlainTextEdit {{
    background-color: {LOG_BG};
    color: {LOG_FG};
    border: 1px solid #1d2b3a;
    border-radius: 8px;
    padding: 4px 6px;
    font-family: {MONO_STACK};
    selection-background-color: #1f6f4e;
}}
QPlainTextEdit#ProfileView, QPlainTextEdit#UvdView {{
    background-color: #0e151d;
    border: 1px solid {LINE};
    border-radius: 7px;
    padding: 8px 10px;
}}
QPlainTextEdit#ProfileView {{ font-size: 12px; }}
QCheckBox {{
    spacing: 7px;
    color: {TEXT};
}}
QCheckBox:disabled {{ color: #617183; }}
QCheckBox::indicator {{
    width: 14px; height: 14px; border: 1px solid #2c3d50; border-radius: 4px;
    background-color: {CARD2};
}}
QCheckBox::indicator:hover {{ border-color: #3a5068; }}
QCheckBox::indicator:checked {{
    background-color: {ACCENT}; border-color: {ACCENT};
    image: url({(ASSETS / "check.png").as_posix()});
}}
QScrollArea {{ background: transparent; border: none; }}
QScrollArea#BoxScroll {{
    background-color: {INNER_CARD};
    border: 1px solid #1d2b3a;
    border-radius: 8px;
}}
QScrollArea#BoxScroll > QWidget,
QScrollArea#BoxScroll > QWidget > QWidget {{
    background: transparent;
}}
QScrollArea#PageScroll {{ background: transparent; border: none; }}
QScrollArea#PageScroll > QWidget,
QScrollArea#PageScroll > QWidget > QWidget {{
    background: transparent;
}}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px 1px; }}
QScrollBar::handle:vertical {{
    background: #3a4b5e;
    border-radius: 4px;
    min-height: 28px;
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 1px 2px; }}
QScrollBar::handle:horizontal {{
    background: #3a4b5e;
    border-radius: 4px;
    min-width: 28px;
}}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{ background: transparent; }}
QToolTip {{
    background-color: #07121c;
    color: {TEXT};
    border: 1px solid {LINE};
    padding: 4px;
}}
QMessageBox {{ background-color: {CARD}; }}
QMessageBox QLabel {{ color: {TEXT}; font-size: 13px; }}
"""


def apply_theme(app: QApplication) -> None:
    app.setStyle("Fusion")
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor(BG))
    palette.setColor(QPalette.ColorRole.WindowText, QColor(TEXT))
    palette.setColor(QPalette.ColorRole.Base, QColor(CARD2))
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor(CARD))
    palette.setColor(QPalette.ColorRole.ToolTipBase, QColor(CARD))
    palette.setColor(QPalette.ColorRole.ToolTipText, QColor(TEXT))
    palette.setColor(QPalette.ColorRole.Text, QColor(TEXT))
    palette.setColor(QPalette.ColorRole.Button, QColor(CARD2))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor(TEXT))
    palette.setColor(QPalette.ColorRole.Highlight, QColor(ACCENT))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor(PRIMARY_FG))
    palette.setColor(QPalette.ColorRole.PlaceholderText, QColor(MUTED))
    app.setPalette(palette)
    font = QFont("Segoe UI", 9)
    font.setStyleHint(QFont.StyleHint.SansSerif)
    app.setFont(font)
    app.setStyleSheet(build_qss())
