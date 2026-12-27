# SPDX-License-Identifier: GPL-3.0-or-later
"""Dark WPF-like Qt style for the SDR Scan Linux Qt client."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QColor, QFont, QFontDatabase, QPalette
from PySide6.QtWidgets import QApplication

ASSETS = Path(__file__).resolve().parent / "assets"

BG = "#0b1016"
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

# Colours used by QPainter-based plots (same palette as the WPF client/GTK).
PLOT_BG = QColor("#0e151d")
PLOT_GRID = QColor(31, 42, 55)
PLOT_TEXT = QColor(184, 199, 214)
PLOT_MUTED = QColor(139, 152, 165)
PLOT_ACCENT = QColor(57, 217, 138)
PLOT_ORANGE = QColor(255, 176, 32)
PLOT_YELLOW = QColor(255, 209, 102)
PLOT_VFO = QColor(242, 246, 250)
PLOT_CYAN = QColor(97, 191, 255)
PLOT_RED = QColor(255, 158, 158)
SPECTRUM_SLICE_COLORS = [
    (0.224, 0.851, 0.541), (0.486, 0.769, 1.000), (1.000, 0.690, 0.125),
    (0.780, 0.573, 0.918), (1.000, 0.420, 0.616), (0.302, 0.816, 0.882),
    (1.000, 0.820, 0.400), (0.949, 0.427, 0.427),
]


def _asset_url(name: str) -> str:
    return (ASSETS / name).as_posix()


def build_qss() -> str:
    check = _asset_url("check.png")
    down = _asset_url("chevron-down.png")
    up = _asset_url("chevron-up.png")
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
QLabel[muted="true"] {{ color: {MUTED}; }}
QLabel[hint="true"] {{ color: {MUTED}; font-size: 11px; }}
QLabel[accent="true"] {{ color: {ACCENT}; }}
QLabel[big="true"] {{ font-size: 26px; font-weight: 700; }}
QLabel[section="true"] {{ color: #9fb0c2; font-size: 11px; font-weight: 700; }}
QLabel[pill="true"] {{
    background-color: {CARD2}; color: #c6d4e2; border-radius: 8px;
    padding: 2px 9px; font-size: 11px;
}}
QFrame[card="true"] {{
    background-color: {CARD}; border: 1px solid #1f2d3d; border-radius: 12px;
}}
QFrame[panel="true"] {{
    background-color: #111a24; border: 1px solid #1f2d3d; border-radius: 12px;
}}
QFrame[line="true"] {{ background-color: #1c2937; max-height: 1px; min-height: 1px; border: none; }}
QPushButton {{
    background-color: {CARD2}; color: {TEXT}; border: 1px solid #263547;
    border-radius: 8px; min-height: 28px; padding: 2px 9px;
}}
QPushButton:hover {{ background-color: {HOVER_BG}; }}
QPushButton:pressed {{ background-color: {PRESSED_BG}; }}
QPushButton:disabled {{ color: #617183; background-color: #16202b; border-color: #1c2937; }}
QPushButton[primary="true"] {{
    background-color: {ACCENT}; color: {PRIMARY_FG}; border-color: {ACCENT}; font-weight: 700;
}}
QPushButton[primary="true"]:hover {{ background-color: #4be39a; }}
QPushButton[danger="true"] {{ border-color: {DANGER}; color: #ffb3b3; }}
QPushButton[flat="true"] {{ background-color: transparent; border-color: transparent; }}
QPushButton[flat="true"]:hover {{ background-color: #1a2634; }}
QPushButton[compact="true"] {{
    font-size: 11px; padding: 2px 6px; min-height: 26px;
}}
QPushButton[tab="true"] {{
    background-color: transparent; border: none; border-radius: 8px;
    min-height: 28px; padding: 3px 10px; color: #b8c7d6; font-weight: 600;
    font-size: 12px; border-bottom: 2px solid transparent;
}}
QPushButton[tab="true"]:hover {{ background-color: #1a2634; }}
QPushButton[tab="true"]:checked {{
    background-color: #1e2c3c; color: #f2f6fa; font-weight: 600;
    border-bottom: 2px solid {ACCENT};
}}
QPushButton[icon="true"] {{ padding: 0; min-width: 30px; max-width: 30px; min-height: 28px; }}
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QPlainTextEdit, QTextEdit {{
    background-color: {CARD2}; color: {TEXT}; border: 1px solid #263547;
    border-radius: 8px; min-height: 26px; padding: 1px 6px;
    selection-background-color: #1f6f4e;
}}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
    border-color: {ACCENT};
}}
QLineEdit:disabled, QComboBox:disabled {{ color: #617183; background-color: #16202b; }}
QComboBox {{ padding-right: 22px; }}
QComboBox::drop-down {{ border: none; width: 20px; background: transparent; }}
QComboBox::down-arrow {{ image: url({down}); width: 10px; height: 6px; }}
QComboBox QAbstractItemView {{
    background-color: {CARD}; color: {TEXT}; border: 1px solid {LINE};
    selection-background-color: #1c3350; selection-color: #f2f6fa; outline: none;
    padding: 2px;
}}
QCheckBox {{ spacing: 6px; color: {TEXT}; }}
QCheckBox::indicator {{
    width: 13px; height: 13px; border: 1px solid #2c3d50; border-radius: 3px;
    background-color: {CARD2};
}}
QCheckBox::indicator:hover {{ border-color: #3a5068; }}
QCheckBox::indicator:checked {{
    background-color: {ACCENT}; border-color: {ACCENT}; image: url({check});
}}
QRadioButton {{ spacing: 6px; }}
QRadioButton::indicator {{
    width: 13px; height: 13px; border: 1px solid #2c3d50; border-radius: 7px;
    background-color: {CARD2};
}}
QRadioButton::indicator:checked {{ background-color: {ACCENT}; border-color: {ACCENT}; }}
QSlider::groove:horizontal {{ height: 4px; background: #2b3a4b; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {ACCENT}; border-radius: 2px; }}
QSlider::add-page:horizontal {{ background: #2b3a4b; border-radius: 2px; }}
QSlider::handle:horizontal {{
    width: 14px; height: 14px; margin: -5px 0; border-radius: 7px;
    background: #f2f6fa; border: 1px solid #8898a8;
}}
QSlider::groove:vertical {{ width: 4px; background: #2b3a4b; border-radius: 2px; }}
QSlider::sub-page:vertical {{ background: #2b3a4b; border-radius: 2px; }}
QSlider::add-page:vertical {{ background: {ACCENT}; border-radius: 2px; }}
QSlider::handle:vertical {{
    width: 14px; height: 10px; margin: 0 -5px; border-radius: 3px;
    background: #f2f6fa; border: 1px solid #8898a8;
}}
QProgressBar {{
    background-color: #1c2836; border: none; border-radius: 3px; min-height: 6px;
    max-height: 6px; text-align: center; color: transparent;
}}
QProgressBar::chunk {{ background-color: {ACCENT}; border-radius: 3px; }}
QScrollArea {{ background: transparent; border: none; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px 1px; }}
QScrollBar::handle:vertical {{ background: #3a4b5e; border-radius: 4px; min-height: 28px; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 1px 2px; }}
QScrollBar::handle:horizontal {{ background: #3a4b5e; border-radius: 4px; min-width: 28px; }}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}
QListWidget, QListView, QTableWidget, QTreeWidget, QTableView {{
    background-color: transparent; color: {TEXT}; border: none; outline: none;
    alternate-background-color: #131c26;
}}
QListWidget::item, QListView::item {{ padding: 4px 6px; border-radius: 6px; }}
QListWidget::item:hover, QListView::item:hover {{ background-color: #182434; }}
QListWidget::item:selected, QListView::item:selected {{
    background-color: #1c3350; color: #f2f6fa;
}}
QTableWidget {{ gridline-color: #1f2d3d; }}
QHeaderView::section {{
    background-color: {CARD}; color: {MUTED}; border: none;
    border-bottom: 1px solid {LINE}; padding: 4px 6px; font-size: 11px;
}}
QTableWidget::item {{ padding: 3px 6px; }}
#SidePanel QLabel {{ font-size: 10px; }}
#SidePanel QLabel[section="true"] {{ font-size: 12px; font-weight: 600; color: {MUTED}; }}
#SidePanel QPushButton {{ font-size: 10px; padding: 1px 3px; min-height: 20px; }}
#SidePanel QComboBox {{ font-size: 10px; padding: 0 16px 0 4px; min-height: 22px; }}
#SidePanel QComboBox::drop-down {{ width: 14px; }}
#SidePanel QCheckBox {{ font-size: 10px; spacing: 4px; }}
#SidePanel QSlider::groove:vertical, QFrame#analysisDisplayCard QSlider::groove:vertical {{
    width: 4px; background: #bec2c4; border-radius: 1px;
}}
#SidePanel QSlider::sub-page:vertical, #SidePanel QSlider::add-page:vertical,
QFrame#analysisDisplayCard QSlider::sub-page:vertical,
QFrame#analysisDisplayCard QSlider::add-page:vertical {{
    background: #bec2c4; border-radius: 1px;
}}
#SidePanel QSlider::handle:vertical, QFrame#analysisDisplayCard QSlider::handle:vertical {{
    width: 18px; height: 11px; margin: 0 -7px; border-radius: 1px;
    background: #f0f0f0; border: 1px solid #acacac;
}}
#SpecToolbar QLineEdit, #SpecToolbar QComboBox {{ font-size: 11px; min-height: 24px; padding: 0 4px; }}
#SpecToolbar QPushButton {{ font-size: 11px; padding: 2px 6px; min-height: 24px; }}
#SpecToolbar QLabel {{ font-size: 10px; }}
QMenu {{ background-color: {CARD}; color: {TEXT}; border: 1px solid {LINE}; padding: 4px; }}
QMenu::item {{ padding: 5px 18px; border-radius: 4px; }}
QMenu::item:selected {{ background-color: #1c3350; }}
QToolTip {{
    background-color: #07121c; color: {TEXT}; border: 1px solid {LINE}; padding: 4px;
}}
QToolButton {{ background: transparent; border: none; padding: 2px; }}
QToolButton:hover {{ background-color: #243244; border-radius: 6px; }}
QGroupBox {{ border: 1px solid {LINE}; border-radius: 8px; margin-top: 10px; padding-top: 8px; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 10px; padding: 0 4px; color: {MUTED}; }}
QSplitter::handle {{ background-color: {LINE}; }}
QSplitter::handle:horizontal {{ width: 4px; }}
QSplitter::handle:vertical {{ height: 4px; }}
QSplitter::handle:hover {{ background-color: {ACCENT}; }}
QDockWidget {{ titlebar-close-icon: none; }}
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
