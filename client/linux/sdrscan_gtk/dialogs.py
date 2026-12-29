# SPDX-License-Identifier: GPL-3.0-or-later
"""Reusable GTK4 windows for the Linux SDR Scan client.

This module is deliberately self-contained (stdlib + PyGObject only) and does
not import ``app.py`` so it can be imported from the main client without
creating import cycles.  It provides three dark, app-themed windows that
mirror the Windows WPF client:

* :class:`IgnoredFreqsDialog` -- editor for frequencies the scanner sees but
  never records ("Пропущені частоти").
* :class:`RecordFilterDialog` -- editor for the recording filter
  ("Фільтр запису") with built-in and user-defined presets.
* :class:`TaskManagerWindow` -- non-modal server task manager polling
  ``GET {base_url}/api/system`` ("Диспетчер задач сервера").

The windows use the CSS classes already defined by ``app.py`` (``primary``,
``danger-outline``, ``hint``, ``muted``, ...) where they exist, plus their own
small scoped stylesheet (all selectors are prefixed with ``.dlg-window``) so
that they also look right when used standalone in tests.  No window is
created at import time.
"""
from __future__ import annotations

import json
import math
import threading
import time
import urllib.request
from typing import Callable, Iterable

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")

from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402

__all__ = ["IgnoredFreqsDialog", "RecordFilterDialog", "TaskManagerWindow"]


# ---------------------------------------------------------------------------
# Scoped fallback stylesheet (mirrors the palette of App.xaml / app.py CSS).
# Every selector starts with .dlg-window so nothing outside these windows is
# affected; rules are still specific enough to win over app.py's generic
# widget rules regardless of provider registration order.
# ---------------------------------------------------------------------------
_DIALOG_CSS = b"""
window.dlg-window {
    background-color: #0b1016;
    color: #e6edf3;
}
window.dlg-window headerbar {
    background-color: #141c26;
    background-image: none;
    border-bottom: 1px solid #24313f;
    box-shadow: none;
    min-height: 40px;
    padding: 0 4px;
}
window.dlg-window headerbar windowcontrols button {
    min-height: 22px;
    padding: 0 5px;
    background-color: transparent;
    border: none;
}
.dlg-window label {
    color: #e6edf3;
}
.dlg-window .dlg-title {
    color: #e6edf3;
    font-size: 13px;
    font-weight: bold;
}
.dlg-window .muted,
.dlg-window .hint,
.dlg-window .dlg-help,
.dlg-window .dlg-intro,
.dlg-window .dlg-status,
.dlg-window .dlg-hint-msg,
.dlg-window .dlg-empty {
    color: #8b98a5;
}
.dlg-window .accent { color: #39d98a; }

/* ---- cards / tiles ---------------------------------------------------- */
.dlg-window .dlg-card {
    background-color: #141c26;
    border: 1px solid #24313f;
    border-radius: 10px;
    padding: 10px 12px;
}
.dlg-window .dlg-list-card {
    background-color: #141c26;
    border: 1px solid #24313f;
    border-radius: 10px;
    padding: 6px;
}
.dlg-window .dlg-add-card {
    background-color: #141c26;
    border: 1px solid #24313f;
    border-radius: 10px;
    padding: 10px;
}
.dlg-window .dlg-table-card {
    background-color: #141c26;
    border: 1px solid #24313f;
    border-radius: 10px;
    padding: 4px;
}
.dlg-window .dlg-tile {
    background-color: #1b2532;
    border: 1px solid #24313f;
    border-radius: 8px;
    padding: 8px 10px;
}
.dlg-window .dlg-tile-title {
    color: #8b98a5;
    font-size: 11px;
    font-weight: bold;
}
.dlg-window .dlg-tile-value {
    color: #e6edf3;
    font-size: 12px;
    font-weight: bold;
}
.dlg-window .dlg-host {
    color: #e6edf3;
    font-size: 16px;
    font-weight: bold;
}
.dlg-window .dlg-section-title {
    color: #e6edf3;
    font-size: 13px;
    font-weight: bold;
}

/* ---- entries and buttons ---------------------------------------------- */
.dlg-window entry {
    background-color: #1b2632;
    background-image: none;
    color: #e6edf3;
    border: 1px solid #263547;
    border-radius: 8px;
    min-height: 28px;
    padding: 0 8px;
    box-shadow: none;
    font-size: 12px;
}
.dlg-window entry:focus {
    border-color: #2f6f4e;
}
.dlg-window entry selection {
    background-color: #2f6f4e;
    color: #f2f6fa;
}
.dlg-window button {
    background-color: #1b2632;
    background-image: none;
    color: #e6edf3;
    border: 1px solid #263547;
    border-radius: 8px;
    min-height: 28px;
    padding: 0 12px;
    box-shadow: none;
    text-shadow: none;
    font-size: 12px;
}
.dlg-window button:hover {
    background-color: #24313f;
}
.dlg-window button:active {
    background-color: #2b3b4e;
}
.dlg-window button:disabled {
    opacity: 0.45;
}
.dlg-window button.primary {
    background-color: #2aa76b;
    color: #04110a;
    border-color: #2aa76b;
    font-weight: bold;
}
.dlg-window button.primary:hover {
    background-color: #34b87a;
    border-color: #34b87a;
}
.dlg-window button.primary:active {
    background-color: #238a59;
}
.dlg-window button.danger-outline {
    background-color: #2a1414;
    border-color: #7a2e38;
    color: #ff5d5d;
}
.dlg-window button.danger-outline:hover {
    background-color: #34191a;
    border-color: #ff5d5d;
}
.dlg-window button.danger-outline:active {
    background-color: #3f1d1f;
}
.dlg-window button.dlg-flat {
    background-color: transparent;
    border-color: transparent;
    color: #8b98a5;
    padding: 0 6px;
    min-height: 24px;
}
.dlg-window button.dlg-flat:hover {
    background-color: #2a1414;
    color: #ff5d5d;
}
.dlg-window button.dlg-preset {
    background-color: #1b2532;
    color: #e6edf3;
    border: 1px solid #24313f;
    border-radius: 8px;
    min-height: 28px;
    padding: 0 11px;
    font-weight: normal;
}
.dlg-window button.dlg-preset:hover {
    background-color: #24313f;
}
.dlg-window button.dlg-preset.dlg-preset-selected {
    background-color: #1f3a2c;
    color: #39d98a;
    border-color: #2f6f4e;
}
.dlg-window button.dlg-th {
    background-color: #1b2532;
    background-image: none;
    color: #8b98a5;
    border: none;
    border-bottom: 1px solid #24313f;
    border-radius: 0;
    min-height: 30px;
    padding: 0 8px;
    font-size: 11px;
    font-weight: bold;
    box-shadow: none;
}
.dlg-window button.dlg-th:hover {
    background-color: #24313f;
    color: #e6edf3;
}
.dlg-window button.dlg-th label {
    color: inherit;
}

/* ---- check buttons ---------------------------------------------------- */
.dlg-window checkbutton {
    color: #e6edf3;
    padding: 0;
    min-height: 22px;
}
.dlg-window checkbutton.dlg-toggle {
    font-size: 13px;
    font-weight: bold;
}
.dlg-window checkbutton check {
    background-color: #1b2632;
    background-image: none;
    border: 1px solid #3a4b5e;
    border-radius: 4px;
    color: #04110a;
}
.dlg-window checkbutton check:hover {
    border-color: #39d98a;
}
.dlg-window checkbutton check:checked {
    background-color: #2aa76b;
    border-color: #2aa76b;
    color: #04110a;
}

/* ---- preset flow box -------------------------------------------------- */
.dlg-window flowbox.dlg-presets {
    background-color: transparent;
}
.dlg-window flowbox.dlg-presets > flowboxchild {
    background-color: transparent;
    padding: 0;
    margin: 0;
    border: none;
    border-radius: 0;
    min-width: 0;
    min-height: 0;
}
.dlg-window flowbox.dlg-presets > flowboxchild:hover,
.dlg-window flowbox.dlg-presets > flowboxchild:selected {
    background-color: transparent;
}

/* ---- lists ------------------------------------------------------------ */
.dlg-window scrolledwindow,
.dlg-window viewport,
.dlg-window list,
.dlg-window listbox {
    background-color: transparent;
    color: #e6edf3;
}
.dlg-window list.dlg-list > row,
.dlg-window listbox.dlg-list > row {
    background-color: transparent;
    padding: 0;
    margin-bottom: 2px;
    border: 1px solid transparent;
    border-radius: 7px;
}
.dlg-window list.dlg-list > row:hover,
.dlg-window listbox.dlg-list > row:hover {
    background-color: #1b2532;
}
.dlg-window list.dlg-list > row:selected,
.dlg-window listbox.dlg-list > row:selected {
    background-color: #1f3a2c;
    border-color: #2f6f4e;
}
.dlg-window list.dlg-proc-list > row,
.dlg-window listbox.dlg-proc-list > row {
    background-color: transparent;
    padding: 0;
    margin: 0;
    border: none;
    border-bottom: 1px solid #18222e;
    border-radius: 0;
}
.dlg-window list.dlg-proc-list > row:hover,
.dlg-window listbox.dlg-proc-list > row:hover {
    background-color: #1b2532;
}
.dlg-window list.dlg-proc-list > row:selected,
.dlg-window listbox.dlg-proc-list > row:selected {
    background-color: #1f3a2c;
}
.dlg-window scrollbar {
    background-color: transparent;
    border: none;
}
.dlg-window scrollbar trough,
.dlg-window scrollbar > range > trough {
    background-color: transparent;
    border: none;
}
.dlg-window scrollbar slider,
.dlg-window scrollbar > range > trough > slider {
    background-color: #3a5068;
    border: none;
    border-radius: 4px;
    min-width: 8px;
    min-height: 28px;
}
.dlg-window scrollbar slider:hover,
.dlg-window scrollbar > range > trough > slider:hover {
    background-color: #5b6b7c;
}

/* ---- typography / small pieces ---------------------------------------- */
.dlg-window .dlg-cell {
    padding: 5px 8px;
    font-size: 12px;
    color: #e6edf3;
}
.dlg-window .dlg-list-row {
    padding: 7px 10px;
}
.dlg-window .dlg-list-freq {
    color: #e6edf3;
    font-size: 13px;
}
.dlg-window .dlg-param-label {
    color: #e6edf3;
    font-size: 12px;
}
.dlg-window .dlg-help {
    font-size: 11px;
    color: #8b98a5;
}
.dlg-window .dlg-intro {
    font-size: 12px;
    color: #8b98a5;
}
.dlg-window .dlg-status {
    font-size: 11px;
    color: #8b98a5;
}
.dlg-window .dlg-status.dlg-status-error {
    color: #ff5d5d;
}
.dlg-window .dlg-status.dlg-status-ok {
    color: #39d98a;
}
.dlg-window .dlg-hint-msg {
    font-size: 11px;
    color: #8b98a5;
}
.dlg-window .dlg-hint-msg.dlg-hint-error {
    color: #ff5d5d;
}
.dlg-window .dlg-empty {
    font-size: 12px;
    color: #8b98a5;
}

/* ---- progress bars ---------------------------------------------------- */
.dlg-window progressbar {
    background-color: transparent;
}
.dlg-window progressbar > trough {
    background-color: #101821;
    min-height: 6px;
    border-radius: 3px;
    border: none;
}
.dlg-window progressbar > trough > progress {
    background-color: #39d98a;
    min-height: 6px;
    border-radius: 3px;
}
.dlg-window progressbar.dlg-bar-warn > trough > progress {
    background-color: #ffb020;
}
.dlg-window progressbar.dlg-bar-danger > trough > progress {
    background-color: #ff5d5d;
}
.dlg-window progressbar.dlg-bar-blue > trough > progress {
    background-color: #7cc4ff;
}
"""

_CSS_PROVIDERS: list = []
_CSS_DISPLAYS: list = []


def _ensure_css(widget: Gtk.Widget) -> None:
    """Install the module stylesheet once per display (scoped, non-fatal)."""
    try:
        display = widget.get_display()
    except Exception:  # noqa: BLE001
        display = None
    if display is None:
        return
    for existing in _CSS_DISPLAYS:
        if existing == display:
            return
    try:
        provider = Gtk.CssProvider()
        provider.load_from_data(_DIALOG_CSS)
        Gtk.StyleContext.add_provider_for_display(
            display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
    except Exception:  # noqa: BLE001
        return
    _CSS_PROVIDERS.append(provider)
    _CSS_DISPLAYS.append(display)


# ---------------------------------------------------------------------------
# Small GTK helpers
# ---------------------------------------------------------------------------
def _setup_window(
    win: Gtk.Window,
    parent,
    title: str,
    width: int,
    height: int,
    min_width: int = 0,
    min_height: int = 0,
    modal: bool = False,
) -> None:
    """Apply the shared dark window chrome (title bar, size, transient)."""
    win.set_title(title)
    win.add_css_class("dlg-window")
    if parent is not None:
        try:
            win.set_transient_for(parent)
        except Exception:  # noqa: BLE001
            pass
    win.set_modal(bool(modal))
    win.set_default_size(int(width), int(height))
    win.set_resizable(True)
    if min_width > 0 or min_height > 0:
        win.set_size_request(int(min_width), int(min_height))

    _ensure_css(win)

    header = Gtk.HeaderBar()
    try:
        header.set_decoration_layout(":close")
    except Exception:  # noqa: BLE001
        pass
    header.set_show_title_buttons(True)
    # Empty title widget: the title is shown once, left-aligned like the WPF
    # custom caption (otherwise GtkHeaderBar also centres the window title).
    header.set_title_widget(Gtk.Box())
    title_label = Gtk.Label(label=title)
    title_label.add_css_class("dlg-title")
    title_label.set_valign(Gtk.Align.CENTER)
    header.pack_start(title_label)
    win.set_titlebar(header)


def _attach_escape(win: Gtk.Window, callback: Callable[[], None]) -> None:
    controller = Gtk.EventControllerKey()

    def _on_key(_controller, keyval, _keycode, _state) -> bool:
        if keyval == Gdk.KEY_Escape:
            try:
                callback()
            except Exception:  # noqa: BLE001
                pass
            return True
        return False

    controller.connect("key-pressed", _on_key)
    win.add_controller(controller)


def _remove_child(container, child) -> None:
    """Remove *child* from a ListBox/FlowBox (works on older GTK 4 too)."""
    try:
        container.remove(child)
    except Exception:  # noqa: BLE001
        try:
            child.unparent()
        except Exception:  # noqa: BLE001
            pass


def _clear_children(container) -> None:
    while True:
        child = container.get_first_child()
        if child is None:
            break
        _remove_child(container, child)


def _select_all(entry: Gtk.Entry) -> None:
    try:
        entry.select_region(0, -1)
    except Exception:  # noqa: BLE001
        try:
            entry.set_position(-1)
        except Exception:  # noqa: BLE001
            pass


def _fmt_num(value: float) -> str:
    """Format a number like C# ``0.####`` with invariant culture."""
    try:
        text = f"{float(value):.4f}".rstrip("0").rstrip(".")
    except (TypeError, ValueError):
        return "0"
    if text in ("", "-0"):
        return "0"
    return text


# ===========================================================================
# 1) IgnoredFreqsDialog
# ===========================================================================
class IgnoredFreqsDialog(Gtk.Window):
    """Dark editor for frequencies scanned but never recorded.

    Parameters
    ----------
    parent:
        Optional parent window (used for ``set_transient_for``).
    freqs:
        Iterable of ignored frequencies in Hz.
    on_apply:
        Called with a sorted, duplicate-free ``list[int]`` (Hz) when the user
        clicks "Зберегти" (Apply).  "Скасувати" / Escape close without calling.
    """

    TITLE = "Пропущені частоти"
    INTRO = (
        "Ці частоти сканер і далі бачить на спектрі та перевіряє, "
        "але не створює для них нових записів."
    )
    EMPTY_TEXT = "Список порожній — жодна частота не пропускається."
    BAD_INPUT_HINT = "Введіть частоту в МГц, наприклад 91.4 або 105.300"

    def __init__(
        self,
        parent,
        freqs: Iterable[int],
        on_apply: Callable[[list[int]], None],
    ) -> None:
        super().__init__()
        self._on_apply = on_apply
        self._freqs: set[int] = set()
        self._rows_by_freq: dict[int, Gtk.ListBoxRow] = {}
        self.result_freqs: list[int] = []
        self.applied = False

        for value in freqs or []:
            freq = self._coerce_freq(value)
            if freq is not None:
                self._freqs.add(freq)

        _setup_window(
            self,
            parent,
            self.TITLE,
            width=470,
            height=540,
            min_width=400,
            min_height=430,
            modal=True,
        )

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        content.set_margin_top(14)
        content.set_margin_bottom(14)
        content.set_margin_start(14)
        content.set_margin_end(14)
        content.set_vexpand(True)
        root.append(content)

        intro = Gtk.Label(label=self.INTRO, xalign=0.0)
        intro.add_css_class("dlg-intro")
        intro.set_wrap(True)
        intro.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        intro.set_margin_bottom(10)
        content.append(intro)

        # ---- list card ----------------------------------------------------
        list_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        list_card.add_css_class("dlg-list-card")
        list_card.set_vexpand(True)
        list_card.set_hexpand(True)

        self._list = Gtk.ListBox()
        self._list.add_css_class("dlg-list")
        self._list.set_selection_mode(Gtk.SelectionMode.MULTIPLE)
        self._list.set_activate_on_single_click(False)
        self._list.set_valign(Gtk.Align.START)
        self._list.connect("row-activated", self._on_row_activated)

        list_key = Gtk.EventControllerKey()
        list_key.connect("key-pressed", self._on_list_key)
        self._list.add_controller(list_key)

        self._scrolled = Gtk.ScrolledWindow()
        self._scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._scrolled.set_vexpand(True)
        self._scrolled.set_hexpand(True)
        self._scrolled.set_child(self._list)

        self._empty_label = Gtk.Label(label=self.EMPTY_TEXT)
        self._empty_label.add_css_class("dlg-empty")
        self._empty_label.set_wrap(True)
        self._empty_label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self._empty_label.set_justify(Gtk.Justification.CENTER)
        self._empty_label.set_xalign(0.5)
        self._empty_label.set_yalign(0.5)
        self._empty_label.set_halign(Gtk.Align.FILL)
        self._empty_label.set_valign(Gtk.Align.FILL)
        self._empty_label.set_margin_top(14)
        self._empty_label.set_margin_bottom(14)
        self._empty_label.set_margin_start(14)
        self._empty_label.set_margin_end(14)

        overlay = Gtk.Overlay()
        overlay.set_vexpand(True)
        overlay.set_hexpand(True)
        overlay.set_child(self._scrolled)
        overlay.add_overlay(self._empty_label)
        list_card.append(overlay)
        content.append(list_card)

        # ---- add-frequency card ------------------------------------------
        add_card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        add_card.add_css_class("dlg-add-card")
        add_card.set_margin_top(10)

        input_label = Gtk.Label(label="Частота, МГц")
        input_label.add_css_class("hint")
        input_label.set_valign(Gtk.Align.CENTER)
        add_card.append(input_label)

        self._entry = Gtk.Entry()
        self._entry.set_hexpand(True)
        self._entry.set_placeholder_text("91.4 або 105.300")
        self._entry.set_tooltip_text("Наприклад: 91.4 або 105.300")
        self._entry.connect("activate", self._on_entry_activate)
        add_card.append(self._entry)

        self._add_btn = Gtk.Button(label="Додати")
        self._add_btn.add_css_class("primary")
        self._add_btn.set_valign(Gtk.Align.CENTER)
        self._add_btn.connect("clicked", lambda *_args: self._add_from_input())
        add_card.append(self._add_btn)
        content.append(add_card)

        # ---- hint line ----------------------------------------------------
        self._hint_label = Gtk.Label(label="", xalign=0.0)
        self._hint_label.add_css_class("dlg-hint-msg")
        self._hint_label.set_wrap(True)
        self._hint_label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self._hint_label.set_margin_top(8)
        self._hint_label.set_margin_start(2)
        self._hint_label.set_margin_end(2)
        content.append(self._hint_label)

        # ---- footer -------------------------------------------------------
        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        footer.set_margin_top(12)

        self._clear_btn = Gtk.Button(label="Очистити все")
        self._clear_btn.add_css_class("danger-outline")
        self._clear_btn.set_halign(Gtk.Align.START)
        self._clear_btn.connect("clicked", lambda *_args: self._clear_all())
        footer.append(self._clear_btn)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        actions.set_hexpand(True)
        actions.set_halign(Gtk.Align.END)

        cancel_btn = Gtk.Button(label="Скасувати")
        cancel_btn.set_size_request(88, -1)
        cancel_btn.connect("clicked", lambda *_args: self.close())
        actions.append(cancel_btn)

        save_btn = Gtk.Button(label="Зберегти")
        save_btn.add_css_class("primary")
        save_btn.set_size_request(96, -1)
        save_btn.connect("clicked", lambda *_args: self._apply())
        actions.append(save_btn)
        footer.append(actions)
        content.append(footer)

        self.set_child(root)

        _attach_escape(self, self.close)

        self._focus_once = False
        self.connect("map", self._on_map)

        # Populate sorted rows.
        for freq in sorted(self._freqs):
            row = self._make_row(freq)
            self._rows_by_freq[freq] = row
            self._list.append(row)

        self._refresh_state()

    # ------------------------------------------------------------------ API
    @staticmethod
    def _coerce_freq(value) -> int | None:
        if isinstance(value, bool) or value is None:
            return None
        try:
            freq = int(value)
        except (TypeError, ValueError, OverflowError):
            return None
        if freq <= 0:
            return None
        return freq

    @staticmethod
    def _format_mhz(freq: int) -> str:
        return f"{freq / 1_000_000.0:.4f} МГц"

    # ------------------------------------------------------------- UI helpers
    def _on_map(self, *_args) -> None:
        if self._focus_once:
            return
        self._focus_once = True

        def _focus() -> bool:
            try:
                self._entry.grab_focus()
                # GtkListBox may auto-select its first row while it briefly
                # holds focus during mapping; start with no row highlighted.
                self._list.unselect_all()
            except Exception:  # noqa: BLE001
                pass
            return False

        GLib.idle_add(_focus)

    def _make_row(self, freq: int) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        row.freq = int(freq)
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        box.add_css_class("dlg-list-row")

        label = Gtk.Label(label=self._format_mhz(freq), xalign=0.0)
        label.add_css_class("dlg-list-freq")
        label.set_hexpand(True)
        label.set_ellipsize(Pango.EllipsizeMode.END)
        box.append(label)

        remove_btn = Gtk.Button(label="✕")
        remove_btn.add_css_class("dlg-flat")
        remove_btn.set_tooltip_text("Видалити цю частоту")
        remove_btn.set_valign(Gtk.Align.CENTER)
        remove_btn.set_focusable(False)
        try:
            remove_btn.set_cursor_from_name("pointer")
        except Exception:  # noqa: BLE001
            pass
        remove_btn.connect("clicked", lambda _b, f=int(freq): self._remove_freq(f))
        box.append(remove_btn)

        row.set_child(box)
        return row

    def _scroll_to_row(self, row: Gtk.ListBoxRow) -> None:
        def _do() -> bool:
            try:
                adj = self._scrolled.get_vadjustment()
                ok, rect = row.compute_bounds(self._list)
                if not ok or rect is None:
                    return False
                top = float(rect.get_y())
                bottom = top + float(rect.get_height())
                page = adj.get_page_size()
                value = adj.get_value()
                if top < value:
                    adj.set_value(top)
                elif bottom > value + page:
                    adj.set_value(max(0.0, bottom - page))
            except Exception:  # noqa: BLE001
                pass
            return False

        GLib.idle_add(_do)

    # ----------------------------------------------------------- hint/state
    def _default_hint(self) -> str:
        count = len(self._freqs)
        return f"Пропущено частот: {count}" if count else ""

    def _set_hint_text(self, text: str) -> None:
        self._hint_label.set_text(text)

    def _refresh_state(self) -> None:
        count = len(self._freqs)
        self._empty_label.set_visible(count == 0)
        self._list.set_visible(count > 0)
        self._clear_btn.set_sensitive(count > 0)
        current = self._hint_label.get_text()
        if not current or current.startswith("Пропущено"):
            self._set_hint_text(self._default_hint())

    def _update_hint(self, text: str) -> None:
        self._hint_label.remove_css_class("dlg-hint-error")
        if text:
            text = f"{text}  У списку: {len(self._freqs)}."
        else:
            text = self._default_hint()
        self._set_hint_text(text)
        self._refresh_state()

    def _show_error_hint(self, text: str) -> None:
        self._hint_label.add_css_class("dlg-hint-error")
        self._set_hint_text(text)

    # ------------------------------------------------------------- actions
    def _on_entry_activate(self, *_args) -> None:
        self._add_from_input()

    def _add_from_input(self) -> None:
        text = self._entry.get_text().strip().replace(",", ".")
        freq: int | None = None
        if text:
            try:
                mhz = float(text)
            except ValueError:
                mhz = float("nan")
            if math.isfinite(mhz) and 0.0 < mhz <= 9000.0:
                freq = int(round(mhz * 1_000_000.0))
        if freq is None or freq <= 0:
            self._update_hint(self.BAD_INPUT_HINT)
            self._entry.grab_focus()
            _select_all(self._entry)
            return
        if freq in self._freqs:
            self._update_hint("Така частота вже у списку")
            _select_all(self._entry)
            return

        row = self._make_row(freq)
        self._freqs.add(freq)
        self._rows_by_freq[freq] = row
        ordered = sorted(self._freqs)
        self._list.insert(row, ordered.index(freq))
        self._list.select_row(row)
        self._entry.set_text("")
        # Keep focus in the entry so several frequencies can be typed in a row.
        self._entry.grab_focus()
        self._update_hint(f"Додано {self._format_mhz(freq)}")
        self._scroll_to_row(row)

    def _remove_freq(self, freq: int) -> None:
        row = self._rows_by_freq.pop(freq, None)
        if row is None:
            return
        self._freqs.discard(freq)
        _remove_child(self._list, row)
        self._update_hint(f"Видалено {self._format_mhz(freq)}")

    def _on_row_activated(self, _listbox, row) -> None:
        freq = getattr(row, "freq", None)
        if freq is not None:
            self._remove_freq(int(freq))

    def _on_list_key(self, _controller, keyval, _keycode, _state) -> bool:
        if keyval in (Gdk.KEY_Delete, Gdk.KEY_KP_Delete):
            self._remove_selected()
            return True
        return False

    def _remove_selected(self) -> None:
        rows = self._list.get_selected_rows()
        if not rows:
            return
        selected = list(rows)
        for row in selected:
            freq = getattr(row, "freq", None)
            if freq is not None:
                self._freqs.discard(int(freq))
                self._rows_by_freq.pop(int(freq), None)
            _remove_child(self._list, row)
        self._update_hint(f"Видалено частот: {len(selected)}")

    def _clear_all(self) -> None:
        for row in list(self._rows_by_freq.values()):
            _remove_child(self._list, row)
        self._rows_by_freq.clear()
        self._freqs.clear()
        try:
            self._list.select_row(None)
        except Exception:  # noqa: BLE001
            pass
        self._update_hint("Список очищено.")

    def _apply(self) -> None:
        freqs = sorted(int(f) for f in self._freqs)
        try:
            self._on_apply(list(freqs))
        except Exception as exc:  # noqa: BLE001
            self._show_error_hint(f"Не вдалося застосувати: {exc}")
            return
        self.result_freqs = freqs
        self.applied = True
        self.close()


# ===========================================================================
# 2) RecordFilterDialog
# ===========================================================================
RECORD_FILTER_DEFAULTS: dict = {
    "voice_enabled": True,
    "voice_std_db": 3.2,
    "voice_jitter_db": 1.8,
    "voice_window_ms": 320.0,
    "weak_enabled": True,
    "weak_min_corr": 0.10,
    "weak_min_share": 0.50,
    "weak_window_ms": 760.0,
    "weak_max_peak": 0.30,
    "weak_min_std_db": 1.2,
    "weak_wait_ms": 1300.0,
    "weak_min_level_dbfs": 0.0,
    "tone_enabled": True,
    "tone_purity": 0.94,
    "tone_flatness": 0.025,
    "confirm_percent": 33,
}

# Same ranges as server/core/app/analysis.py (_RECORD_FILTER_RANGES).
_RF_RANGES: dict[str, tuple[float, float]] = {
    "voice_std_db": (0.5, 12.0),
    "voice_jitter_db": (0.2, 10.0),
    "voice_window_ms": (100.0, 1500.0),
    "weak_min_corr": (0.0, 0.95),
    "weak_min_share": (0.0, 1.0),
    "weak_window_ms": (300.0, 2000.0),
    "weak_max_peak": (0.02, 1.0),
    "weak_min_std_db": (0.0, 8.0),
    "weak_wait_ms": (300.0, 5000.0),
    "weak_min_level_dbfs": (-80.0, 0.0),
    "tone_purity": (0.5, 0.999),
    "tone_flatness": (0.001, 0.3),
    "confirm_percent": (10.0, 90.0),
}
_RF_BOOL_KEYS = ("voice_enabled", "weak_enabled", "tone_enabled")
_RF_FLOAT_KEYS = (
    "voice_std_db",
    "voice_jitter_db",
    "voice_window_ms",
    "weak_min_corr",
    "weak_min_share",
    "weak_window_ms",
    "weak_max_peak",
    "weak_min_std_db",
    "weak_wait_ms",
    "weak_min_level_dbfs",
    "tone_purity",
    "tone_flatness",
)
# Order used when validating fields (matches WPF ReadFilter).
_RF_READ_ORDER = (
    "voice_std_db",
    "voice_jitter_db",
    "voice_window_ms",
    "weak_min_corr",
    "weak_min_share",
    "weak_window_ms",
    "weak_max_peak",
    "weak_min_std_db",
    "weak_wait_ms",
    "weak_min_level_dbfs",
    "tone_purity",
    "tone_flatness",
    "confirm_percent",
)
_RF_BUILTIN_LABELS = {
    "weak_am": "Слабкий AM (8 дБ)",
    "sensitive": "Чутливий",
    "balanced": "Збалансований",
    "strict": "Суворий",
}
_RF_RESERVED_NAMES = ("Слабкий AM (8 дБ)", "Чутливий", "Збалансований", "Суворий")


def _rf_bool(raw, default: bool) -> bool:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)):
        return bool(raw)
    text = str(raw).strip().lower() if raw is not None else ""
    if text in ("1", "true", "yes", "on", "так"):
        return True
    if text in ("0", "false", "no", "off", "ні"):
        return False
    return default


def _normalize_record_filter(data, base: dict | None = None) -> dict:
    """Merge *data* over defaults and clamp/convert all fields.

    Mirrors ``normalize_record_filter`` in ``server/core/app/analysis.py`` and
    always returns a fresh dict with all 16 keys (bools, rounded floats and an
    int for ``confirm_percent``), in the canonical key order.
    """
    source = base if isinstance(base, dict) else RECORD_FILTER_DEFAULTS
    merged: dict = {}
    for key, default in RECORD_FILTER_DEFAULTS.items():
        merged[key] = source.get(key, default) if isinstance(source, dict) else default
    if isinstance(data, dict):
        for key in RECORD_FILTER_DEFAULTS:
            if key in data and data[key] is not None:
                merged[key] = data[key]

    out: dict = {}
    for key in _RF_BOOL_KEYS:
        out[key] = _rf_bool(merged.get(key), bool(RECORD_FILTER_DEFAULTS[key]))
    for key, (lo, hi) in _RF_RANGES.items():
        raw = merged.get(key)
        try:
            if isinstance(raw, bool):
                raise ValueError("bool is not a number")
            if isinstance(raw, (int, float)):
                value = float(raw)
            else:
                value = float(str(raw).strip().replace(",", "."))
        except (TypeError, ValueError, OverflowError):
            value = float(RECORD_FILTER_DEFAULTS[key])
        if not math.isfinite(value):
            value = float(RECORD_FILTER_DEFAULTS[key])
        value = max(float(lo), min(float(hi), value))
        out[key] = round(value, 4)
    raw_confirm = merged.get("confirm_percent", RECORD_FILTER_DEFAULTS["confirm_percent"])
    try:
        if isinstance(raw_confirm, bool):
            raise ValueError("bool is not a number")
        if isinstance(raw_confirm, (int, float)):
            confirm_value = float(raw_confirm)
        else:
            confirm_value = float(str(raw_confirm).strip().replace(",", "."))
        confirm = int(round(confirm_value)) if math.isfinite(confirm_value) else 33
    except (TypeError, ValueError, OverflowError):
        confirm = 33
    lo_c, hi_c = _RF_RANGES["confirm_percent"]
    out["confirm_percent"] = int(max(lo_c, min(hi_c, confirm)))
    # Canonical key order.
    return {key: out[key] for key in RECORD_FILTER_DEFAULTS}


class _PresetItem:
    __slots__ = ("kind", "key", "label", "filter")

    def __init__(self, kind: str, key: str, label: str, filter_dict: dict) -> None:
        self.kind = kind          # "builtin" | "custom"
        self.key = key
        self.label = label
        self.filter = filter_dict


class _Field:
    __slots__ = ("label", "entry", "min", "max", "is_int")

    def __init__(self, label: str, entry: Gtk.Entry, lo: float, hi: float, is_int: bool = False) -> None:
        self.label = label
        self.entry = entry
        self.min = lo
        self.max = hi
        self.is_int = is_int


class RecordFilterDialog(Gtk.Window):
    """Editor for the recording filter ("Фільтр запису").

    ``on_apply(filter_dict)`` is called by "Застосувати" with all 16 filter
    keys; the dialog closes on success.  ``on_save_preset(name, filter_dict)``
    and ``on_delete_preset(name)`` are called by the preset buttons; the local
    preset list is updated immediately after the callbacks return.
    """

    TITLE = "Фільтр запису"
    INTRO = (
        "Що вважати сигналом і записувати. Більші пороги — суворіше: менше хибних записів, "
        "але можна пропустити слабкий сигнал. Зміни діють одразу після «Застосувати» "
        "(для нових перевірок каналів)."
    )
    ENTRY_WIDTH = 68

    def __init__(
        self,
        parent,
        filter_data: dict,
        builtins: dict[str, dict],
        presets: dict[str, dict],
        on_apply: Callable[[dict], None],
        on_save_preset: Callable[[str, dict], None],
        on_delete_preset: Callable[[str], None],
    ) -> None:
        super().__init__()
        self._on_apply = on_apply
        self._on_save_preset = on_save_preset
        self._on_delete_preset = on_delete_preset

        self._initial = _normalize_record_filter(filter_data)
        self._builtins: dict[str, dict] = {}
        for key, value in (builtins or {}).items():
            if isinstance(value, dict):
                self._builtins[str(key)] = _normalize_record_filter(value)
        self._presets: dict[str, dict] = {}
        for key, value in (presets or {}).items():
            if not isinstance(value, dict):
                continue
            name = str(key).strip()[:40]
            if name:
                self._presets[name] = _normalize_record_filter(value)

        self._fields: dict[str, _Field] = {}
        self._preset_items: list[_PresetItem] = []
        self._preset_buttons: list[tuple[Gtk.Button, _PresetItem]] = []
        self._selected_preset: _PresetItem | None = None
        self._modified = False
        self._loading = False

        self.applied_filter: dict | None = None
        self.applied = False

        _setup_window(
            self,
            parent,
            self.TITLE,
            width=780,
            height=650,
            min_width=720,
            min_height=520,
            modal=True,
        )

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        # ---- scrollable body ---------------------------------------------
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        body.set_margin_top(10)
        body.set_margin_bottom(6)
        body.set_margin_start(14)
        body.set_margin_end(14)
        body.set_hexpand(True)

        intro = Gtk.Label(label=self.INTRO, xalign=0.0)
        intro.add_css_class("dlg-intro")
        intro.set_wrap(True)
        intro.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        intro.set_margin_bottom(8)
        intro.set_hexpand(True)
        body.append(intro)

        body.append(self._build_presets_card())

        columns = Gtk.Grid()
        columns.set_column_homogeneous(True)
        columns.set_column_spacing(14)
        columns.set_hexpand(True)

        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        left.set_hexpand(True)
        left.append(self._build_voice_card())
        left.append(self._build_tone_card())
        left.append(self._build_general_card())

        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        right.set_hexpand(True)
        right.append(self._build_weak_card())

        columns.attach(left, 0, 0, 1, 1)
        columns.attach(right, 1, 0, 1, 1)
        body.append(columns)

        scroll = Gtk.ScrolledWindow()
        # Always show a classic (non-overlay) vertical scrollbar: the form is
        # taller than the compact default window, and the bar makes that
        # discoverable.
        try:
            scroll.set_overlay_scrolling(False)
        except Exception:  # noqa: BLE001
            pass
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.ALWAYS)
        scroll.set_vexpand(True)
        scroll.set_hexpand(True)
        scroll.set_child(body)
        root.append(scroll)

        # ---- bottom bar ---------------------------------------------------
        bottom = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        bottom.set_margin_top(4)
        bottom.set_margin_bottom(12)
        bottom.set_margin_start(14)
        bottom.set_margin_end(14)

        self._status = Gtk.Label(label="", xalign=0.0)
        self._status.add_css_class("dlg-status")
        self._status.set_wrap(True)
        self._status.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self._status.set_hexpand(True)
        self._status.set_valign(Gtk.Align.CENTER)
        self._status.set_margin_end(12)
        bottom.append(self._status)

        reset_btn = Gtk.Button(label="Скинути зміни")
        reset_btn.set_valign(Gtk.Align.CENTER)
        reset_btn.connect("clicked", lambda *_args: self._reset_changes())
        bottom.append(reset_btn)

        apply_btn = Gtk.Button(label="Застосувати")
        apply_btn.add_css_class("primary")
        apply_btn.set_size_request(130, -1)
        apply_btn.set_valign(Gtk.Align.CENTER)
        apply_btn.connect("clicked", lambda *_args: self._apply_clicked())
        bottom.append(apply_btn)

        close_btn = Gtk.Button(label="Закрити")
        close_btn.set_valign(Gtk.Align.CENTER)
        close_btn.set_margin_start(2)
        close_btn.connect("clicked", lambda *_args: self.close())
        bottom.append(close_btn)

        root.append(bottom)
        self.set_child(root)

        _attach_escape(self, self.close)

        # Initial state: load filter, build presets, select matching preset.
        self._load_filter(self._initial)
        self._rebuild_presets()
        self._select_matching_preset()

    # ------------------------------------------------------------ properties
    @property
    def latest_presets(self) -> dict[str, dict]:
        """Current custom presets (name -> filter copy)."""
        return {name: dict(value) for name, value in self._presets.items()}

    # --------------------------------------------------------------- layout
    @staticmethod
    def _make_card(content_widget: Gtk.Widget) -> Gtk.Box:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        card.add_css_class("dlg-card")
        card.set_hexpand(True)
        card.set_margin_bottom(8)
        card.append(content_widget)
        return card

    def _build_presets_card(self) -> Gtk.Box:
        stack = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)

        title = Gtk.Label(label="Набори (пресети)", xalign=0.0)
        title.add_css_class("dlg-section-title")
        stack.append(title)

        self._state_label = Gtk.Label(label="", xalign=0.0)
        self._state_label.add_css_class("hint")
        self._state_label.set_valign(Gtk.Align.CENTER)
        self._state_label.set_ellipsize(Pango.EllipsizeMode.END)
        self._state_label.set_max_width_chars(34)
        self._state_label.set_margin_start(4)
        self._state_label.set_margin_end(4)

        self._preset_flow = Gtk.FlowBox()
        self._preset_flow.add_css_class("dlg-presets")
        self._preset_flow.set_selection_mode(Gtk.SelectionMode.NONE)
        self._preset_flow.set_homogeneous(False)
        self._preset_flow.set_max_children_per_line(7)
        self._preset_flow.set_min_children_per_line(1)
        self._preset_flow.set_column_spacing(6)
        self._preset_flow.set_row_spacing(4)
        self._preset_flow.set_valign(Gtk.Align.START)
        self._preset_flow.set_halign(Gtk.Align.FILL)
        self._preset_flow.set_hexpand(True)
        self._preset_flow.set_margin_top(4)
        self._preset_flow.set_margin_bottom(4)
        stack.append(self._preset_flow)

        name_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        name_row.set_margin_top(2)

        name_label = Gtk.Label(label="Своя назва:")
        name_label.add_css_class("hint")
        name_label.set_valign(Gtk.Align.CENTER)
        name_row.append(name_label)

        self._name_entry = Gtk.Entry()
        self._name_entry.set_placeholder_text("Назва власного набору (до 40 символів)")
        self._name_entry.set_tooltip_text("Назва власного набору (до 40 символів)")
        self._name_entry.set_width_chars(24)
        self._name_entry.set_max_width_chars(40)
        self._name_entry.set_size_request(230, -1)
        self._name_entry.set_valign(Gtk.Align.CENTER)
        self._name_entry.connect("activate", lambda *_args: self._save_preset())
        name_row.append(self._name_entry)

        self._save_preset_btn = Gtk.Button(label="Зберегти як свій")
        self._save_preset_btn.set_valign(Gtk.Align.CENTER)
        self._save_preset_btn.connect("clicked", lambda *_args: self._save_preset())
        name_row.append(self._save_preset_btn)

        self._delete_btn = Gtk.Button(label="Видалити")
        self._delete_btn.add_css_class("danger-outline")
        self._delete_btn.set_valign(Gtk.Align.CENTER)
        self._delete_btn.connect("clicked", lambda *_args: self._delete_preset())
        name_row.append(self._delete_btn)

        stack.append(name_row)
        return self._make_card(stack)

    def _make_param_grid(self) -> Gtk.Grid:
        grid = Gtk.Grid()
        grid.set_row_spacing(6)
        grid.set_margin_top(4)
        grid.set_hexpand(True)
        return grid

    def _add_param_row(
        self,
        grid: Gtk.Grid,
        row: int,
        key: str,
        label: str,
        help_text: str,
        lo: float,
        hi: float,
        is_int: bool = False,
    ) -> None:
        """Add one parameter: label + right-aligned entry on top, help below.

        The Windows dialog puts the help text in a third column; at the
        compact GTK dialog width the help wraps beneath the label so it stays
        readable and the cards keep a reasonable height.
        """
        tip = f"{label}: від {_fmt_num(lo)} до {_fmt_num(hi)}. {help_text}"

        row_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        row_box.set_hexpand(True)
        row_box.set_margin_top(5)

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        lbl = Gtk.Label(label=label, xalign=0.0)
        lbl.add_css_class("dlg-param-label")
        lbl.set_hexpand(True)
        lbl.set_ellipsize(Pango.EllipsizeMode.END)
        lbl.set_valign(Gtk.Align.CENTER)
        lbl.set_tooltip_text(tip)
        top.append(lbl)

        entry = Gtk.Entry()
        entry.set_alignment(1.0)
        entry.set_width_chars(5)
        entry.set_max_width_chars(8)
        entry.set_size_request(self.ENTRY_WIDTH, -1)
        entry.set_halign(Gtk.Align.END)
        entry.set_valign(Gtk.Align.CENTER)
        entry.set_tooltip_text(tip)
        entry.connect("changed", self._on_entry_changed)
        top.append(entry)
        row_box.append(top)

        hp = Gtk.Label(label=help_text, xalign=0.0)
        hp.add_css_class("dlg-help")
        hp.set_wrap(True)
        hp.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        hp.set_hexpand(True)
        hp.set_tooltip_text(tip)
        row_box.append(hp)

        grid.attach(row_box, 0, row, 1, 1)
        self._fields[key] = _Field(label, entry, float(lo), float(hi), bool(is_int))

    def _make_section(
        self,
        toggle: Gtk.CheckButton,
        title: str,
        hint_text: str,
        fields: Gtk.Widget,
    ) -> Gtk.Box:
        stack = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        toggle.set_label(title)
        toggle.add_css_class("dlg-toggle")
        toggle.connect("toggled", self._on_toggle)
        stack.append(toggle)

        hint = Gtk.Label(label=hint_text, xalign=0.0)
        hint.add_css_class("dlg-help")
        hint.set_wrap(True)
        hint.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        hint.set_hexpand(True)
        hint.set_margin_start(22)
        hint.set_margin_top(2)
        stack.append(hint)
        stack.append(fields)
        return self._make_card(stack)

    @staticmethod
    def _make_titled_section(title: str, hint_text: str, fields: Gtk.Widget) -> Gtk.Box:
        stack = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        title_lbl = Gtk.Label(label=title, xalign=0.0)
        title_lbl.add_css_class("dlg-section-title")
        stack.append(title_lbl)

        hint = Gtk.Label(label=hint_text, xalign=0.0)
        hint.add_css_class("dlg-help")
        hint.set_wrap(True)
        hint.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        hint.set_hexpand(True)
        hint.set_margin_top(2)
        stack.append(hint)
        stack.append(fields)
        return RecordFilterDialog._make_card(stack)

    def _build_voice_card(self) -> Gtk.Box:
        grid = self._make_param_grid()
        self._add_param_row(
            grid, 0, "voice_std_db", "Глибина модуляції, дБ",
            "наскільки має «гуляти» гучність; більше — суворіше", 0.5, 12.0,
        )
        self._add_param_row(
            grid, 1, "voice_jitter_db", "Дрижання гучності, дБ",
            "швидкі стрибки гучності між 20-мс кадрами; більше — суворіше", 0.2, 10.0,
        )
        self._add_param_row(
            grid, 2, "voice_window_ms", "Вікно аналізу, мс",
            "скільки мс історії гучності враховувати (100–1500)", 100.0, 1500.0,
        )
        self._voice_check = Gtk.CheckButton()
        return self._make_section(
            self._voice_check,
            "Записувати голос / музику (чіткий сигнал)",
            "Модуляція гучності в такт складам — сильні та середні станції.",
            grid,
        )

    def _build_tone_card(self) -> Gtk.Box:
        grid = self._make_param_grid()
        self._add_param_row(
            grid, 0, "tone_purity", "Частка енергії в піку",
            "мінімум енергії в одній лінії (0.5–0.999); ближче до 1 — суворіше", 0.5, 0.999,
        )
        self._add_param_row(
            grid, 1, "tone_flatness", "Спектральна плоскість",
            "максимум «розмазаності» спектру (0.001–0.3); менше — суворіше", 0.001, 0.3,
        )
        self._tone_check = Gtk.CheckButton()
        return self._make_section(
            self._tone_check,
            "Записувати тон / несучу (CW, бекон, тест-тон)",
            "Майже чиста синусоїда: несуча, морзянка, тестовий тон.",
            grid,
        )

    def _build_general_card(self) -> Gtk.Box:
        grid = self._make_param_grid()
        self._add_param_row(
            grid, 0, "confirm_percent", "Частка блоків, %",
            "скільки блоків мають бути сигналом (33 % ≈ 1/3); більше — суворіше",
            10.0, 90.0, is_int=True,
        )
        return self._make_titled_section(
            "Загальне",
            "Спільне для всіх типів: коли починати запис і коли його продовжувати.",
            grid,
        )

    def _build_weak_card(self) -> Gtk.Box:
        grid = self._make_param_grid()
        self._add_param_row(
            grid, 0, "weak_min_corr", "Поріг кореляції",
            "середня синхронність обвідних підсмуг 300–3600 Гц; більше — суворіше", 0.0, 0.95,
        )
        self._add_param_row(
            grid, 1, "weak_min_share", "Частка пар",
            "яка частка пар підсмуг має кореляцію ≥ 0.15; більше — суворіше", 0.0, 1.0,
        )
        self._add_param_row(
            grid, 2, "weak_window_ms", "Вікно аналізу, мс",
            "довжина вікна спостереження (300–2000)", 300.0, 2000.0,
        )
        self._add_param_row(
            grid, 3, "weak_max_peak", "Макс. домінування лінії",
            "якщо одна вузька лінія займає більшу частку — не рахувати голосом", 0.02, 1.0,
        )
        self._add_param_row(
            grid, 4, "weak_min_std_db", "Залишкова модуляція, дБ",
            "мінімальна глибина модуляції підсмуг; більше — суворіше", 0.0, 8.0,
        )
        self._add_param_row(
            grid, 5, "weak_wait_ms", "Макс. очікування, мс",
            "скільки чекати підтвердження (більше — чутливіше, але повільніше сканування)",
            300.0, 5000.0,
        )
        self._add_param_row(
            grid, 6, "weak_min_level_dbfs", "Мін. рівень звуку, dBFS",
            "0 — без ліміту; напр. −30 не записує тихі канали зі слабким сигналом", -80.0, 0.0,
        )
        self._weak_check = Gtk.CheckButton()
        return self._make_section(
            self._weak_check,
            "Записувати слабкий голос у шумі",
            "Голос тоне в статиці, але підсмуги 300–3600 Гц модулюються разом (як на 91.5 МГц). "
            "Найчутливіший детектор — і головне джерело хибних записів на порожніх каналах.",
            grid,
        )

    # ------------------------------------------------------------ presets UI
    @staticmethod
    def _builtin_label(key: str) -> str:
        return _RF_BUILTIN_LABELS.get(key, key)

    def _rebuild_presets(self) -> None:
        self._preset_items = []
        self._preset_buttons = []
        for key in ("weak_am", "sensitive", "balanced", "strict"):
            filter_value = self._builtins.get(key)
            if filter_value is not None:
                self._preset_items.append(
                    _PresetItem("builtin", key, self._builtin_label(key),
                                _normalize_record_filter(filter_value))
                )
        for key in sorted(self._presets.keys(), key=lambda name: name.casefold()):
            self._preset_items.append(
                _PresetItem("custom", key, key, _normalize_record_filter(self._presets[key]))
            )

        flow = self._preset_flow
        _clear_children(flow)
        for item in self._preset_items:
            btn = Gtk.Button(label=item.label)
            btn.add_css_class("dlg-preset")
            btn.set_tooltip_text(item.label)
            btn.set_valign(Gtk.Align.CENTER)
            try:
                btn.set_cursor_from_name("pointer")
            except Exception:  # noqa: BLE001
                pass
            btn.connect("clicked", lambda _b, it=item: self._select_preset(it, True))
            flow.append(btn)
            self._preset_buttons.append((btn, item))
        flow.append(self._state_label)
        self._update_preset_buttons()

    def _update_preset_buttons(self) -> None:
        for btn, item in self._preset_buttons:
            if item is self._selected_preset:
                btn.add_css_class("dlg-preset-selected")
            else:
                btn.remove_css_class("dlg-preset-selected")

    def _update_state_label(self) -> None:
        name = self._selected_preset.label if self._selected_preset is not None else "Свій набір"
        text = f"{name} — змінено (ще не збережено)" if self._modified else name
        self._state_label.set_text(text)
        self._state_label.set_tooltip_text(text)
        is_custom = self._selected_preset is not None and self._selected_preset.kind == "custom"
        self._delete_btn.set_sensitive(is_custom)

    def _select_preset(self, item: _PresetItem, load_values: bool) -> None:
        self._selected_preset = item
        if load_values:
            self._load_filter(item.filter)
            self._modified = False
        self._update_preset_buttons()
        self._update_state_label()

    def _select_matching_preset(self) -> None:
        self._selected_preset = None
        for item in self._preset_items:
            if self._filters_equal(item.filter, self._initial):
                self._selected_preset = item
                break
        self._modified = self._selected_preset is None
        self._update_preset_buttons()
        self._update_state_label()

    @staticmethod
    def _filters_equal(a: dict, b: dict) -> bool:
        def near(x, y) -> bool:
            return abs(float(x) - float(y)) < 1e-4

        for key in _RF_BOOL_KEYS:
            if bool(a.get(key)) != bool(b.get(key)):
                return False
        for key in _RF_FLOAT_KEYS:
            if not near(a.get(key, 0.0), b.get(key, 0.0)):
                return False
        return int(a.get("confirm_percent", 0)) == int(b.get("confirm_percent", 0))

    # --------------------------------------------------------- load / read
    def _load_filter(self, filter_dict: dict) -> None:
        f = _normalize_record_filter(filter_dict)
        previous = self._loading
        self._loading = True
        try:
            self._voice_check.set_active(bool(f["voice_enabled"]))
            self._weak_check.set_active(bool(f["weak_enabled"]))
            self._tone_check.set_active(bool(f["tone_enabled"]))
            for key in _RF_READ_ORDER:
                self._fields[key].entry.set_text(_fmt_num(f[key]))
        finally:
            self._loading = previous

    def _try_field(self, key: str) -> float | None:
        field = self._fields[key]
        text = (field.entry.get_text() or "").strip().replace(",", ".")
        try:
            value = float(text)
        except ValueError:
            value = float("nan")
        if not text or not math.isfinite(value):
            self._show_error(f"«{field.label}»: введи число")
            field.entry.grab_focus()
            _select_all(field.entry)
            return None
        if value < field.min - 1e-9 or value > field.max + 1e-9:
            self._show_error(
                f"«{field.label}»: допустимо від {_fmt_num(field.min)} до {_fmt_num(field.max)}"
            )
            field.entry.grab_focus()
            _select_all(field.entry)
            return None
        return value

    def _read_filter(self) -> dict | None:
        values: dict[str, float] = {}
        for key in _RF_READ_ORDER:
            value = self._try_field(key)
            if value is None:
                return None
            values[key] = value
        raw = {
            "voice_enabled": bool(self._voice_check.get_active()),
            "weak_enabled": bool(self._weak_check.get_active()),
            "tone_enabled": bool(self._tone_check.get_active()),
        }
        for key in _RF_FLOAT_KEYS:
            raw[key] = values[key]
        raw["confirm_percent"] = values["confirm_percent"]
        return _normalize_record_filter(raw)

    # -------------------------------------------------------------- events
    def _on_toggle(self, _check) -> None:
        self._on_any_edited()

    def _on_entry_changed(self, _entry) -> None:
        self._on_any_edited()

    def _on_any_edited(self) -> None:
        if self._loading:
            return
        self._modified = True
        self._update_state_label()

    # ------------------------------------------------------------- status
    def _show_error(self, message: str) -> None:
        self._status.remove_css_class("dlg-status-ok")
        self._status.add_css_class("dlg-status-error")
        self._status.set_text(message)

    def _show_ok(self, message: str) -> None:
        self._status.remove_css_class("dlg-status-error")
        self._status.add_css_class("dlg-status-ok")
        self._status.set_text(message)

    def _clear_status(self) -> None:
        self._status.remove_css_class("dlg-status-error")
        self._status.remove_css_class("dlg-status-ok")
        self._status.set_text("")

    # ------------------------------------------------------------ actions
    def _reset_changes(self) -> None:
        self._load_filter(self._initial)
        self._modified = False
        self._select_matching_preset()
        self._clear_status()

    def _apply_clicked(self) -> None:
        filter_dict = self._read_filter()
        if filter_dict is None:
            return
        try:
            self._on_apply(filter_dict)
        except Exception as exc:  # noqa: BLE001
            self._show_error(f"Не вдалося застосувати: {exc}")
            return
        self.applied_filter = filter_dict
        self.applied = True
        self.close()

    def _save_preset(self) -> None:
        name = (self._name_entry.get_text() or "").strip()
        if not name:
            self._show_error("Вкажи назву свого набору")
            self._name_entry.grab_focus()
            return
        if len(name) > 40:
            name = name[:40]
        if name in _RF_RESERVED_NAMES:
            self._show_error("Ця назва зарезервована для вбудованого набору — вибери іншу")
            self._name_entry.grab_focus()
            return
        filter_dict = self._read_filter()
        if filter_dict is None:
            return
        try:
            self._on_save_preset(name, filter_dict)
        except Exception as exc:  # noqa: BLE001
            self._show_error(f"Не вдалося зберегти набір: {exc}")
            return
        self._presets[name] = _normalize_record_filter(filter_dict)
        self._selected_preset = None
        self._modified = False
        self._rebuild_presets()
        item = next(
            (p for p in self._preset_items if p.kind == "custom" and p.key == name), None
        )
        if item is not None:
            self._select_preset(item, load_values=False)
        self._update_state_label()
        self._name_entry.set_text("")
        self._show_ok(f"Набір «{name}» збережено. Щоб він діяв, натисни «Застосувати».")

    def _delete_preset(self) -> None:
        if self._selected_preset is None or self._selected_preset.kind != "custom":
            return
        name = self._selected_preset.key
        try:
            self._on_delete_preset(name)
        except Exception as exc:  # noqa: BLE001
            self._show_error(f"Не вдалося видалити набір: {exc}")
            return
        self._presets.pop(name, None)
        self._selected_preset = None
        self._rebuild_presets()
        fallback = next(
            (p for p in self._preset_items if p.kind == "builtin" and p.key == "balanced"), None
        )
        if fallback is None and self._preset_items:
            fallback = self._preset_items[0]
        if fallback is not None:
            self._select_preset(fallback, load_values=True)
        else:
            self._update_state_label()
        self._show_ok(f"Набір «{name}» видалено")


# ===========================================================================
# 3) TaskManagerWindow
# ===========================================================================
# Fixed column widths (total incl. CSS padding, like WPF GridView columns).
_IDX_PID = 0
_IDX_NAME = 1
_IDX_CPU = 2
_IDX_MEM = 3
_IDX_DISK = 4
_IDX_NET = 5
_PROC_COLUMNS = (
    ("PID", 60, False),
    ("Процес", 100, True),
    ("ЦП %", 60, False),
    ("Пам'ять", 146, False),
    ("Диск", 166, False),
    ("Мережа", 172, False),
)
_NET_HINT = "Мережа процесу вимірюється лише для SDR Scan Server; для інших процесів — «—»"
_ANDROID_NOTE = "Android показує лише процеси застосунку"
_FOOTER_BASE = _NET_HINT + ". Натисніть на заголовок стовпця, щоб змінити сортування."


def _num(value, default: float = 0.0) -> float:
    if isinstance(value, bool) or value is None:
        return default
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(result):
        return default
    return result


def _int(value, default: int = 0) -> int:
    if isinstance(value, bool) or value is None:
        return default
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(result):
        return default
    try:
        return int(result)
    except (OverflowError, ValueError):
        return default


def _opt_num(value) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(result):
        return None
    return result


def _clean_text(value) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _cmp(a, b) -> int:
    return (a > b) - (a < b)


def _format_os(os_name: str) -> str:
    value = (os_name or "").strip()
    if not value:
        return "—"
    low = value.lower()
    if low == "windows":
        return "Windows"
    if low == "linux":
        return "Linux"
    if low == "android":
        return "Android"
    return value


def _format_bytes(num_bytes: int) -> str:
    if num_bytes <= 0:
        return "0 МБ"
    gb = num_bytes / 1073741824.0
    if gb >= 1.0:
        return f"{gb:.2f} ГБ"
    return f"{num_bytes / 1048576.0:.1f} МБ"


class _ProcessRow:
    """Plain data holder for one server process (persisted across polls)."""

    __slots__ = (
        "pid", "name", "cpu_percent", "mem_bytes", "mem_percent",
        "disk_read_mbps", "disk_write_mbps", "net_rx_mbps", "net_tx_mbps",
    )

    def __init__(self, pid: int) -> None:
        self.pid = int(pid)
        self.name = "—"
        self.cpu_percent = 0.0
        self.mem_bytes = 0
        self.mem_percent = 0.0
        self.disk_read_mbps = 0.0
        self.disk_write_mbps = 0.0
        self.net_rx_mbps = None
        self.net_tx_mbps = None

    @property
    def net_total(self) -> float | None:
        if self.net_rx_mbps is None and self.net_tx_mbps is None:
            return None
        return float(self.net_rx_mbps or 0.0) + float(self.net_tx_mbps or 0.0)

    def update_from(self, info: dict) -> None:
        self.name = _clean_text(info.get("name")) or "—"
        self.cpu_percent = _num(info.get("cpu_percent"))
        self.mem_bytes = max(0, _int(info.get("mem_bytes")))
        self.mem_percent = _num(info.get("mem_percent"))
        self.disk_read_mbps = _num(info.get("disk_read_mbps"))
        self.disk_write_mbps = _num(info.get("disk_write_mbps"))
        self.net_rx_mbps = _opt_num(info.get("net_rx_mbps"))
        self.net_tx_mbps = _opt_num(info.get("net_tx_mbps"))


class TaskManagerWindow(Gtk.Window):
    """Non-modal server task manager polling ``GET {base_url}/api/system``.

    Polling starts when the window is mapped (first shown), repeats every
    1.5 s via a GLib timeout and fetches JSON in a daemon thread (4 s HTTP
    timeout).  Results are marshalled to the GTK main loop with
    ``GLib.idle_add`` and polling stops on close/destroy.
    """

    TITLE = "Диспетчер задач сервера"
    POLL_INTERVAL_MS = 1500
    HTTP_TIMEOUT_S = 4.0

    def __init__(self, parent, base_url: str) -> None:
        super().__init__()
        self._base_url = self._normalize_base_url(base_url)

        # Polling state.
        self._destroyed = False
        self._poll_source_id: int | None = None
        self._idle_id: int | None = None
        self._in_flight = False
        self._generation = 0
        self._has_snapshot = False
        self._last_success = ""

        # Data state.
        self._rows_by_pid: dict[int, _ProcessRow] = {}
        self._widget_rows: dict[int, tuple[Gtk.ListBoxRow, list[Gtk.Label]]] = {}
        self._sort_column = _IDX_CPU
        self._sort_desc = True
        self._os_name = ""

        _setup_window(
            self,
            parent,
            self.TITLE,
            width=980,
            height=600,
            min_width=760,
            min_height=480,
            modal=False,
        )

        self._build_ui()

        _attach_escape(self, self.close)
        self.connect("map", self._on_map)
        self.connect("close-request", self._on_close_request)
        # Newer GTK releases no longer emit "destroy"; hide/unrealize cover
        # both closing and destruction there, and map restarts polling if the
        # same window is presented again.
        self.connect("hide", self._on_hide)
        self.connect("unrealize", self._on_hide)
        self.connect("destroy", self._on_destroy)

    # ---------------------------------------------------------------- helpers
    @staticmethod
    def _normalize_base_url(base_url: str | None) -> str:
        url = str(base_url or "").strip().rstrip("/")
        if url and not url.lower().startswith("http"):
            url = "http://" + url
        return url

    # ---------------------------------------------------------------- layout
    def _build_ui(self) -> None:
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        content.set_margin_top(14)
        content.set_margin_bottom(14)
        content.set_margin_start(14)
        content.set_margin_end(14)
        content.set_vexpand(True)
        content.set_hexpand(True)
        root.append(content)

        content.append(self._build_summary_card())
        content.append(self._build_table_card())

        self._footer_label = Gtk.Label(label=_FOOTER_BASE, xalign=0.0)
        self._footer_label.add_css_class("hint")
        self._footer_label.set_wrap(True)
        self._footer_label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self._footer_label.set_margin_top(8)
        self._footer_label.set_margin_start(2)
        self._footer_label.set_margin_end(2)
        content.append(self._footer_label)

        self.set_child(root)

    def _build_summary_card(self) -> Gtk.Box:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        card.add_css_class("dlg-card")
        card.set_margin_bottom(10)

        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)

        host_stack = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        host_stack.set_hexpand(True)

        self._host_label = Gtk.Label(label="Сервер", xalign=0.0)
        self._host_label.add_css_class("dlg-host")
        self._host_label.set_ellipsize(Pango.EllipsizeMode.END)
        self._host_label.set_max_width_chars(40)
        host_stack.append(self._host_label)

        self._meta_label = Gtk.Label(label="ОС: — · Ядра: — · Процесів: —", xalign=0.0)
        self._meta_label.add_css_class("hint")
        self._meta_label.set_wrap(True)
        self._meta_label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self._meta_label.set_hexpand(True)
        host_stack.append(self._meta_label)
        head.append(host_stack)

        self._status_label = Gtk.Label(label="завантаження…", xalign=1.0)
        self._status_label.add_css_class("dlg-status")
        self._status_label.set_valign(Gtk.Align.CENTER)
        self._status_label.set_halign(Gtk.Align.END)
        self._status_label.set_tooltip_text("GET /api/system · опитування кожні 1.5 с")
        head.append(self._status_label)
        card.append(head)

        tiles = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        tiles.set_homogeneous(True)
        tiles.set_margin_top(10)

        self._cpu_value = Gtk.Label(label="—", xalign=0.0)
        self._cpu_bar = self._make_bar()
        tiles.append(self._make_tile("ЦП", self._cpu_value, self._cpu_bar))

        self._ram_value = Gtk.Label(label="—", xalign=0.0)
        self._ram_bar = self._make_bar()
        tiles.append(self._make_tile("Пам'ять", self._ram_value, self._ram_bar))

        self._net_value = Gtk.Label(label="↓ — · ↑ —", xalign=0.0)
        tiles.append(self._make_tile("Мережа сервера, Мбіт/с", self._net_value, None))

        self._disk_value = Gtk.Label(label="Чит. — · Зап. —", xalign=0.0)
        tiles.append(self._make_tile("Диск сервера, МБ/с", self._disk_value, None))

        card.append(tiles)
        return card

    @staticmethod
    def _make_bar() -> Gtk.ProgressBar:
        bar = Gtk.ProgressBar()
        bar.set_show_text(False)
        bar.set_fraction(0.0)
        bar.set_hexpand(True)
        bar.set_valign(Gtk.Align.END)
        bar.set_margin_top(7)
        return bar

    @staticmethod
    def _make_tile(title: str, value_label: Gtk.Label, bar: Gtk.ProgressBar | None) -> Gtk.Box:
        tile = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        tile.add_css_class("dlg-tile")
        tile.set_hexpand(True)

        title_label = Gtk.Label(label=title, xalign=0.0)
        title_label.add_css_class("dlg-tile-title")
        title_label.set_margin_bottom(3)
        title_label.set_ellipsize(Pango.EllipsizeMode.END)
        tile.append(title_label)

        value_label.add_css_class("dlg-tile-value")
        value_label.set_ellipsize(Pango.EllipsizeMode.END)
        value_label.set_max_width_chars(26)
        tile.append(value_label)

        if bar is not None:
            tile.append(bar)
        return tile

    def _build_table_card(self) -> Gtk.Box:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        card.add_css_class("dlg-table-card")
        card.set_vexpand(True)
        card.set_hexpand(True)

        header = Gtk.Grid()
        header.set_column_spacing(0)
        header.set_hexpand(True)
        self._header_labels: list[Gtk.Label] = []
        self._header_buttons: list[Gtk.Button] = []

        for col, (title, width, expand) in enumerate(_PROC_COLUMNS):
            btn = Gtk.Button()
            btn.add_css_class("dlg-th")
            btn.set_halign(Gtk.Align.FILL)
            btn.set_hexpand(bool(expand))
            btn.set_size_request(int(width), -1)
            btn.set_tooltip_text("Натисніть, щоб змінити сортування")
            try:
                btn.set_cursor_from_name("pointer")
            except Exception:  # noqa: BLE001
                pass
            lbl = Gtk.Label(label=title, xalign=0.0)
            lbl.set_hexpand(True)
            lbl.set_halign(Gtk.Align.FILL)
            lbl.set_ellipsize(Pango.EllipsizeMode.END)
            btn.set_child(lbl)
            btn.connect("clicked", lambda _b, c=col: self._on_header_clicked(c))
            header.attach(btn, col, 0, 1, 1)
            self._header_buttons.append(btn)
            self._header_labels.append(lbl)
        self._update_header_labels()
        card.append(header)

        self._list = Gtk.ListBox()
        self._list.add_css_class("dlg-proc-list")
        self._list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self._list.set_activate_on_single_click(False)
        self._list.set_sort_func(self._sort_func)

        self._scrolled = Gtk.ScrolledWindow()
        self._scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._scrolled.set_vexpand(True)
        self._scrolled.set_hexpand(True)
        self._scrolled.set_child(self._list)

        self._empty_label = Gtk.Label(label="Завантаження даних сервера…")
        self._empty_label.add_css_class("dlg-empty")
        self._empty_label.set_wrap(True)
        self._empty_label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self._empty_label.set_justify(Gtk.Justification.CENTER)
        self._empty_label.set_xalign(0.5)
        self._empty_label.set_yalign(0.5)
        self._empty_label.set_halign(Gtk.Align.FILL)
        self._empty_label.set_valign(Gtk.Align.FILL)
        self._empty_label.set_margin_top(24)
        self._empty_label.set_margin_bottom(24)
        self._empty_label.set_margin_start(24)
        self._empty_label.set_margin_end(24)
        self._empty_label.set_can_focus(False)

        overlay = Gtk.Overlay()
        overlay.set_vexpand(True)
        overlay.set_hexpand(True)
        overlay.set_child(self._scrolled)
        overlay.add_overlay(self._empty_label)
        card.append(overlay)
        return card

    # ------------------------------------------------------------ polling
    def _on_map(self, *_args) -> None:
        if self._destroyed:
            return
        if self._poll_source_id is not None:
            return
        if not self._has_snapshot:
            self._empty_label.set_text("Завантаження даних сервера…")
            self._empty_label.set_visible(True)
        self._kick_fetch()
        self._poll_source_id = GLib.timeout_add(self.POLL_INTERVAL_MS, self._poll_tick)

    def _poll_tick(self) -> bool:
        if self._destroyed:
            self._poll_source_id = None
            return False
        self._kick_fetch()
        return True

    def _kick_fetch(self) -> None:
        if self._destroyed or self._in_flight:
            return
        if not self._base_url:
            self._apply_error()
            return
        self._in_flight = True
        generation = self._generation
        try:
            worker = threading.Thread(
                target=self._fetch_worker,
                args=(generation,),
                name="sdrscan-taskmanager",
                daemon=True,
            )
            worker.start()
        except Exception:  # noqa: BLE001
            self._in_flight = False
            self._apply_error()

    def _fetch_worker(self, generation: int) -> None:
        snapshot = None
        error: str | None = None
        try:
            request = urllib.request.Request(
                f"{self._base_url}/api/system",
                headers={"Accept": "application/json"},
            )
            with urllib.request.urlopen(request, timeout=self.HTTP_TIMEOUT_S) as response:
                raw = response.read()
            data = json.loads(raw.decode("utf-8", errors="replace"))
            if isinstance(data, dict):
                snapshot = data
            else:
                error = "invalid response"
        except Exception as exc:  # noqa: BLE001
            error = str(exc)
        if self._destroyed or generation != self._generation:
            return
        try:
            self._idle_id = GLib.idle_add(self._on_fetch_done, generation, snapshot, error)
        except Exception:  # noqa: BLE001
            pass

    def _on_fetch_done(self, generation: int, snapshot, error) -> bool:
        if generation != self._generation:
            return False
        self._idle_id = None
        self._in_flight = False
        if self._destroyed:
            return False
        if snapshot is not None and error is None:
            try:
                self._apply_snapshot(snapshot)
            except Exception:  # noqa: BLE001
                self._apply_error()
        else:
            self._apply_error()
        return False

    def _stop_polling(self, *_args) -> None:
        """Stop the GLib timer and ignore any result still in flight."""
        self._generation += 1
        self._in_flight = False
        source_id = self._poll_source_id
        self._poll_source_id = None
        if source_id is not None:
            try:
                GLib.source_remove(source_id)
            except Exception:  # noqa: BLE001
                pass
        idle_id = self._idle_id
        self._idle_id = None
        if idle_id is not None:
            try:
                GLib.source_remove(idle_id)
            except Exception:  # noqa: BLE001
                pass

    def _on_close_request(self, *_args) -> bool:
        """Closing hides the window and stops polling.

        We keep the GTK window object alive instead of letting GTK destroy it:
        the main client keeps a reference to the window and calls ``present()``
        again next time, while a destroyed Gtk.Window cannot be shown again.
        Showing it again emits ``map``, which restarts polling.  Real
        destruction stops polling for good.
        """
        self._stop_polling()
        try:
            self.set_visible(False)
        except Exception:  # noqa: BLE001
            pass
        return True

    def _on_hide(self, *_args) -> None:
        """Window hidden/unrealized/destroyed: stop polling until mapped again."""
        self._stop_polling()

    def _on_destroy(self, *_args) -> None:
        self._destroyed = True
        self._stop_polling()

    # ------------------------------------------------------ snapshot -> UI
    def _apply_snapshot(self, snapshot: dict) -> None:
        self._has_snapshot = True
        self._last_success = time.strftime("%H:%M:%S")
        self._status_label.remove_css_class("dlg-status-error")
        self._status_label.set_text("оновлено " + self._last_success)
        self._status_label.set_tooltip_text("GET /api/system · опитування кожні 1.5 с")
        self._list.set_opacity(1.0)

        os_raw = snapshot.get("os")
        os_name = os_raw.strip() if isinstance(os_raw, str) else _clean_text(os_raw)
        self._os_name = os_name
        android = os_name.lower() == "android"

        raw_processes = snapshot.get("processes")
        processes = raw_processes if isinstance(raw_processes, list) else []
        count = self._update_processes(processes)

        hostname = _clean_text(snapshot.get("hostname")) or "—"
        self._host_label.set_text(hostname)
        self._host_label.set_tooltip_text(hostname)

        meta = (
            f"ОС: {_format_os(os_name)} · Ядра: {_int(snapshot.get('cpu_count'))} · "
            f"Процесів: {count}"
        )
        if android:
            meta += " · " + _ANDROID_NOTE
        self._meta_label.set_text(meta)
        self._footer_label.set_text(
            _NET_HINT + ". " + _ANDROID_NOTE + ". Натисніть на заголовок стовпця, щоб змінити сортування."
            if android else _FOOTER_BASE
        )

        cpu_percent = _num(snapshot.get("cpu_percent"))
        self._cpu_value.set_text(f"{cpu_percent:.1f}%")
        self._cpu_value.set_tooltip_text(f"{cpu_percent:.1f}%")
        if cpu_percent >= 90.0:
            cpu_color = "dlg-bar-danger"
        elif cpu_percent >= 75.0:
            cpu_color = "dlg-bar-warn"
        else:
            cpu_color = None
        self._set_bar(self._cpu_bar, cpu_percent, cpu_color)

        mem_total = max(0, _int(snapshot.get("mem_total")))
        mem_used = max(0, _int(snapshot.get("mem_used")))
        mem_percent = _num(snapshot.get("mem_percent"))
        if mem_total >= 1073741824:
            used_text = f"{mem_used / 1073741824.0:.2f}"
        else:
            used_text = f"{mem_used / 1048576.0:.1f}"
        ram_text = f"{used_text} / {_format_bytes(mem_total)} · {mem_percent:.1f}%"
        self._ram_value.set_text(ram_text)
        self._ram_value.set_tooltip_text(ram_text)
        if mem_percent >= 90.0:
            ram_color = "dlg-bar-danger"
        elif mem_percent >= 80.0:
            ram_color = "dlg-bar-warn"
        else:
            ram_color = "dlg-bar-blue"
        self._set_bar(self._ram_bar, mem_percent, ram_color)

        net_rx = _num(snapshot.get("net_rx_mbps"))
        net_tx = _num(snapshot.get("net_tx_mbps"))
        self._net_value.set_text(f"↓ {net_rx:.2f} · ↑ {net_tx:.2f}")
        self._net_value.set_tooltip_text(f"↓ {net_rx:.2f} · ↑ {net_tx:.2f} Мбіт/с")

        disk_read = _num(snapshot.get("disk_read_mbps"))
        disk_write = _num(snapshot.get("disk_write_mbps"))
        self._disk_value.set_text(f"Чит. {disk_read:.2f} · Зап. {disk_write:.2f}")
        self._disk_value.set_tooltip_text(f"Чит. {disk_read:.2f} · Зап. {disk_write:.2f} МБ/с")

    def _apply_error(self) -> None:
        stale = self._has_snapshot and bool(self._last_success)
        self._status_label.add_css_class("dlg-status-error")
        if stale:
            self._status_label.set_text(
                f"Немає звʼязку з сервером · останні дані {self._last_success}"
            )
        else:
            self._status_label.set_text("Немає звʼязку з сервером…")
        self._status_label.set_tooltip_text("GET /api/system · повторна спроба кожні 1.5 с")

        if not stale:
            self._list.set_opacity(1.0)
            if not self._base_url:
                self._empty_label.set_text(
                    "Немає звʼязку з сервером…\nАдресу сервера не вказано."
                )
            else:
                self._empty_label.set_text(
                    "Немає звʼязку з сервером…\n"
                    "Не вдається отримати GET /api/system. Повторна спроба…"
                )
            self._empty_label.set_visible(True)
        else:
            self._list.set_opacity(0.55)

    @staticmethod
    def _set_bar(bar: Gtk.ProgressBar, percent: float, color_class: str | None) -> None:
        clamped = max(0.0, min(100.0, _num(percent)))
        bar.set_fraction(clamped / 100.0)
        for cls in ("dlg-bar-warn", "dlg-bar-danger", "dlg-bar-blue"):
            bar.remove_css_class(cls)
        if color_class:
            bar.add_css_class(color_class)

    # -------------------------------------------------- process rows / sort
    def _update_processes(self, processes: list) -> int:
        seen: dict[int, _ProcessRow] = {}
        for info in processes:
            if not isinstance(info, dict):
                continue
            pid = _int(info.get("pid"), 0)
            if pid in seen:
                continue
            proc = self._rows_by_pid.get(pid)
            if proc is None:
                proc = _ProcessRow(pid)
                self._rows_by_pid[pid] = proc
            proc.update_from(info)
            seen[pid] = proc

        # Drop rows for processes that disappeared.
        for pid in list(self._rows_by_pid.keys()):
            if pid not in seen:
                self._rows_by_pid.pop(pid, None)
                widget_row = self._widget_rows.pop(pid, None)
                if widget_row is not None:
                    _remove_child(self._list, widget_row[0])

        # Create widgets for new processes; update existing rows in place.
        for pid, proc in seen.items():
            entry = self._widget_rows.get(pid)
            if entry is None:
                row, labels = self._make_process_row(proc)
                entry = (row, labels)
                self._widget_rows[pid] = entry
                self._list.append(row)
            self._fill_process_row(entry[1], proc)

        self._resort_rows()

        if not seen:
            self._empty_label.set_text("Сервер не повернув жодного процесу.")
            self._empty_label.set_visible(True)
        else:
            self._empty_label.set_visible(False)
        return len(seen)

    def _make_process_row(self, proc: _ProcessRow) -> tuple[Gtk.ListBoxRow, list[Gtk.Label]]:
        row = Gtk.ListBoxRow()
        row.proc = proc
        grid = Gtk.Grid()
        grid.set_column_spacing(0)
        grid.set_hexpand(True)
        labels: list[Gtk.Label] = []
        for col, (_title, width, expand) in enumerate(_PROC_COLUMNS):
            lbl = Gtk.Label(xalign=0.0)
            lbl.add_css_class("dlg-cell")
            lbl.set_size_request(int(width), -1)
            lbl.set_ellipsize(Pango.EllipsizeMode.END)
            lbl.set_max_width_chars(10)
            if expand:
                lbl.set_hexpand(True)
                lbl.set_halign(Gtk.Align.FILL)
            grid.attach(lbl, col, 0, 1, 1)
            labels.append(lbl)
        row.set_child(grid)
        return row, labels

    @staticmethod
    def _fill_process_row(labels: list[Gtk.Label], proc: _ProcessRow) -> None:
        pid_lbl, name_lbl, cpu_lbl, mem_lbl, disk_lbl, net_lbl = labels
        pid_lbl.set_text(str(proc.pid))
        name_lbl.set_text(proc.name)
        name_lbl.set_tooltip_text(proc.name)
        cpu_lbl.set_text(f"{proc.cpu_percent:.1f}")
        mem_text = f"{proc.mem_bytes / 1048576.0:.1f} МБ · {proc.mem_percent:.1f}%"
        mem_lbl.set_text(mem_text)
        mem_lbl.set_tooltip_text(mem_text)
        disk_text = f"R {proc.disk_read_mbps:.2f} · W {proc.disk_write_mbps:.2f} МБ/с"
        disk_lbl.set_text(disk_text)
        disk_lbl.set_tooltip_text(disk_text)
        if proc.net_rx_mbps is None and proc.net_tx_mbps is None:
            net_text = "—"
        else:
            rx = "—" if proc.net_rx_mbps is None else f"{proc.net_rx_mbps:.2f}"
            tx = "—" if proc.net_tx_mbps is None else f"{proc.net_tx_mbps:.2f}"
            net_text = f"↓ {rx} · ↑ {tx} Мбіт/с"
        net_lbl.set_text(net_text)
        net_lbl.set_tooltip_text(_NET_HINT)

    def _compare_rows(self, a: _ProcessRow, b: _ProcessRow) -> int:
        col = self._sort_column
        desc = self._sort_desc
        if col == _IDX_NET:
            a_net = a.net_total
            b_net = b.net_total
            if a_net is None and b_net is None:
                c = 0
            elif a_net is None:
                return 1           # null network always last
            elif b_net is None:
                return -1
            elif desc:
                c = _cmp(b_net, a_net)
            else:
                c = _cmp(a_net, b_net)
        else:
            if col == _IDX_PID:
                c = _cmp(a.pid, b.pid)
            elif col == _IDX_NAME:
                c = _cmp(a.name.casefold(), b.name.casefold())
            elif col == _IDX_CPU:
                c = _cmp(a.cpu_percent, b.cpu_percent)
            elif col == _IDX_MEM:
                c = _cmp(a.mem_bytes, b.mem_bytes)
            elif col == _IDX_DISK:
                c = _cmp(a.disk_read_mbps + a.disk_write_mbps,
                         b.disk_read_mbps + b.disk_write_mbps)
            else:
                c = _cmp(a.cpu_percent, b.cpu_percent)
            if desc:
                c = -c
        if c != 0:
            return c

        # Deterministic tie-breakers keep rows from jumping between polls.
        c = _cmp(b.cpu_percent, a.cpu_percent)
        if c != 0:
            return c
        c = _cmp(b.mem_bytes, a.mem_bytes)
        if c != 0:
            return c
        c = _cmp(a.name.casefold(), b.name.casefold())
        if c != 0:
            return c
        return _cmp(a.pid, b.pid)

    def _sort_func(self, row_a: Gtk.ListBoxRow, row_b: Gtk.ListBoxRow) -> int:
        proc_a = getattr(row_a, "proc", None)
        proc_b = getattr(row_b, "proc", None)
        if proc_a is None or proc_b is None:
            return 0
        try:
            return int(self._compare_rows(proc_a, proc_b))
        except Exception:  # noqa: BLE001
            return 0

    def _resort_rows(self) -> None:
        try:
            adj = self._scrolled.get_vadjustment()
            offset = float(adj.get_value())
        except Exception:  # noqa: BLE001
            adj = None
            offset = 0.0
        self._list.invalidate_sort()
        if adj is not None and offset > 0.0:
            def _restore() -> bool:
                if self._destroyed:
                    return False
                try:
                    upper = float(adj.get_upper())
                    page = float(adj.get_page_size())
                    adj.set_value(min(offset, max(0.0, upper - page)))
                except Exception:  # noqa: BLE001
                    pass
                return False

            GLib.idle_add(_restore)

    def _update_header_labels(self) -> None:
        for col, (title, _width, _expand) in enumerate(_PROC_COLUMNS):
            if col == self._sort_column:
                suffix = " ▼" if self._sort_desc else " ▲"
            else:
                suffix = ""
            self._header_labels[col].set_text(title + suffix)

    def _on_header_clicked(self, col: int) -> None:
        if self._sort_column == col:
            self._sort_desc = not self._sort_desc
        else:
            self._sort_column = col
            self._sort_desc = col != _IDX_NAME  # text ascending, numeric descending
        self._update_header_labels()
        self._resort_rows()
