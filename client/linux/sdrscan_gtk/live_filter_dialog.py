# SPDX-License-Identifier: GPL-3.0-or-later
"""GTK dialog for the user-defined live Spectrum filter."""
from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk  # noqa: E402

import audio_filter as af  # noqa: E402
import live_filter as live_audio_filter  # noqa: E402


def _fmt(value: float) -> str:
    return f"{float(value):.3f}".rstrip("0").rstrip(".") or "0"


def _parse(text: str, fallback: float) -> float:
    try:
        value = float(str(text).strip().replace(",", "."))
    except (TypeError, ValueError):
        return fallback
    if value != value or abs(value) == float("inf"):
        return fallback
    return value


def _strength_label(value: float) -> str:
    level = "м’яко" if value < 0.34 else "середньо" if value < 0.67 else "сильно"
    return f"сила: {level} ({int(round(value * 100))}%)"


def open_live_filter_dialog(parent, current_settings: dict, on_change, on_close) -> Gtk.Window:
    base = af.normalize_settings(current_settings)
    win = Gtk.Window(title="Користувацький фільтр звуку (Live)")
    win.set_transient_for(parent)
    win.set_modal(True)
    win.set_default_size(470, 720)
    win.set_resizable(True)

    root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    root.set_margin_top(10)
    root.set_margin_bottom(10)
    root.set_margin_start(12)
    root.set_margin_end(12)

    title = Gtk.Label(label="ФІЛЬТР ЗВУКУ ДЛЯ ЖИВОГО ПРОСЛУХОВУВАННЯ", xalign=0)
    title.add_css_class("section-title")
    root.append(title)
    note = Gtk.Label(
        label="Зміни застосовуються одразу до живого звуку Live у вкладці «Спектр». "
              "Записи на сервері та сканер не змінюються.",
        xalign=0,
    )
    note.add_css_class("hint")
    note.set_wrap(True)
    root.append(note)

    scroll = Gtk.ScrolledWindow()
    scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    scroll.set_vexpand(True)
    panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
    panel.set_margin_end(6)

    preset_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    preset_row.append(Gtk.Label(label="Пресет"))
    preset_dd = Gtk.DropDown.new_from_strings([p[1] for p in af.PRESETS])
    preset_dd.set_hexpand(True)
    preset_row.append(preset_dd)
    panel.append(preset_row)

    band_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    band_row.append(Gtk.Label(label="HP, Гц"))
    hp_entry = Gtk.Entry()
    hp_entry.set_width_chars(6)
    band_row.append(hp_entry)
    band_row.append(Gtk.Label(label="LP, Гц"))
    lp_entry = Gtk.Entry()
    lp_entry.set_width_chars(6)
    band_row.append(lp_entry)
    panel.append(band_row)

    notch50 = Gtk.CheckButton(label="Notch 50 Гц + гармоніки (100/150/200)")
    notch60 = Gtk.CheckButton(label="Notch 60 Гц + гармоніки (120/180/240)")
    declick = Gtk.CheckButton(label="Видалення тріскоту (de-click)")
    panel.append(notch50)
    panel.append(notch60)
    panel.append(declick)

    tone_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    tone_check = Gtk.CheckButton(label="Вузький notch")
    tone_row.append(tone_check)
    tone_hz = Gtk.Entry()
    tone_hz.set_width_chars(6)
    tone_hz.set_tooltip_text("Частота тону, Гц")
    tone_row.append(tone_hz)
    tone_row.append(Gtk.Label(label="Гц  Q"))
    tone_q = Gtk.Entry()
    tone_q.set_width_chars(4)
    tone_q.set_tooltip_text("Добротність notch (10…60; більше — вужче)")
    tone_row.append(tone_q)
    panel.append(tone_row)

    panel.append(Gtk.Separator())

    denoise = Gtk.CheckButton(label="Шумозаглушення (STFT-гейт)")
    panel.append(denoise)
    strength_label = Gtk.Label(label="", xalign=0)
    strength_label.add_css_class("accent")
    panel.append(strength_label)
    strength_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0.0, 1.0, 0.05)
    strength_scale.set_draw_value(False)
    strength_scale.set_hexpand(True)
    panel.append(strength_scale)
    caps = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, homogeneous=True)
    for text in ("м’яко", "середньо", "сильно"):
        lab = Gtk.Label(label=text)
        lab.add_css_class("hint")
        caps.append(lab)
    panel.append(caps)

    panel.append(Gtk.Separator())

    agc = Gtk.CheckButton(label="AGC / нормалізатор гучності")
    panel.append(agc)
    agc_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    agc_row.append(Gtk.Label(label="Ціль, dBFS"))
    agc_target = Gtk.Entry()
    agc_target.set_width_chars(6)
    agc_row.append(agc_target)
    panel.append(agc_row)

    panel.append(Gtk.Separator())
    eq_title = Gtk.Label(label="Еквалайзер, ±12 дБ", xalign=0)
    eq_title.add_css_class("hint")
    panel.append(eq_title)
    eq_scales: list[Gtk.Scale] = []
    eq_labels: list[Gtk.Label] = []
    for label_text in af.EQ_LABELS:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        lab = Gtk.Label(label=label_text)
        lab.add_css_class("hint")
        lab.set_size_request(28, -1)
        row.append(lab)
        scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, -12.0, 12.0, 1.0)
        scale.set_draw_value(False)
        scale.set_hexpand(True)
        row.append(scale)
        val = Gtk.Label(label="+0", xalign=1)
        val.add_css_class("accent")
        val.set_size_request(30, -1)
        row.append(val)
        eq_scales.append(scale)
        eq_labels.append(val)
        panel.append(row)
    note2 = Gtk.Label(
        label="Нормалізація піку для живого звуку не застосовується; гучність вирівнює AGC, піки обмежує лімітер.",
        xalign=0,
    )
    note2.add_css_class("hint")
    note2.set_wrap(True)
    panel.append(note2)

    scroll.set_child(panel)
    root.append(scroll)

    syncing = {"v": False}

    def update_strength_label(*_args) -> None:
        strength_label.set_text(_strength_label(float(strength_scale.get_value())))
        emit_change()

    def set_controls(settings: dict) -> None:
        s = af.normalize_settings(settings)
        syncing["v"] = True
        try:
            preset_dd.set_selected(af.PRESET_KEYS.index(s["preset"]))
            hp_entry.set_text(_fmt(s["highpass_hz"]))
            lp_entry.set_text(_fmt(s["lowpass_hz"]))
            notch50.set_active(bool(s["notch50"]))
            notch60.set_active(bool(s["notch60"]))
            declick.set_active(bool(s["declick"]))
            tone_check.set_active(bool(s["tone_notch"]))
            tone_hz.set_text(_fmt(s["tone_notch_hz"]))
            tone_q.set_text(_fmt(s["tone_notch_q"]))
            denoise.set_active(bool(s["denoise"]))
            strength_scale.set_value(float(s["denoise_strength"]))
            agc.set_active(bool(s["agc"]))
            agc_target.set_text(_fmt(s["agc_target_db"]))
            for i, scale in enumerate(eq_scales):
                value = float(s["eq"][i])
                scale.set_value(value)
                eq_labels[i].set_text(f"{int(round(value)):+d}")
        finally:
            syncing["v"] = False
        update_strength_label()

    def preset_changed(dropdown, _pspec) -> None:
        if syncing["v"]:
            return
        idx = dropdown.get_selected()
        if 0 <= idx < len(af.PRESETS):
            band = af.preset_band(af.PRESET_KEYS[idx])
            if band is not None:
                syncing["v"] = True
                try:
                    hp_entry.set_text(_fmt(band[0]))
                    lp_entry.set_text(_fmt(band[1]))
                finally:
                    syncing["v"] = False
                emit_change()

    def eq_changed(scale) -> None:
        try:
            idx = eq_scales.index(scale)
        except ValueError:
            return
        eq_labels[idx].set_text(f"{int(round(scale.get_value())):+d}")
        emit_change()

    def read_controls() -> dict:
        idx = preset_dd.get_selected()
        key = af.PRESET_KEYS[idx] if 0 <= idx < len(af.PRESET_KEYS) else "custom"
        hp = _parse(hp_entry.get_text(), float(base["highpass_hz"]))
        lp = _parse(lp_entry.get_text(), float(base["lowpass_hz"]))
        if key != "custom":
            band = af.preset_band(key)
            if band is not None and (abs(hp - band[0]) > 0.01 or abs(lp - band[1]) > 0.01):
                key = "custom"
        return af.normalize_settings({
            "bypass": False,
            "preset": key,
            "highpass_hz": hp,
            "lowpass_hz": lp,
            "notch50": notch50.get_active(),
            "notch60": notch60.get_active(),
            "declick": declick.get_active(),
            "tone_notch": tone_check.get_active(),
            "tone_notch_hz": _parse(tone_hz.get_text(), float(base["tone_notch_hz"])),
            "tone_notch_q": _parse(tone_q.get_text(), float(base["tone_notch_q"])),
            "denoise": denoise.get_active(),
            "denoise_strength": float(strength_scale.get_value()),
            "agc": agc.get_active(),
            "agc_target_db": _parse(agc_target.get_text(), float(base["agc_target_db"])),
            "normalize": bool(base["normalize"]),
            "eq": [float(scale.get_value()) for scale in eq_scales],
        })

    def emit_change(*_args) -> None:
        if syncing["v"]:
            return
        try:
            on_change(read_controls())
        except Exception:  # noqa: BLE001
            pass

    preset_dd.connect("notify::selected", preset_changed)
    strength_scale.connect("value-changed", update_strength_label)
    for scale in eq_scales:
        scale.connect("value-changed", eq_changed)
    for entry in (hp_entry, lp_entry, tone_hz, tone_q, agc_target):
        entry.connect("changed", emit_change)
    for check in (notch50, notch60, declick, tone_check, denoise, agc):
        check.connect("toggled", emit_change)

    buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    buttons.set_halign(Gtk.Align.END)
    reset_btn = Gtk.Button(label="Скинути")

    def reset_clicked(*_args) -> None:
        set_controls(live_audio_filter.default_live_custom_settings())
        emit_change()

    closed = {"v": False}

    def finish_close(*_args) -> bool:
        if not closed["v"]:
            closed["v"] = True
            try:
                on_close()
            except Exception:  # noqa: BLE001
                pass
        win.destroy()
        return True

    reset_btn.connect("clicked", reset_clicked)
    done_btn = Gtk.Button(label="Готово")
    done_btn.add_css_class("accent")
    done_btn.connect("clicked", finish_close)
    buttons.append(reset_btn)
    buttons.append(done_btn)
    root.append(buttons)
    win.connect("close-request", finish_close)

    set_controls(base)
    win.set_child(root)
    win.present()
    return win


__all__ = ["open_live_filter_dialog"]
