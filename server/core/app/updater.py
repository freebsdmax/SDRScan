# SPDX-License-Identifier: GPL-3.0-or-later
"""Silent self-update for the SDR Scan server.

The server checks GitHub Releases for both update channels (stable and beta /
pre-release), downloads the matching release asset in the background, verifies
its SHA-256 when the release publishes ``SHA256-distrib.txt``, applies it and
restarts itself quietly.  The client triggers this over HTTP
(``POST /api/update/start``) and polls ``GET /api/update/status`` — no remote
login to the server machine is required.

Supported modes:
* ``tarball`` — Linux release tarball (``sdrscan-server-linux.tar.gz``): the
  archive is unpacked over the installation directory while ``config.json``,
  ``.venv`` and user data are preserved.  Restart is delegated to the server
  GUI (if it started this process), systemd (if ``INVOCATION_ID`` is set) or a
  detached helper script for plain ``run.sh`` installations.
* ``installer`` — Windows Inno Setup installer (``SDRScan-Server-Setup.exe``):
  launched silently (``/VERYSILENT``, ``/UPDATE=1``) which closes the running
  GUI/core and starts the updated server GUI again.

This module only uses the Python standard library so it can be bundled into
the PyInstaller build and copied to the Android Python mirror unchanged.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

REPO = "freebsdmax/SDRScan"
RELEASES_URL = f"https://api.github.com/repos/{REPO}/releases?per_page=30"
USER_AGENT = "SDR-Scan-Server-Updater"
LINUX_ASSET = "sdrscan-server-linux.tar.gz"
WINDOWS_ASSET = "SDRScan-Server-Setup.exe"
CHECKSUM_ASSET = "SHA256-distrib.txt"

CHANNELS = ("stable", "beta")
ACTIVE_STATES = ("checking", "downloading", "verifying", "applying", "restarting")
STATUS_FILENAME = "update-status.json"
CACHE_DIRNAME = "update-cache"
RESTART_FLAG = "update-restart.flag"
RESTART_HELPER = "update-restart.py"
MAX_DOWNLOAD_BYTES = 400 * 1024 * 1024


class UpdateError(RuntimeError):
    """A user-presentable update failure."""


# ---------------------------------------------------------------------------
# versions
# ---------------------------------------------------------------------------
def parse_version(text: Any) -> list[int]:
    """Return ``[major, minor, patch, suffix_rank]``.

    Project tags use a trailing letter for beta builds (``0.2.5e``), which
    sorts *below* the stable base ``0.2.5`` and below ``0.2.6``/``0.2.6a``.
    """
    raw = str(text or "").strip().lstrip("vV")
    core = raw.split("-", 1)[0].split("+", 1)[0]
    parts = core.split(".")
    suffix = ""
    if "-" in raw:
        suffix = raw.split("-", 1)[1].split("+", 1)[0]
    out: list[int] = []
    for i in range(3):
        chunk = parts[i] if i < len(parts) else "0"
        digits = ""
        for ch in chunk:
            if ch.isdigit():
                digits += ch
            else:
                break
        out.append(int(digits) if digits else 0)
        if i == 2:
            if not suffix and len(chunk) > len(digits):
                suffix = chunk[len(digits):]
            # Stable (no suffix) ranks above same-version letter betas:
            # 0.2.6 > 0.2.6f, while 0.2.7 > 0.2.6 and 0.2.6a < 0.2.6b.
            rank = 99
            if suffix:
                rank = 0
                for ch in suffix:
                    if ch.isalpha():
                        rank = max(1, min(26, ord(ch.lower()) - ord("a") + 1))
                        break
                    if ch.isdigit():
                        rank = max(1, min(98, int(ch)))
                        break
                if rank == 0:
                    rank = 98
            out.append(rank)
    return out


def compare_versions(a: Any, b: Any) -> int:
    """Return >0 when *a* is newer, <0 when *b* is newer, 0 when equal."""
    pa, pb = parse_version(a), parse_version(b)
    for x, y in zip(pa, pb):
        if x != y:
            return 1 if x > y else -1
    return 0


def is_beta_version(text: Any) -> bool:
    """Beta / pre-release tags carry a letter suffix (``0.2.5e``, ``1.0-rc``)."""
    raw = str(text or "").strip().lstrip("vV")
    return bool(raw) and any(ch.isalpha() for ch in raw)


# ---------------------------------------------------------------------------
# GitHub Releases
# ---------------------------------------------------------------------------
def _api_url() -> str:
    override = os.environ.get("SDRSCAN_UPDATE_API_URL", "").strip()
    return override or RELEASES_URL


def _open_url(url: str, timeout: float = 8.0):
    req = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"},
    )
    return urllib.request.urlopen(req, timeout=timeout)


def fetch_releases(timeout: float = 8.0) -> list[dict]:
    try:
        with _open_url(_api_url(), timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise UpdateError(f"Не вдалося перевірити оновлення на GitHub: {exc}") from exc
    if not isinstance(data, list):
        raise UpdateError("Некоректна відповідь GitHub Releases")
    return [item for item in data if isinstance(item, dict)]


def _shorten(text: Any, limit: int = 1400) -> str:
    notes = str(text or "").replace("\r\n", "\n").strip()
    if len(notes) > limit:
        notes = notes[:limit].rstrip() + "…"
    return notes


def _release_channel_beta(release: dict, version: str) -> bool:
    return bool(release.get("prerelease")) or is_beta_version(version)


def _release_version(release: dict) -> str:
    return str(release.get("tag_name") or "").strip().lstrip("vV")


def _find_asset(release: dict, asset_name: str) -> dict | None:
    assets = release.get("assets") or []
    if not isinstance(assets, list):
        return None
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        if str(asset.get("name") or "").lower() == asset_name.lower():
            return asset
    return None


def _channel_entry(
    releases: list[dict],
    channel: str,
    current_version: str,
    asset_name: str,
) -> dict:
    candidates: list[dict] = []
    for release in releases:
        if release.get("draft"):
            continue
        version = _release_version(release)
        if not version:
            continue
        beta = _release_channel_beta(release, version)
        if channel == "stable" and beta:
            continue
        candidates.append(release)
    if not candidates:
        return {
            "channel": channel,
            "available": False,
            "reinstall": False,
            "reason": "no_releases",
            "version": None,
        }

    # Highest version wins; GitHub's list order breaks ties.
    best = candidates[0]
    for release in candidates[1:]:
        if compare_versions(_release_version(release), _release_version(best)) > 0:
            best = release

    version = _release_version(best)
    tag = str(best.get("tag_name") or "")
    page = str(best.get("html_url") or "")
    asset = _find_asset(best, asset_name)
    checksum_asset = _find_asset(best, CHECKSUM_ASSET)
    download = str((asset or {}).get("browser_download_url") or "")
    info: dict[str, Any] = {
        "channel": channel,
        "available": False,
        "version": version,
        "tag": tag,
        "prerelease": _release_channel_beta(best, version),
        "page": page,
        "published_at": str(best.get("published_at") or ""),
        "notes": _shorten(best.get("body")),
        "asset_name": asset_name,
        "download": download,
        "asset_size": int((asset or {}).get("size") or 0),
        "checksum_url": str((checksum_asset or {}).get("browser_download_url") or ""),
        "reason": "",
        "reinstall": False,
    }
    cmp = compare_versions(version, current_version)
    if cmp < 0:
        info["reason"] = "up_to_date"
        return info
    if cmp == 0:
        # Same version as the installed server: allow reinstalling it on top
        # when the release has the asset.
        info["reason"] = "up_to_date"
        info["reinstall"] = bool(download)
        return info
    if not download:
        info["reason"] = "no_asset"
        return info
    info["available"] = True
    info["reason"] = ""
    return info


def select_channel(
    releases: list[dict],
    channel: str,
    current_version: str,
    asset_name: str,
) -> dict:
    """Pick the newest release of *channel* for *current_version*.

    Newer releases are marked ``available``; the same version with an asset
    is marked ``reinstall`` so it can be installed over the current one.
    """
    if channel not in CHANNELS:
        raise ValueError(f"unknown update channel: {channel!r}")
    return _channel_entry(releases, channel, current_version, asset_name)


# ---------------------------------------------------------------------------
# runtime context / capability
# ---------------------------------------------------------------------------
_ctx: dict[str, Any] = {}
_status_lock = threading.RLock()
_worker_lock = threading.Lock()
_status: dict[str, Any] = {}


def _is_android() -> bool:
    return bool(os.environ.get("ANDROID_ROOT") or os.environ.get("ANDROID_ARGUMENT"))


def _detect_mode(install_root: Path, frozen: bool) -> tuple[str, str]:
    force = os.environ.get("SDRSCAN_UPDATE_FORCE_MODE", "").strip().lower()
    if force in ("tarball", "installer", "unsupported"):
        if force == "unsupported":
            return "unsupported", "Оновлення сервера недоступне на цій платформі"
        return force, ""
    if _is_android():
        return "unsupported", "На Android сервер оновлюється разом із застосунком (APK)"
    if os.name == "nt":
        if frozen:
            return "installer", ""
        return "unsupported", "Оновлення сервера доступне для встановленої версії (інсталятор)"
    if (install_root / "core" / "app" / "main.py").is_file():
        return "tarball", ""
    return "unsupported", "Не знайдено теку встановлення сервера"


def init(
    *,
    install_root: Path | str,
    core_dir: Path | str,
    state_dir: Path | str,
    current_version: str,
    frozen: bool | None = None,
) -> dict:
    """Configure the updater; called once when the server starts."""
    root = Path(install_root).resolve()
    core = Path(core_dir).resolve()
    state = Path(state_dir).resolve()
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else bool(frozen)
    mode, reason = _detect_mode(root, is_frozen)
    status_path = state / STATUS_FILENAME
    with _status_lock:
        _ctx.clear()
        _ctx.update(
            {
                "install_root": root,
                "core_dir": core,
                "state_dir": state,
                "cache_dir": state / CACHE_DIRNAME,
                "status_path": status_path,
                "current_version": str(current_version),
                "frozen": is_frozen,
                "mode": mode,
                "reason": reason,
                "asset": (
                    WINDOWS_ASSET
                    if mode == "installer" or (mode != "tarball" and os.name == "nt")
                    else LINUX_ASSET
                ),
                "started_at": os.getpid(),
            }
        )
        loaded = _load_status_file(status_path)
        current = str(current_version)
        if loaded:
            loaded_state = str(loaded.get("state") or "idle")
            loaded_version = str(loaded.get("version") or "")
            if loaded_state == "restarting":
                if loaded_version and loaded_version == current:
                    loaded.update(
                        state="done",
                        progress=100,
                        message=f"Сервер оновлено до {current}",
                    )
                else:
                    loaded = {
                        "state": "error",
                        "progress": 0,
                        "message": f"Оновлення до {loaded_version} не відбулося",
                        "version": loaded_version or None,
                        "channel": loaded.get("channel"),
                        "from_version": current,
                        "error": f"Оновлення до {loaded_version} не відбулося — запущено {current}",
                    }
            elif loaded_state in ("checking", "downloading", "verifying", "applying"):
                # The process restarted while a job was active (crash/update
                # interrupted); report a clear error instead of staying busy.
                loaded.update(
                    state="error",
                    error="Оновлення було перервано перезапуском сервера",
                    message="Оновлення перервано",
                )
            _status.clear()
            _status.update(loaded)
        else:
            _status.clear()
            _status.update(
                {
                    "state": "idle",
                    "progress": 0,
                    "message": "",
                    "version": None,
                    "channel": None,
                    "from_version": current,
                    "error": "",
                }
            )
        if "updated_at" not in _status:
            _status["updated_at"] = time.time()
        _save_status_locked()
    return context_info()


def context_info() -> dict:
    with _status_lock:
        mode = str(_ctx.get("mode") or "unsupported")
        return {
            "can_update": mode in ("tarball", "installer"),
            "mode": mode,
            "reason": str(_ctx.get("reason") or ""),
            "asset": str(_ctx.get("asset") or LINUX_ASSET),
            "platform": "windows" if os.name == "nt" else "linux",
        }


def _load_status_file(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text("utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:  # noqa: BLE001
        return None


def _save_status_locked() -> None:
    path = _ctx.get("status_path")
    if not isinstance(path, Path):
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(_status, ensure_ascii=False), "utf-8")
        os.replace(tmp, path)
    except Exception:  # noqa: BLE001
        pass


def _set_status(**changes: Any) -> dict:
    with _status_lock:
        _status.update(changes)
        _status["updated_at"] = time.time()
        _save_status_locked()
        return dict(_status)


def get_status() -> dict:
    with _status_lock:
        return dict(_status)


# ---------------------------------------------------------------------------
# public check
# ---------------------------------------------------------------------------
def check_releases(current_version: str | None = None, timeout: float = 8.0) -> dict:
    """Check both channels for the server platform."""
    current = str(current_version or _ctx.get("current_version") or "0")
    info = context_info()
    asset = info["asset"]
    releases = fetch_releases(timeout=timeout)
    channels = {
        channel: select_channel(releases, channel, current, asset)
        for channel in CHANNELS
    }
    return {
        "current": current,
        "platform": info["platform"],
        "asset": asset,
        "can_update": info["can_update"],
        "mode": info["mode"],
        "reason": info["reason"],
        "channels": channels,
    }


# ---------------------------------------------------------------------------
# download / checksum
# ---------------------------------------------------------------------------
def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _expected_checksum(checksum_url: str, asset_name: str, timeout: float = 8.0) -> str | None:
    if not checksum_url:
        return None
    try:
        with _open_url(checksum_url, timeout=timeout) as response:
            text = response.read().decode("utf-8", errors="replace")
    except Exception:  # noqa: BLE001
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


def _download(
    url: str,
    dest: Path,
    progress_cb: Callable[[int, int], None] | None = None,
    timeout: float = 30.0,
) -> None:
    if not url.lower().startswith(("https://", "http://")):
        raise UpdateError("Некоректне посилання на завантаження")
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    try:
        with _open_url(url, timeout=timeout) as response, part.open("wb") as out:
            total_header = response.headers.get("Content-Length") if response.headers else None
            try:
                total = int(total_header or 0)
            except (TypeError, ValueError):
                total = 0
            done = 0
            last_report = 0.0
            while True:
                chunk = response.read(1 << 16)
                if not chunk:
                    break
                done += len(chunk)
                if done > MAX_DOWNLOAD_BYTES:
                    raise UpdateError("Файл оновлення завеликий")
                out.write(chunk)
                now = time.monotonic()
                if progress_cb is not None and (now - last_report >= 0.15 or (total and done >= total)):
                    last_report = now
                    progress_cb(done, total)
        os.replace(part, dest)
    except UpdateError:
        try:
            part.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    except Exception as exc:  # noqa: BLE001
        try:
            part.unlink(missing_ok=True)
        except OSError:
            pass
        raise UpdateError(f"Помилка завантаження оновлення: {exc}") from exc


# ---------------------------------------------------------------------------
# Linux tarball apply
# ---------------------------------------------------------------------------
def _safe_rel(name: str) -> Path:
    rel = Path(name.replace("\\", "/"))
    if rel.is_absolute() or any(part in ("", ".", "..") for part in rel.parts):
        raise UpdateError(f"Небезпечний шлях в архіві оновлення: {name!r}")
    return rel


def _tarball_root(tar: tarfile.TarFile) -> str:
    tops: set[str] = set()
    for member in tar.getmembers():
        rel = _safe_rel(member.name)
        if rel.parts:
            tops.add(rel.parts[0])
        if member.issym() or member.islnk():
            raise UpdateError("Архів оновлення містить посилання")
    if len(tops) != 1:
        raise UpdateError("Некоректна структура архіву оновлення")
    return next(iter(tops))


def _extract_tarball(tar_path: Path, dest: Path) -> Path:
    """Safely extract *tar_path* into *dest*; return the archive root dir."""
    dest.mkdir(parents=True, exist_ok=True)
    try:
        with tarfile.open(tar_path, "r:gz") as tar:
            top = _tarball_root(tar)
            for member in tar.getmembers():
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
                    raise UpdateError(f"Непідтримуваний елемент архіву: {member.name!r}")
    except UpdateError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise UpdateError(f"Не вдалося розпакувати оновлення: {exc}") from exc
    root = dest / top
    if not (root / "core" / "app" / "main.py").is_file():
        raise UpdateError("Архів оновлення не містить ядра сервера")
    return root


def apply_linux_tarball(
    tar_path: Path,
    install_root: Path,
    *,
    progress_cb: Callable[[str, int], None] | None = None,
) -> dict:
    """Unpack *tar_path* and copy release files over *install_root*.

    ``config.json`` (user configuration) is never overwritten, and files not
    present in the tarball (``.venv``, ``data/``, recordings, logs) stay
    untouched.
    """
    root = Path(install_root)
    update_dir = root / ".update"
    update_dir.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="extract-", dir=str(update_dir)))
    try:
        extracted = _extract_tarball(Path(tar_path), work)
        if progress_cb:
            progress_cb("Копіювання файлів…", 60)
        files = [p for p in extracted.rglob("*") if p.is_file()]
        total = max(1, len(files))
        copied = 0
        for source in files:
            rel = source.relative_to(extracted)
            rel_posix = rel.as_posix()
            if rel_posix == "config.json" or rel_posix.startswith((".venv/", "data/")):
                continue
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name(target.name + ".update-tmp")
            shutil.copy2(source, tmp)
            os.replace(tmp, target)
            copied += 1
            if progress_cb:
                progress_cb("Копіювання файлів…", 60 + int(35 * copied / total))
        return {"copied": copied, "skipped": len(files) - copied}
    finally:
        shutil.rmtree(work, ignore_errors=True)


# ---------------------------------------------------------------------------
# restart helpers
# ---------------------------------------------------------------------------
_RESTART_HELPER_SOURCE = """# SPDX-License-Identifier: GPL-3.0-or-later
# Generated by SDR Scan self-update: wait for the old server process to exit
# and start the updated core detached from the old session.
import json
import os
import subprocess
import sys
import time

pid = int(sys.argv[1])
cfg = json.loads(open(sys.argv[2], "r", encoding="utf-8").read())


def alive(process_id):
    try:
        os.kill(process_id, 0)
        return True
    except OSError:
        return False


deadline = time.time() + 25.0
while time.time() < deadline and alive(pid):
    time.sleep(0.2)
log = open(cfg["log"], "ab")
env = os.environ.copy()
env.update(cfg.get("env") or {})
subprocess.Popen(
    cfg["cmd"],
    cwd=cfg.get("cwd") or None,
    env=env,
    stdin=subprocess.DEVNULL,
    stdout=log,
    stderr=subprocess.STDOUT,
    start_new_session=True,
    close_fds=True,
)
"""


def _write_restart_flag(state_dir: Path, version: str) -> None:
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
        (state_dir / RESTART_FLAG).write_text(
            json.dumps({"version": version, "pid": os.getpid()}), "utf-8"
        )
    except Exception:  # noqa: BLE001
        pass


def _schedule_posix_restart(version: str) -> None:
    """Restart the core after the HTTP response has been flushed."""
    if os.environ.get("SDRSCAN_UPDATE_SKIP_RESTART", "") == "1":
        _set_status(state="done", progress=100, message=f"Сервер оновлено до {version}")
        return
    state_dir = Path(_ctx["state_dir"])
    core_dir = Path(_ctx["core_dir"])
    install_root = Path(_ctx["install_root"])
    _write_restart_flag(state_dir, version)
    _set_status(state="restarting", progress=100, message=f"Перезапуск сервера {version}…")

    def _exit_later(code: int = 0, delay: float = 1.0) -> None:
        def _do_exit() -> None:
            os._exit(code)

        threading.Timer(delay, _do_exit).start()

    if os.environ.get("SDRSCAN_GUI_MANAGED", "") == "1":
        # The GUI owns the core process and restarts it when it sees
        # update-restart.flag after the child exits.
        _exit_later(0)
        return
    if os.environ.get("INVOCATION_ID"):
        # Started by systemd (Restart=on-failure): a non-zero exit makes
        # systemd start the updated binary/scripts again.
        _exit_later(1, delay=0.8)
        return
    # Plain run.sh / console invocation: spawn a detached helper that waits
    # for this PID to vanish and relaunches the same interpreter/module.
    try:
        update_dir = install_root / ".update"
        update_dir.mkdir(parents=True, exist_ok=True)
        helper = update_dir / RESTART_HELPER
        helper.write_text(_RESTART_HELPER_SOURCE, "utf-8")
        cfg_path = update_dir / "restart.json"
        env_overrides = {}
        old_pythonpath = os.environ.get("PYTHONPATH", "")
        env_overrides["PYTHONPATH"] = str(core_dir) + (
            os.pathsep + old_pythonpath if old_pythonpath else ""
        )
        cmd = [sys.executable, "-m", "app.main"]
        cfg_path.write_text(
            json.dumps(
                {
                    "cmd": cmd,
                    "cwd": str(core_dir),
                    "env": env_overrides,
                    "log": str(update_dir / "update.log"),
                },
                ensure_ascii=False,
            ),
            "utf-8",
        )
        subprocess.Popen(
            [sys.executable, str(helper), str(os.getpid()), str(cfg_path)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
            cwd=str(core_dir),
        )
    except Exception as exc:  # noqa: BLE001
        raise UpdateError(f"Не вдалося підготувати перезапуск сервера: {exc}") from exc
    _exit_later(0, delay=1.2)


def _launch_windows_installer(installer: Path) -> None:
    """Run the Inno Setup installer silently, elevating via UAC if needed."""
    args = (
        "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP- "
        "/CLOSEAPPLICATIONS /FORCECLOSEAPPLICATIONS /UPDATE=1 "
        '/MERGETASKS="!sdrplay,!desktopicon"'
    )
    if os.environ.get("SDRSCAN_UPDATE_DRY_RUN", "") == "1":
        return
    if os.name != "nt":
        raise UpdateError("Інсталятор Windows недоступний на цій платформі")
    import ctypes  # noqa: PLC0415

    shell32 = ctypes.windll.shell32
    shell32.ShellExecuteW.restype = ctypes.c_void_p
    result = shell32.ShellExecuteW(
        None,
        "runas",
        str(installer),
        args,
        str(installer.parent),
        0,  # SW_HIDE
    )
    if int(result or 0) <= 32:
        raise UpdateError(
            "Не вдалося запустити інсталятор оновлення "
            "(можливо, скасовано запит адміністратора)"
        )


def _schedule_windows_restart(version: str) -> None:
    if os.environ.get("SDRSCAN_UPDATE_SKIP_RESTART", "") == "1" or os.environ.get(
        "SDRSCAN_UPDATE_DRY_RUN", ""
    ) == "1":
        _set_status(state="done", progress=100, message=f"Сервер оновлено до {version}")
        return
    _set_status(state="restarting", progress=100, message="Інсталятор оновлює сервер…")

    def _exit_later() -> None:
        threading.Timer(1.2, lambda: os._exit(0)).start()

    _exit_later()


# ---------------------------------------------------------------------------
# update worker
# ---------------------------------------------------------------------------
def _worker_update(channel: str, expected_version: str | None) -> None:
    try:
        _set_status(
            state="checking",
            progress=0,
            message="Перевірка оновлень…",
            error="",
            channel=channel,
            version=expected_version or None,
        )
        current = str(_ctx["current_version"])
        info = check_releases(current)
        if not info["can_update"]:
            raise UpdateError(info["reason"] or "Оновлення сервера недоступне")
        release = info["channels"].get(channel)
        if not release or not (release.get("available") or release.get("reinstall")):
            raise UpdateError("Немає новішої або поточної версії для вибраного каналу")
        version = str(release["version"])
        if expected_version and expected_version not in (version, release.get("tag")):
            raise UpdateError(
                f"На сервері доступна інша версія ({version}); оновіть список і спробуйте ще раз"
            )
        asset_name = str(release.get("asset_name") or info["asset"])
        url = str(release.get("download") or "")
        cache_dir = Path(_ctx["cache_dir"])
        target = cache_dir / asset_name
        _set_status(
            state="downloading",
            version=version,
            progress=0,
            message=f"Завантаження {asset_name}…",
        )

        def on_progress(done: int, total: int) -> None:
            if total > 0:
                pct = max(0, min(95, int(done * 95 / total)))
            else:
                pct = min(50, max(0, done // (256 * 1024)))
            _set_status(
                state="downloading",
                version=version,
                progress=pct,
                message=f"Завантаження {asset_name}… {done // 1024} КБ",
            )

        _download(url, target, progress_cb=on_progress)
        _set_status(
            state="verifying",
            version=version,
            progress=96,
            message="Перевірка цілісності…",
        )
        expected = _expected_checksum(str(release.get("checksum_url") or ""), asset_name)
        if expected:
            actual = _sha256_file(target)
            if actual.lower() != expected.lower():
                try:
                    target.unlink(missing_ok=True)
                except OSError:
                    pass
                raise UpdateError("Контрольна сума завантаженого файлу не збігається")

        mode = str(_ctx["mode"])
        if mode == "installer":
            _set_status(
                state="applying",
                version=version,
                progress=100,
                message="Запуск інсталятора оновлення…",
            )
            _launch_windows_installer(target)
            _schedule_windows_restart(version)
            return
        if mode == "tarball":
            _set_status(
                state="applying",
                version=version,
                progress=50,
                message="Встановлення оновлення…",
            )

            def apply_progress(message: str, pct: int) -> None:
                _set_status(
                    state="applying",
                    version=version,
                    progress=min(99, pct),
                    message=message,
                )

            result = apply_linux_tarball(
                target, Path(_ctx["install_root"]), progress_cb=apply_progress
            )
            if result.get("copied", 0) <= 0:
                raise UpdateError("Архів оновлення не містить файлів для встановлення")
            _schedule_posix_restart(version)
            return
        raise UpdateError("Оновлення сервера недоступне на цій платформі")
    except Exception as exc:  # noqa: BLE001
        message = str(exc) or exc.__class__.__name__
        _set_status(
            state="error",
            progress=0,
            error=message,
            message=f"Помилка оновлення: {message}",
        )
    finally:
        try:
            _worker_lock.release()
        except RuntimeError:
            pass


def start_update(channel: str, expected_version: str | None = None) -> dict:
    """Start a background update for *channel*; returns the status snapshot."""
    if channel not in CHANNELS:
        raise UpdateError("Невідомий канал оновлення")
    info = context_info()
    if not info["can_update"]:
        raise UpdateError(info["reason"] or "Оновлення сервера недоступне")
    with _status_lock:
        state = str(_status.get("state") or "idle")
        if state in ACTIVE_STATES:
            raise UpdateError("Оновлення вже виконується")
    if not _worker_lock.acquire(blocking=False):
        raise UpdateError("Оновлення вже виконується")
    _set_status(
        state="checking",
        progress=0,
        message="Перевірка оновлень…",
        error="",
        channel=channel,
        version=expected_version or None,
        from_version=str(_ctx.get("current_version") or ""),
    )
    threading.Thread(
        target=_worker_update,
        args=(channel, expected_version),
        name="sdrscan-updater",
        daemon=True,
    ).start()
    return get_status()


def _reset_for_tests() -> None:
    """Reset module state (used by unit tests only)."""
    with _status_lock:
        _ctx.clear()
        _status.clear()
    if _worker_lock.locked():
        try:
            _worker_lock.release()
        except RuntimeError:
            pass
