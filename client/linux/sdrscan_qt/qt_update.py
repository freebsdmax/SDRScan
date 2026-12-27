# SPDX-License-Identifier: GPL-3.0-or-later
"""Update dialog and silent update helpers for the Linux Qt client.

The dialog lets the user choose *what* to update (client or the connected
server) and the release channel (stable release or beta/pre-release).  Server
updates are triggered remotely over HTTP and applied by the server in the
background (``/api/update/start`` + ``/api/update/status``); client updates
download the Linux tarball, verify it, unpack it over the installed release
and restart the client.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import tarfile
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QProcess, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QDialog,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QRadioButton,
    QSizePolicy,
    QVBoxLayout,
)

import qt_backend as B
import qt_dialogs as D
from qt_dialogs import (
    ACCENT,
    MUTED,
    TEXT,
    _make_button,
    _make_card,
    _make_label,
    _setup_themed_dialog,
)

APP_DIR = Path(__file__).resolve().parent
MAX_DOWNLOAD_BYTES = 400 * 1024 * 1024


# ---------------------------------------------------------------------------
# client self-update
# ---------------------------------------------------------------------------
def client_install_root() -> Path:
    override = os.environ.get("SDRSCAN_CLIENT_INSTALL_ROOT", "").strip()
    if override:
        return Path(override).resolve()
    return APP_DIR.parent.resolve()


def can_self_update() -> tuple[bool, str]:
    root = client_install_root()
    if not (root / "sdrscan_qt" / "main.py").is_file():
        return False, "Не знайдено теку встановлення клієнта (sdrscan_qt/main.py)"
    if os.environ.get("SDRSCAN_CLIENT_INSTALL_ROOT", "").strip():
        return True, ""
    if os.name == "nt":
        return (
            False,
            "Автоматичне оновлення Qt-клієнта доступне для Linux-релізу; "
            "відкрийте сторінку завантаження",
        )
    if (root / "LICENSE").is_file() and root.name.startswith("sdrscan-client-linux"):
        return True, ""
    return (
        False,
        "Автоматичне оновлення доступне для розпакованого Linux-релізу "
        "(тека sdrscan-client-linux-qt)",
    )


def _safe_rel(name: str) -> Path:
    rel = Path(name.replace("\\", "/"))
    if rel.is_absolute() or any(part in ("", ".", "..") for part in rel.parts):
        raise RuntimeError(f"Небезпечний шлях в архіві оновлення: {name!r}")
    return rel


def extract_client_tarball(tar_path: Path, dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    try:
        with tarfile.open(tar_path, "r:gz") as tar:
            tops: set[str] = set()
            members = tar.getmembers()
            for member in members:
                rel = _safe_rel(member.name)
                if rel.parts:
                    tops.add(rel.parts[0])
                if member.issym() or member.islnk():
                    raise RuntimeError("Архів оновлення містить посилання")
            if len(tops) != 1:
                raise RuntimeError("Некоректна структура архіву оновлення")
            for member in members:
                rel = _safe_rel(member.name)
                out_path = dest.joinpath(*rel.parts)
                if member.isdir():
                    out_path.mkdir(parents=True, exist_ok=True)
                elif member.isfile():
                    out_path.parent.mkdir(parents=True, exist_ok=True)
                    source = tar.extractfile(member)
                    if source is None:
                        continue
                    with source, out_path.open("wb") as fh:
                        shutil.copyfileobj(source, fh)
                    try:
                        os.chmod(out_path, member.mode & 0o777)
                    except OSError:
                        pass
                else:
                    raise RuntimeError(f"Непідтримуваний елемент архіву: {member.name!r}")
    except RuntimeError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"Не вдалося розпакувати оновлення: {exc}") from exc
    root = dest / next(iter(tops))
    if not (root / "sdrscan_qt" / "main.py").is_file():
        raise RuntimeError("Архів оновлення не містить клієнта sdrscan_qt")
    return root


def apply_client_tarball(tar_path: Path, install_root: Path | None = None) -> int:
    root = Path(install_root) if install_root is not None else client_install_root()
    work = Path(tempfile.mkdtemp(prefix="sdrscan-client-update-"))
    try:
        extracted = extract_client_tarball(tar_path, work)
        files = [p for p in extracted.rglob("*") if p.is_file()]
        copied = 0
        for source in files:
            rel = source.relative_to(extracted)
            if any(part == ".venv" for part in rel.parts):
                continue
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(target.name + ".update-tmp")
            shutil.copy2(source, tmp)
            os.replace(tmp, target)
            copied += 1
        return copied
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _expected_checksum(url: str, asset_name: str, timeout: float = 8.0) -> str | None:
    if not url:
        return None
    try:
        request = urllib.request.Request(
            url, headers={"User-Agent": "SDR-Scan-Updater", "Accept": "*/*"}
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            text = response.read().decode("utf-8", errors="replace")
    except Exception:
        return None
    target = asset_name.lower()
    for line in text.splitlines():
        match = re.match(r"^\s*([0-9a-fA-F]{64})\s+\*?(.+?)\s*$", line)
        if not match:
            continue
        digest, path = match.group(1), match.group(2).replace("\\", "/")
        if path.lower() == target or path.lower().endswith("/" + target):
            return digest.lower()
    return None


def _download_to(url: str, dest: Path, progress_cb: Callable[[int, int], None] | None = None) -> None:
    if not url.lower().startswith(("http://", "https://")):
        raise RuntimeError("Некоректне посилання на завантаження")
    request = urllib.request.Request(
        url, headers={"User-Agent": "SDR-Scan-Updater", "Accept": "application/octet-stream"}
    )
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    try:
        with urllib.request.urlopen(request, timeout=30) as response, part.open("wb") as out:
            header = response.headers.get("Content-Length") if response.headers else None
            total = int(header or 0) if header and str(header).isdigit() else 0
            done = 0
            last = 0.0
            while True:
                chunk = response.read(1 << 16)
                if not chunk:
                    break
                done += len(chunk)
                if done > MAX_DOWNLOAD_BYTES:
                    raise RuntimeError("Файл оновлення завеликий")
                out.write(chunk)
                now = time.monotonic()
                if progress_cb is not None and (now - last >= 0.12 or (total and done >= total)):
                    last = now
                    progress_cb(done, total)
        os.replace(part, dest)
    except Exception:
        try:
            part.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def perform_client_update(
    release: dict,
    progress_cb: Callable[[int, str], None] | None = None,
) -> dict:
    """Download, verify and install a client release over the current install."""
    ok, reason = can_self_update()
    if not ok:
        raise RuntimeError(reason)
    version = str(release.get("version") or "")
    url = str(release.get("download") or "")
    asset_name = str(release.get("asset_name") or B.UPDATE_ASSET)
    if not version or not url:
        raise RuntimeError("У релізі немає файлу для оновлення клієнта")
    cache = Path(tempfile.mkdtemp(prefix="sdrscan-client-download-"))
    try:
        target = cache / asset_name
        if progress_cb:
            progress_cb(2, f"Завантаження {asset_name}…")

        def on_progress(done: int, total: int) -> None:
            if progress_cb is None:
                return
            if total > 0:
                pct = max(2, min(80, int(done * 78 / total)))
            else:
                pct = min(60, 2 + done // (512 * 1024))
            progress_cb(pct, f"Завантаження {asset_name}… {done // 1024} КБ")

        _download_to(url, target, on_progress)
        if progress_cb:
            progress_cb(82, "Перевірка цілісності…")
        expected = _expected_checksum(str(release.get("checksum_url") or ""), asset_name)
        if expected:
            digest = hashlib.sha256(target.read_bytes()).hexdigest()
            if digest.lower() != expected:
                raise RuntimeError("Контрольна сума завантаженого файлу не збігається")
        if progress_cb:
            progress_cb(88, "Встановлення файлів…")
        copied = apply_client_tarball(target)
        if copied <= 0:
            raise RuntimeError("Архів оновлення не містить файлів для встановлення")
        if progress_cb:
            progress_cb(100, "Готово")
        return {"version": version, "copied": copied}
    finally:
        shutil.rmtree(cache, ignore_errors=True)


def restart_client_process() -> bool:
    """Start a fresh client instance detached and ask the current one to quit."""
    if os.environ.get("SDRSCAN_CLIENT_UPDATE_SKIP_RESTART", "") == "1":
        return True
    main_py = APP_DIR / "main.py"
    try:
        started = QProcess.startDetached(sys.executable, [str(main_py)], str(APP_DIR))
    except Exception:
        started = False
    if isinstance(started, tuple):
        started = bool(started[0])

    def _quit() -> None:
        app = QApplication.instance()
        if app is not None:
            app.quit()

    if started:
        QTimer.singleShot(400, _quit)
    return bool(started)


# ---------------------------------------------------------------------------
# remote server update
# ---------------------------------------------------------------------------
def _same_version(a: Any, b: Any) -> bool:
    return B.parse_version(str(a or "")) == B.parse_version(str(b or ""))


def wait_for_server_update(
    base_url: str,
    channel: str,
    version: str | None,
    *,
    reinstall: bool = False,
    on_status: Callable[[dict], None] | None = None,
    timeout: float = 240.0,
    poll_interval: float = 0.35,
) -> dict:
    """Trigger the server update (or reinstall) and follow it until it restarts."""
    status = B.start_server_update(base_url, channel, version)
    target = str(version or status.get("version") or "")
    if on_status:
        on_status(status)
    deadline = time.monotonic() + timeout
    restarted = False
    saw_gap = False
    last_error = ""
    while time.monotonic() < deadline:
        try:
            status = B.get_server_update_status(base_url, timeout=3.0)
        except B.UpdateApiError as exc:
            last_error = str(exc)
            health = B.fetch_server_health(base_url)
            if health is None:
                saw_gap = True
            if health and (not target or _same_version(health.get("version"), target)):
                # On a same-version reinstall the old process keeps reporting
                # the target version until it exits.  Trust health only for a
                # normal update or after an observed downtime gap.
                if not reinstall or saw_gap:
                    return {
                        "state": "done",
                        "version": str(health.get("version") or target),
                        "progress": 100,
                        "message": "Сервер перевстановлено" if reinstall else "Сервер оновлено",
                    }
            if on_status:
                on_status(
                    {
                        "state": "restarting",
                        "progress": 100,
                        "message": "Очікування перезапуску сервера…",
                    }
                )
            time.sleep(poll_interval)
            continue
        if on_status:
            on_status(status)
        state = str(status.get("state") or "idle")
        if state == "error":
            raise B.UpdateApiError(
                str(status.get("error") or status.get("message") or "Помилка оновлення сервера")
            )
        if state == "restarting":
            restarted = True
            if not reinstall:
                health = B.fetch_server_health(base_url)
                if health and (not target or _same_version(health.get("version"), target)):
                    return {
                        "state": "done",
                        "version": str(health.get("version") or target),
                        "progress": 100,
                        "message": "Сервер оновлено",
                    }
            # On a same-version reinstall do not finish here: the restarted
            # process reports "done" (its updater init sees the persisted
            # "restarting" status), while the old process may still answer
            # for a moment with the same version.
        elif state == "done":
            health = B.fetch_server_health(base_url)
            if not target or _same_version(status.get("version"), target) or (
                health and _same_version(health.get("version"), target)
            ):
                return status
        time.sleep(poll_interval)
    detail = f" ({last_error})" if last_error else ""
    if restarted:
        raise B.UpdateApiError(f"Сервер не повернувся після оновлення{detail}")
    raise B.UpdateApiError(f"Оновлення сервера не завершилося вчасно{detail}")


# ---------------------------------------------------------------------------
# dialog
# ---------------------------------------------------------------------------
def _status_text(status: dict) -> str:
    state = str(status.get("state") or "")
    message = str(status.get("message") or "").strip()
    if state == "checking":
        return "Перевірка оновлень на сервері…"
    if state == "downloading":
        return message or "Завантаження оновлення…"
    if state == "verifying":
        return "Перевірка цілісності файлу…"
    if state == "applying":
        return message or "Встановлення оновлення…"
    if state == "restarting":
        return message or "Перезапуск сервера…"
    if state == "done":
        return message or "Сервер оновлено"
    if state == "error":
        return message or "Помилка оновлення"
    return message or "Оновлення…"


class UpdateDialog(QDialog):
    """Dark modal "Оновлення" dialog with target + release channel choice."""

    client_loaded = Signal(object, str)
    server_loaded = Signal(object, str)
    progress_signal = Signal(int, str, bool)
    server_status_signal = Signal(object)
    server_done_signal = Signal(object)
    server_error_signal = Signal(str)
    client_done_signal = Signal(object)
    client_error_signal = Signal(str)

    TITLE = "Оновлення SDR Scan"

    def __init__(
        self,
        parent,
        *,
        server_url: str = "",
        server_connected: bool = False,
        server_version: str = "",
        client_current: str | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(self.TITLE)
        self.setModal(True)
        self._chrome = _setup_themed_dialog(self, self.TITLE)
        self.resize(640, 610)
        self.setMinimumSize(600, 560)

        self.server_url = (server_url or "").rstrip("/")
        self.server_connected = bool(server_connected and self.server_url)
        self.server_version_hint = str(server_version or "")
        self.client_current = str(client_current or B.APP_VERSION)
        self.client_info: dict | None = None
        self.client_error = ""
        self.server_info: dict | None = None
        self.server_error = ""
        self.client_loading = True
        self.server_loading = self.server_connected
        self._updating = False
        self._done_state = ""
        self._pending_reinstall = False
        self.update_applied = False
        self.self_update_ok, self.self_update_reason = can_self_update()
        self._client_worker: threading.Thread | None = None
        self._server_worker: threading.Thread | None = None

        self.client_loaded.connect(self._on_client_loaded)
        self.server_loaded.connect(self._on_server_loaded)
        self.progress_signal.connect(self._on_progress)
        self.server_status_signal.connect(self._on_server_status)
        self.server_done_signal.connect(self._on_server_done)
        self.server_error_signal.connect(self._on_server_error)
        self.client_done_signal.connect(self._on_client_done)
        self.client_error_signal.connect(self._on_client_error)

        self._build_ui()
        self._refresh_view()
        self._start_loading()

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._chrome)
        body = QVBoxLayout()
        body.setContentsMargins(16, 12, 16, 14)
        body.setSpacing(10)
        root.addLayout(body, 1)

        server_ver = self.server_version_hint or "—"
        intro_text = f"У вас клієнт {self.client_current}"
        if self.server_connected:
            intro_text += f" · сервер {server_ver}"
        self.intro_label = _make_label(intro_text + ".", muted=True, wrap=True)
        body.addWidget(self.intro_label)

        # ---- target card --------------------------------------------------
        target_card = _make_card()
        tl = QVBoxLayout(target_card)
        tl.setContentsMargins(12, 10, 12, 10)
        tl.setSpacing(6)
        tl.addWidget(_make_label("ЩО ОНОВИТИ", section=True))
        self.target_group = QButtonGroup(self)
        self.target_group.setExclusive(True)
        self.client_radio = QRadioButton(f"Клієнт  ·  зараз {self.client_current}")
        self.server_radio = QRadioButton(
            f"Сервер  ·  зараз {server_ver}"
            + (f"  ({self.server_url})" if self.server_connected else "")
        )
        self.target_group.addButton(self.client_radio)
        self.target_group.addButton(self.server_radio)
        self.client_radio.setChecked(True)
        tl.addWidget(self.client_radio)
        tl.addWidget(self.server_radio)
        self.server_note = _make_label("", hint=True, wrap=True)
        self.server_note.setVisible(False)
        tl.addWidget(self.server_note)
        if not self.server_connected:
            self.server_radio.setEnabled(False)
            self.server_note.setText("Немає підключення до сервера — оновлення сервера недоступне.")
            self.server_note.setVisible(True)
        body.addWidget(target_card)

        # ---- channel card -------------------------------------------------
        channel_card = _make_card()
        cl = QVBoxLayout(channel_card)
        cl.setContentsMargins(12, 10, 12, 10)
        cl.setSpacing(6)
        cl.addWidget(_make_label("КАНАЛ ОНОВЛЕННЯ", section=True))
        self.channel_group = QButtonGroup(self)
        self.channel_group.setExclusive(True)
        self.channel_radios: dict[str, QRadioButton] = {}
        self.channel_labels: dict[str, QLabel] = {}
        for channel in B.UPDATE_CHANNELS:
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(8)
            radio = QRadioButton(B.UPDATE_CHANNEL_LABELS.get(channel, channel))
            value = QLabel("Перевірка…")
            value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            value.setStyleSheet(f"color: {MUTED}; font-size: 12px;")
            radio.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            row.addWidget(radio, 1)
            row.addWidget(value, 0)
            cl.addLayout(row)
            self.channel_group.addButton(radio)
            self.channel_radios[channel] = radio
            self.channel_labels[channel] = value
            radio.toggled.connect(lambda checked, _c=channel: checked and self._refresh_view())
        body.addWidget(channel_card)

        # ---- details card -------------------------------------------------
        details_card = _make_card()
        dl = QVBoxLayout(details_card)
        dl.setContentsMargins(12, 10, 12, 10)
        dl.setSpacing(6)
        dl.addWidget(_make_label("ДЕТАЛІ", section=True))
        self.details_label = _make_label("Перевірка оновлень…", muted=True, wrap=True)
        self.details_label.setMinimumHeight(78)
        self.details_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.details_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        dl.addWidget(self.details_label)
        dl.addStretch(1)
        body.addWidget(details_card, 1)

        # ---- progress / status -------------------------------------------
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(False)
        body.addWidget(self.progress_bar)
        self.status_label = _make_label("", muted=True, wrap=True)
        self.status_label.setVisible(False)
        body.addWidget(self.status_label)

        # ---- buttons ------------------------------------------------------
        footer = QHBoxLayout()
        footer.setContentsMargins(0, 2, 0, 0)
        footer.setSpacing(8)
        self.page_btn = _make_button("Сторінка релізу")
        self.page_btn.setVisible(False)
        self.page_btn.clicked.connect(self._open_release_page)
        footer.addWidget(self.page_btn)
        footer.addStretch(1)
        self.close_btn = _make_button("Скасувати")
        self.close_btn.clicked.connect(self._close_clicked)
        footer.addWidget(self.close_btn)
        self.update_btn = _make_button("Оновити", primary=True)
        self.update_btn.setMinimumWidth(140)
        self.update_btn.clicked.connect(self._on_update_clicked)
        footer.addWidget(self.update_btn)
        body.addLayout(footer)

        self.client_radio.toggled.connect(self._on_target_changed)

    # ------------------------------------------------------------ loading
    def _start_loading(self) -> None:
        def load_client() -> None:
            try:
                info = B.check_updates(asset_name=B.UPDATE_ASSET, current_version=self.client_current)
                self.client_loaded.emit(info, "")
            except Exception as exc:  # noqa: BLE001
                self.client_loaded.emit(None, f"Не вдалося перевірити оновлення на GitHub: {exc}")

        self._client_worker = threading.Thread(target=load_client, daemon=True)
        self._client_worker.start()
        if self.server_connected:
            def load_server() -> None:
                try:
                    info = B.fetch_server_update_info(self.server_url)
                    self.server_loaded.emit(info, "")
                except Exception as exc:  # noqa: BLE001
                    self.server_loaded.emit(None, str(exc) or exc.__class__.__name__)

            self._server_worker = threading.Thread(target=load_server, daemon=True)
            self._server_worker.start()
        else:
            self.server_loading = False

    def _has_available(self, info: dict | None) -> bool:
        if not isinstance(info, dict):
            return False
        channels = info.get("channels")
        if not isinstance(channels, dict):
            return False
        return any(
            isinstance(entry, dict) and entry.get("available")
            for entry in channels.values()
        )

    def _maybe_switch_target(self) -> None:
        if self._updating or self._done_state:
            return
        if self.client_loading or self.server_loading:
            return
        if self._target() != "client" or not self.client_radio.isEnabled():
            return
        if self.server_radio.isEnabled() and self._has_available(self.server_info) and not self._has_available(self.client_info):
            self.server_radio.blockSignals(True)
            self.server_radio.setChecked(True)
            self.client_radio.blockSignals(False)
            self._apply_initial_choice()

    def _on_client_loaded(self, info, error: str) -> None:
        self.client_loading = False
        self.client_info = info if isinstance(info, dict) else None
        self.client_error = str(error or "")
        self._maybe_switch_target()
        self._apply_initial_choice()
        self._refresh_view()

    def _on_server_loaded(self, info, error: str) -> None:
        self.server_loading = False
        self.server_info = info if isinstance(info, dict) else None
        self.server_error = str(error or "")
        if self.server_info:
            current = str(self.server_info.get("current") or "")
            if current:
                self.server_version_hint = current
                self.server_radio.setText(
                    f"Сервер  ·  зараз {current}"
                    + (f"  ({self.server_url})" if self.server_connected else "")
                )
                self.intro_label.setText(
                    f"У вас клієнт {self.client_current} · сервер {current}."
                )
            can_update = bool(self.server_info.get("can_update", True))
            reason = str(self.server_info.get("reason") or "")
            if not can_update:
                self.server_radio.setEnabled(False)
                self.server_note.setText(reason or "Оновлення сервера недоступне")
                self.server_note.setVisible(True)
            else:
                self.server_note.setVisible(False)
        elif self.server_error:
            self.server_radio.setEnabled(False)
            self.server_note.setText(self.server_error)
            self.server_note.setVisible(True)
            if self.server_radio.isChecked():
                self.client_radio.setChecked(True)
        self._maybe_switch_target()
        self._apply_initial_choice()
        self._refresh_view()

    # ------------------------------------------------------------- choice
    def _target(self) -> str:
        return "server" if self.server_radio.isChecked() else "client"

    def _current_target_version(self) -> str:
        if self._target() == "server":
            if self.server_info:
                return str(self.server_info.get("current") or self.server_version_hint or "")
            return self.server_version_hint
        return self.client_current

    def _target_ready(self) -> bool:
        if self._target() == "server":
            return self.server_connected and not self.server_loading
        return not self.client_loading

    def _target_channels(self) -> dict:
        info = self.server_info if self._target() == "server" else self.client_info
        if isinstance(info, dict) and isinstance(info.get("channels"), dict):
            return info["channels"]
        return {}

    def _preferred_channel(self) -> str:
        return B.channel_for_version(self._current_target_version())

    def _initial_channel_for_target(self) -> str:
        channels = self._target_channels()
        preferred = self._preferred_channel()
        if (channels.get(preferred) or {}).get("available"):
            return preferred
        for channel in B.UPDATE_CHANNELS:
            if (channels.get(channel) or {}).get("available"):
                return channel
        return preferred if preferred in B.UPDATE_CHANNELS else "stable"

    def _apply_initial_choice(self) -> None:
        if self._updating:
            return
        if self._target() == "server" and not self.server_connected:
            self.client_radio.setChecked(True)
        channel = self._initial_channel_for_target()
        radio = self.channel_radios.get(channel)
        if radio is not None and not radio.isChecked():
            radio.blockSignals(True)
            radio.setChecked(True)
            radio.blockSignals(False)

    def _on_target_changed(self, _checked: bool) -> None:
        if self._updating:
            return
        self._apply_initial_choice()
        self._refresh_view()

    def _selected_channel(self) -> str:
        for channel, radio in self.channel_radios.items():
            if radio.isChecked():
                return channel
        return "stable"

    def _selected_entry(self) -> dict:
        return self._target_channels().get(self._selected_channel()) or {}

    # ------------------------------------------------------------- refresh
    def _refresh_view(self) -> None:
        if self._updating:
            return
        if self._done_state:
            return
        target = self._target()
        channels = self._target_channels()
        loading = self.server_loading if target == "server" else self.client_loading
        error = self.server_error if target == "server" else self.client_error
        current = self._current_target_version() or ""
        for channel in B.UPDATE_CHANNELS:
            radio = self.channel_radios[channel]
            label = self.channel_labels[channel]
            if loading:
                radio.setEnabled(False)
                label.setText("Перевірка…")
                label.setStyleSheet(f"color: {MUTED}; font-size: 12px;")
                continue
            entry = channels.get(channel) if isinstance(channels, dict) else None
            radio.setEnabled(isinstance(entry, dict) and bool(entry.get("version")))
            if not isinstance(entry, dict) or not entry.get("version"):
                label.setText("немає релізів")
                label.setStyleSheet(f"color: {MUTED}; font-size: 12px;")
            elif entry.get("available"):
                label.setText(f"{entry['version']}")
                label.setStyleSheet(f"color: {ACCENT}; font-size: 12px; font-weight: 600;")
            elif entry.get("reinstall"):
                label.setText(f"{entry['version']}  ·  встановлено")
                label.setStyleSheet(f"color: {ACCENT}; font-size: 12px;")
            else:
                version = str(entry.get("version") or "")
                same = B.parse_version(version) == B.parse_version(current)
                label.setText(f"{version}  ·  {'актуально' if same else 'старіша'}")
                label.setStyleSheet(f"color: {MUTED}; font-size: 12px;")

        entry = self._selected_entry()
        current = self._current_target_version() or "—"
        available = bool(entry.get("available"))
        reinstall = bool(entry.get("reinstall")) and not available
        reason = str(entry.get("reason") or "")
        self.page_btn.setVisible(bool(entry.get("page")))
        details = ""
        if loading:
            details = "Перевірка оновлень…"
        elif error:
            details = error
        elif not entry or not entry.get("version"):
            if reason == "no_releases" or not channels:
                details = "У цьому каналі ще немає релізів."
            else:
                details = f"У вас остання версія ({current})."
        elif reinstall:
            bits = [
                f"У вас остання версія ({current}). Версію {entry.get('version')} можна перевстановити поверх поточної установки."
            ]
            if target == "server" and self.server_info and not self.server_info.get("can_update", True):
                bits.append(str(self.server_info.get("reason") or "Оновлення сервера недоступне."))
            if target == "client" and not self.self_update_ok:
                bits.append(self.self_update_reason)
            notes = str(entry.get("notes") or "").strip()
            if notes:
                if len(notes) > 700:
                    notes = notes[:700].rstrip() + "…"
                bits.append(notes)
            else:
                bits.append("Опис змін не вказано.")
            details = "\n\n".join(bits)
        elif not available:
            if reason == "up_to_date":
                details = (
                    f"Оновлень немає: у вас остання версія ({current}).\n"
                    f"Останній реліз у каналі: {entry.get('version')}."
                )
            elif reason == "no_asset":
                details = (
                    f"Реліз {entry.get('version')} не містить потрібного файлу "
                    f"({entry.get('asset_name') or '—'})."
                )
            else:
                details = f"Оновлення недоступне (у вас {current})."
        else:
            bits = [f"Доступна версія {entry.get('version')} (у вас {current})."]
            if target == "server" and self.server_info and not self.server_info.get("can_update", True):
                bits.append(str(self.server_info.get("reason") or "Оновлення сервера недоступне."))
            if target == "client" and not self.self_update_ok:
                bits.append(self.self_update_reason)
            notes = str(entry.get("notes") or "").strip()
            if notes:
                if len(notes) > 700:
                    notes = notes[:700].rstrip() + "…"
                bits.append(notes)
            else:
                bits.append("Опис змін не вказано.")
            details = "\n\n".join(bits)
        self.details_label.setText(details)
        self.details_label.setStyleSheet(
            f"color: {TEXT if (available or reinstall) else MUTED}; font-size: 12px;"
        )

        self.update_btn.setText("Перевстановити" if reinstall else "Оновити")
        if not loading and not error and (available or reinstall):
            if target == "client" and not self.self_update_ok:
                self.update_btn.setEnabled(False)
                self.update_btn.setToolTip(self.self_update_reason)
            elif target == "server" and self.server_info and not self.server_info.get("can_update", True):
                self.update_btn.setEnabled(False)
                self.update_btn.setToolTip(
                    str(self.server_info.get("reason") or "Оновлення сервера недоступне")
                )
            else:
                self.update_btn.setEnabled(True)
                self.update_btn.setToolTip("")
        else:
            self.update_btn.setEnabled(False)
            self.update_btn.setToolTip("")
        self.close_btn.setEnabled(True)
        self.close_btn.setText("Скасувати")

    def _set_busy(self, busy: bool) -> None:
        self._updating = busy
        for widget in (
            self.client_radio,
            self.server_radio,
            *self.channel_radios.values(),
        ):
            widget.setEnabled(not busy)
        self.update_btn.setEnabled(False)
        self.page_btn.setEnabled(not busy)
        self.close_btn.setText("Закрити" if busy else "Скасувати")
        self.close_btn.setEnabled(True)
        if busy:
            self.progress_bar.setVisible(True)
            self.progress_bar.setValue(0)
            self.status_label.setVisible(True)
            self.status_label.setStyleSheet(f"color: {MUTED}; font-size: 12px;")

    def _set_progress(self, value: int, text: str, error: bool = False) -> None:
        self.progress_bar.setVisible(True)
        self.progress_bar.setValue(max(0, min(100, int(value))))
        self.status_label.setVisible(True)
        color = D.DANGER if error else MUTED
        self.status_label.setStyleSheet(f"color: {color}; font-size: 12px;")
        self.status_label.setText(text)

    # ------------------------------------------------------------- actions
    def _open_release_page(self) -> None:
        page = str(self._selected_entry().get("page") or "")
        if page:
            QDesktopServices.openUrl(QUrl(page))

    def _close_clicked(self) -> None:
        if self._updating:
            return
        self.reject()

    def _on_update_clicked(self) -> None:
        if self._updating or self._done_state:
            return
        target = self._target()
        channel = self._selected_channel()
        entry = self._selected_entry()
        available = bool(entry.get("available"))
        reinstall = bool(entry.get("reinstall")) and not available
        if not available and not reinstall:
            return
        version = str(entry.get("version") or "")
        if target == "server":
            self._start_server_update(channel, version, entry)
        else:
            self._start_client_update(entry)

    def _start_server_update(self, channel: str, version: str, entry: dict) -> None:
        reinstall = bool(entry.get("reinstall")) and not bool(entry.get("available"))
        self._pending_reinstall = reinstall
        self._set_busy(True)
        self._set_progress(
            0,
            f"Запуск перевстановлення сервера ({version})…"
            if reinstall
            else f"Запуск оновлення сервера до {version}…",
        )
        self.page_btn.setEnabled(False)
        url = self.server_url

        def work() -> None:
            try:
                result = wait_for_server_update(
                    url,
                    channel,
                    version,
                    reinstall=reinstall,
                    on_status=lambda status: self.server_status_signal.emit(status),
                )
                self.server_done_signal.emit(result)
            except Exception as exc:  # noqa: BLE001
                self.server_error_signal.emit(str(exc) or exc.__class__.__name__)

        self._server_worker = threading.Thread(target=work, daemon=True)
        self._server_worker.start()

    def _on_server_status(self, status) -> None:
        if not isinstance(status, dict):
            return
        state = str(status.get("state") or "")
        if state == "error":
            return
        try:
            progress = int(float(status.get("progress") or 0))
        except (TypeError, ValueError):
            progress = 0
        self._set_progress(progress, _status_text(status))
        self.status_label.setStyleSheet(f"color: {MUTED}; font-size: 12px;")

    def _on_server_done(self, result) -> None:
        version = ""
        if isinstance(result, dict):
            version = str(result.get("version") or "")
        version = version or self._selected_entry().get("version") or ""
        self._updating = False
        self._done_state = "server"
        if self._pending_reinstall:
            self._set_progress(
                100, f"Сервер перевстановлено (версія {version}). Сервер перезапущено."
            )
            intro = f"Клієнт {self.client_current} · сервер {version} (перевстановлено)."
        else:
            self._set_progress(100, f"Сервер оновлено до {version}. Сервер перезапущено.")
            intro = f"Клієнт {self.client_current} · сервер {version} (оновлено)."
        self.status_label.setStyleSheet(f"color: {ACCENT}; font-size: 12px;")
        self.update_btn.setEnabled(False)
        self.close_btn.setText("Закрити")
        self.close_btn.setEnabled(True)
        self.page_btn.setEnabled(False)
        self.intro_label.setText(intro)

    def _on_server_error(self, message: str) -> None:
        self._updating = False
        self.update_btn.setEnabled(bool(self._selected_entry().get("available")))
        self.close_btn.setText("Закрити")
        self.close_btn.setEnabled(True)
        self.page_btn.setEnabled(True)
        for widget in (self.client_radio, self.server_radio, *self.channel_radios.values()):
            widget.setEnabled(True)
        self._refresh_view()
        self.progress_bar.setVisible(True)
        self.progress_bar.setValue(0)
        self._set_progress(0, f"Помилка оновлення сервера: {message}", error=True)

    def _start_client_update(self, entry: dict) -> None:
        version = str(entry.get("version") or "")
        reinstall = bool(entry.get("reinstall")) and not bool(entry.get("available"))
        self._pending_reinstall = reinstall
        self._set_busy(True)
        self._set_progress(
            0,
            f"Підготовка перевстановлення клієнта ({version})…"
            if reinstall
            else f"Підготовка оновлення клієнта до {version}…",
        )
        self.page_btn.setEnabled(False)
        release = dict(entry)

        def on_progress(pct: int, message: str) -> None:
            self.progress_signal.emit(int(pct), str(message), False)

        def work() -> None:
            try:
                result = perform_client_update(release, progress_cb=on_progress)
                self.client_done_signal.emit(result)
            except Exception as exc:  # noqa: BLE001
                self.client_error_signal.emit(str(exc) or exc.__class__.__name__)

        self._client_worker = threading.Thread(target=work, daemon=True)
        self._client_worker.start()

    def _on_progress(self, pct: int, message: str, error: bool) -> None:
        self._set_progress(pct, message, error=error)

    def _on_client_done(self, result) -> None:
        version = ""
        if isinstance(result, dict):
            version = str(result.get("version") or "")
        version = version or self._selected_entry().get("version") or ""
        self.update_applied = True
        self._done_state = "client"
        self._updating = False
        done_msg = (
            f"Клієнт перевстановлено (версія {version})"
            if self._pending_reinstall
            else f"Клієнт оновлено до {version}"
        )
        self._set_progress(100, f"{done_msg}. Перезапуск…")
        self.status_label.setStyleSheet(f"color: {ACCENT}; font-size: 12px;")
        self.update_btn.setEnabled(False)
        self.close_btn.setText("Закрити")
        self.close_btn.setEnabled(True)
        self.page_btn.setEnabled(False)
        if os.environ.get("SDRSCAN_CLIENT_UPDATE_SKIP_RESTART", "") == "1":
            self.status_label.setText(f"{done_msg}. Перезапуск вимкнено (тест).")
            return
        if restart_client_process():
            self.status_label.setText(f"{done_msg}. Новий екземпляр запускається…")
        else:
            self.status_label.setStyleSheet(f"color: {D.DANGER}; font-size: 12px;")
            self.status_label.setText(
                f"{done_msg}, але не вдалося перезапустити його автоматично — "
                "запустіть клієнт вручну."
            )

    def _on_client_error(self, message: str) -> None:
        self._updating = False
        for widget in (self.client_radio, self.server_radio, *self.channel_radios.values()):
            widget.setEnabled(True)
        self._refresh_view()
        self.progress_bar.setVisible(True)
        self.progress_bar.setValue(0)
        self._set_progress(0, f"Помилка оновлення клієнта: {message}", error=True)
        self.close_btn.setText("Закрити")
        self.close_btn.setEnabled(True)
        self.page_btn.setEnabled(True)

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._updating:
            event.ignore()
            return
        super().closeEvent(event)
