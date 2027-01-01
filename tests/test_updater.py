# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests for the server silent self-updater (app.updater)."""
from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "server" / "core"))

from app import updater  # noqa: E402


def make_tarball(path: Path, files: dict[str, tuple[bytes, int]], top: str = "sdrscan-server-linux") -> None:
    with tarfile.open(path, "w:gz") as tar:
        for rel, (data, mode) in files.items():
            info = tarfile.TarInfo(f"{top}/{rel}")
            info.size = len(data)
            info.mode = mode
            tar.addfile(info, io.BytesIO(data))


class UpdateSelectionTests(unittest.TestCase):
    def test_version_order(self) -> None:
        self.assertGreater(updater.compare_versions("0.2.5f", "0.2.5e"), 0)
        self.assertGreater(updater.compare_versions("0.2.6", "0.2.5e"), 0)
        self.assertGreater(updater.compare_versions("0.2.5", "0.2.5e"), 0)
        self.assertLess(updater.compare_versions("0.2.5e", "0.2.5"), 0)
        self.assertGreater(updater.compare_versions("0.2.6", "0.2.6f"), 0)
        self.assertLess(updater.compare_versions("0.2.6f", "0.2.6"), 0)
        self.assertGreater(updater.compare_versions("0.2.6f", "0.2.6a"), 0)
        self.assertGreater(updater.compare_versions("0.2.7a", "0.2.6"), 0)
        self.assertEqual(updater.compare_versions("v0.2.5e", "0.2.5E"), 0)
        self.assertTrue(updater.is_beta_version("0.2.5e"))
        self.assertTrue(updater.is_beta_version("v1.0.0-beta1"))
        self.assertFalse(updater.is_beta_version("0.2.6"))

    @staticmethod
    def release(version: str, *, prerelease: bool = False, asset: str = "sdrscan-server-linux.tar.gz") -> dict:
        assets = [
            {
                "name": asset,
                "browser_download_url": f"https://example.test/v{version}/{asset}",
                "size": 100,
            },
            {
                "name": "SHA256-distrib.txt",
                "browser_download_url": f"https://example.test/v{version}/SHA256-distrib.txt",
                "size": 10,
            },
        ]
        return {
            "tag_name": f"v{version}",
            "prerelease": prerelease,
            "draft": False,
            "html_url": f"https://example.test/v{version}",
            "body": f"Notes for {version}",
            "published_at": "2026-12-27T00:00:00Z",
            "assets": assets,
        }

    def test_channels(self) -> None:
        releases = [
            self.release("0.2.7a", prerelease=True),
            self.release("0.2.6"),
            self.release("0.2.5d", prerelease=True),
        ]
        stable = updater.select_channel(releases, "stable", "0.2.5e", updater.LINUX_ASSET)
        beta = updater.select_channel(releases, "beta", "0.2.5e", updater.LINUX_ASSET)
        self.assertTrue(stable["available"])
        self.assertEqual(stable["version"], "0.2.6")
        self.assertFalse(stable["prerelease"])
        self.assertTrue(beta["available"])
        self.assertEqual(beta["version"], "0.2.7a")
        self.assertTrue(beta["prerelease"])

    def test_up_to_date_and_missing_asset(self) -> None:
        releases = [self.release("0.2.6"), self.release("0.2.8a", prerelease=True)]
        stable = updater.select_channel(releases, "stable", "0.2.6", updater.LINUX_ASSET)
        self.assertFalse(stable["available"])
        self.assertEqual(stable["reason"], "up_to_date")
        self.assertTrue(stable["reinstall"])
        beta = updater.select_channel(releases, "beta", "0.2.8a", updater.LINUX_ASSET)
        self.assertFalse(beta["available"])
        self.assertEqual(beta["reason"], "up_to_date")
        self.assertTrue(beta["reinstall"])
        missing = updater.select_channel(
            [self.release("0.3.0", asset="other.bin")],
            "stable",
            "0.2.6",
            updater.LINUX_ASSET,
        )
        self.assertFalse(missing["available"])
        self.assertEqual(missing["reason"], "no_asset")
        self.assertFalse(missing["reinstall"])
        # The newest release is the same version but has no asset: no reinstall.
        same_missing = updater.select_channel(
            [self.release("0.2.6", asset="other.bin")],
            "stable",
            "0.2.6",
            updater.LINUX_ASSET,
        )
        self.assertEqual(same_missing["reason"], "up_to_date")
        self.assertFalse(same_missing["reinstall"])
        # The newest release is older than the installed version: not reinstallable.
        older = updater.select_channel(
            [self.release("0.2.5")],
            "stable",
            "0.2.6",
            updater.LINUX_ASSET,
        )
        self.assertEqual(older["reason"], "up_to_date")
        self.assertFalse(older["reinstall"])
        empty = updater.select_channel([], "stable", "0.2.6", updater.LINUX_ASSET)
        self.assertFalse(empty["available"])
        self.assertEqual(empty["reason"], "no_releases")
        self.assertFalse(empty["reinstall"])


class TarballApplyTests(unittest.TestCase):
    def test_apply_preserves_config_and_user_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "sdrscan-server-linux"
            (root / "core" / "app").mkdir(parents=True)
            (root / "core" / "app" / "main.py").write_text("old", "utf-8")
            (root / "config.json").write_text('{"port": 12345}', "utf-8")
            (root / ".venv").mkdir()
            (root / ".venv" / "marker").write_text("keep", "utf-8")
            (root / "data").mkdir()
            (root / "data" / "rec.wav").write_bytes(b"keep")
            archive = base / "update.tar.gz"
            make_tarball(
                archive,
                {
                    "config.json": (b'{"port": 47391}', 0o644),
                    "core/app/main.py": (b"new code", 0o644),
                    "linux/run.sh": (b"#!/bin/sh\necho new\n", 0o755),
                    "README.md": (b"new readme", 0o644),
                },
            )
            result = updater.apply_linux_tarball(archive, root)
            self.assertEqual((root / "core" / "app" / "main.py").read_text("utf-8"), "new code")
            self.assertEqual((root / "README.md").read_text("utf-8"), "new readme")
            self.assertEqual((root / "linux" / "run.sh").read_text("utf-8"), "#!/bin/sh\necho new\n")
            self.assertEqual((root / "config.json").read_text("utf-8"), '{"port": 12345}')
            self.assertEqual((root / ".venv" / "marker").read_text("utf-8"), "keep")
            self.assertEqual((root / "data" / "rec.wav").read_bytes(), b"keep")
            self.assertEqual(result["copied"], 3)

    def test_rejects_unsafe_archive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "sdrscan-server-linux"
            (root / "core" / "app").mkdir(parents=True)
            (root / "core" / "app" / "main.py").write_text("old", "utf-8")
            archive = base / "bad.tar.gz"
            with tarfile.open(archive, "w:gz") as tar:
                info = tarfile.TarInfo("../escape.txt")
                data = b"boom"
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
            with self.assertRaises(updater.UpdateError):
                updater.apply_linux_tarball(archive, root)
            self.assertFalse((base / "escape.txt").exists())


class UpdateJobTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.root = self.base / "sdrscan-server-linux"
        (self.root / "core" / "app").mkdir(parents=True)
        (self.root / "core" / "app" / "main.py").write_text("old core", "utf-8")
        (self.root / "config.json").write_text('{"user": true}', "utf-8")
        self.state = self.base / "state"
        self.state.mkdir()
        self.archive = self.base / "asset.tar.gz"
        make_tarball(
            self.archive,
            {
                "config.json": (b'{"default": true}', 0o644),
                "core/app/main.py": (b"new core v0.2.7a", 0o644),
                "core/app/updater.py": (b"# updater", 0o644),
                "linux/run.sh": (b"#!/bin/sh\n", 0o755),
            },
        )
        self.asset_bytes = self.archive.read_bytes()
        self.sha = hashlib.sha256(self.asset_bytes).hexdigest()
        self.server: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None
        self.base_url = ""

    def tearDown(self) -> None:
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
        if self.thread is not None:
            self.thread.join(timeout=3)
        updater._reset_for_tests()
        self._tmp.cleanup()

    def start_http(self, *, checksum_text: str | None = None, release_version: str = "0.2.7a") -> None:
        asset_bytes = self.asset_bytes
        checksum_body = checksum_text if checksum_text is not None else f"{self.sha}  Сервер/Linux/{updater.LINUX_ASSET}\n"
        release = {
            "tag_name": f"v{release_version}",
            "prerelease": True,
            "draft": False,
            "html_url": "https://example.test/release",
            "body": "Beta notes",
            "published_at": "2026-12-27T00:00:00Z",
            "assets": [
                {
                    "name": updater.LINUX_ASSET,
                    "browser_download_url": "",
                    "size": len(asset_bytes),
                },
                {
                    "name": updater.CHECKSUM_ASSET,
                    "browser_download_url": "",
                    "size": len(checksum_body.encode("utf-8")),
                },
            ],
        }

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:  # noqa: D401
                pass

            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/releases":
                    payload = json.dumps([release]).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                elif self.path == f"/v{release_version}/{updater.LINUX_ASSET}":
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(asset_bytes)))
                    self.end_headers()
                    self.wfile.write(asset_bytes)
                elif self.path == f"/v{release_version}/{updater.CHECKSUM_ASSET}":
                    body = checksum_body.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.end_headers()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        host, port = self.server.server_address
        self.base_url = f"http://{host}:{port}"
        release["assets"][0]["browser_download_url"] = f"{self.base_url}/v{release_version}/{updater.LINUX_ASSET}"
        release["assets"][1]["browser_download_url"] = f"{self.base_url}/v{release_version}/{updater.CHECKSUM_ASSET}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def env(self) -> dict[str, str]:
        return {
            "SDRSCAN_UPDATE_API_URL": f"{self.base_url}/releases",
            "SDRSCAN_UPDATE_FORCE_MODE": "tarball",
            "SDRSCAN_UPDATE_SKIP_RESTART": "1",
        }

    def wait_terminal(self, timeout: float = 10.0) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            status = updater.get_status()
            if status.get("state") in ("done", "error"):
                return status
            time.sleep(0.05)
        raise AssertionError(f"update did not finish: {updater.get_status()}")

    def test_check_releases_via_http(self) -> None:
        self.start_http()
        with mock.patch.dict(os.environ, self.env(), clear=False):
            updater.init(
                install_root=self.root,
                core_dir=self.root / "core",
                state_dir=self.state,
                current_version="0.2.5e",
                frozen=False,
            )
            info = updater.check_releases()
        self.assertTrue(info["can_update"])
        self.assertEqual(info["channels"]["beta"]["version"], "0.2.7a")
        self.assertTrue(info["channels"]["beta"]["available"])
        self.assertFalse(info["channels"]["stable"]["available"])
        self.assertEqual(info["channels"]["stable"]["reason"], "no_releases")

    def test_same_version_reinstall_job(self) -> None:
        self.start_http()
        with mock.patch.dict(os.environ, self.env(), clear=False):
            updater.init(
                install_root=self.root,
                core_dir=self.root / "core",
                state_dir=self.state,
                current_version="0.2.7a",
                frozen=False,
            )
            info = updater.check_releases()
            self.assertFalse(info["channels"]["beta"]["available"])
            self.assertTrue(info["channels"]["beta"]["reinstall"])
            self.assertEqual(info["channels"]["beta"]["reason"], "up_to_date")
            # Simulate a damaged/outdated file in the current install.
            (self.root / "core" / "app" / "main.py").write_text("damaged", "utf-8")
            status = updater.start_update("beta", "0.2.7a")
            self.assertEqual(status["state"], "checking")
            final = self.wait_terminal()
        self.assertEqual(final["state"], "done", final)
        self.assertEqual(final["version"], "0.2.7a")
        self.assertEqual((self.root / "core" / "app" / "main.py").read_text("utf-8"), "new core v0.2.7a")
        self.assertEqual((self.root / "config.json").read_text("utf-8"), '{"user": true}')
        self.assertEqual((self.root / "core" / "app" / "updater.py").read_text("utf-8"), "# updater")

    def test_silent_tarball_update_job(self) -> None:
        self.start_http()
        with mock.patch.dict(os.environ, self.env(), clear=False):
            updater.init(
                install_root=self.root,
                core_dir=self.root / "core",
                state_dir=self.state,
                current_version="0.2.5e",
                frozen=False,
            )
            status = updater.start_update("beta", "0.2.7a")
            self.assertEqual(status["state"], "checking")
            final = self.wait_terminal()
        self.assertEqual(final["state"], "done", final)
        self.assertEqual(final["version"], "0.2.7a")
        self.assertEqual(final["progress"], 100)
        self.assertEqual((self.root / "core" / "app" / "main.py").read_text("utf-8"), "new core v0.2.7a")
        self.assertTrue((self.root / "core" / "app" / "updater.py").is_file())
        self.assertEqual((self.root / "config.json").read_text("utf-8"), '{"user": true}')
        # A new server process reports the completed update after restart.
        with mock.patch.dict(os.environ, self.env(), clear=False):
            updater.init(
                install_root=self.root,
                core_dir=self.root / "core",
                state_dir=self.state,
                current_version="0.2.7a",
                frozen=False,
            )
            restarted = updater.get_status()
        self.assertEqual(restarted["state"], "done")
        self.assertEqual(restarted["version"], "0.2.7a")

    def test_checksum_mismatch_leaves_files_untouched(self) -> None:
        self.start_http(checksum_text="0" * 64 + f"  {updater.LINUX_ASSET}\n")
        with mock.patch.dict(os.environ, self.env(), clear=False):
            updater.init(
                install_root=self.root,
                core_dir=self.root / "core",
                state_dir=self.state,
                current_version="0.2.5e",
                frozen=False,
            )
            updater.start_update("beta", "0.2.7a")
            final = self.wait_terminal()
        self.assertEqual(final["state"], "error")
        self.assertIn("сума", final["error"].lower())
        self.assertEqual((self.root / "core" / "app" / "main.py").read_text("utf-8"), "old core")
        self.assertEqual((self.root / "config.json").read_text("utf-8"), '{"user": true}')

    def test_rejects_unknown_channel_and_running_job(self) -> None:
        with mock.patch.dict(os.environ, self.env(), clear=False):
            updater.init(
                install_root=self.root,
                core_dir=self.root / "core",
                state_dir=self.state,
                current_version="0.2.5e",
                frozen=False,
            )
            with self.assertRaises(updater.UpdateError):
                updater.start_update("nightly")
            updater._set_status(state="downloading")
            with self.assertRaises(updater.UpdateError):
                updater.start_update("beta")


class ClientChannelTests(unittest.TestCase):
    """The Qt client release selector uses the same channel rules."""

    def test_client_stable_and_beta(self) -> None:
        sys.path.insert(0, str(ROOT / "client" / "linux" / "sdrscan_qt"))
        import qt_backend as backend

        asset = backend.UPDATE_ASSET

        def rel(version: str, prerelease: bool) -> dict:
            return {
                "tag_name": f"v{version}",
                "prerelease": prerelease,
                "draft": False,
                "html_url": f"https://example.test/v{version}",
                "body": f"notes {version}",
                "assets": [
                    {
                        "name": asset,
                        "browser_download_url": f"https://example.test/v{version}/{asset}",
                        "size": 10,
                    }
                ],
            }

        releases = [rel("0.2.7a", True), rel("0.2.6", False), rel("0.2.5e", True)]
        info = {
            ch: backend.select_release_channel(releases, ch, "0.2.5e", asset)
            for ch in backend.UPDATE_CHANNELS
        }
        self.assertEqual(info["stable"]["version"], "0.2.6")
        self.assertTrue(info["stable"]["available"])
        self.assertEqual(info["beta"]["version"], "0.2.7a")
        self.assertTrue(info["beta"]["available"])
        self.assertTrue(backend.is_beta_version("0.2.5e"))
        self.assertEqual(backend.channel_for_version("0.2.5e"), "beta")
        self.assertEqual(backend.channel_for_version("0.2.6"), "stable")
        latest = backend.select_release_channel(releases, "beta", "0.2.7a", asset)
        self.assertFalse(latest["available"])
        self.assertEqual(latest["reason"], "up_to_date")
        self.assertTrue(latest["reinstall"])
        # Stable channel is older than the installed beta: not reinstallable.
        older = backend.select_release_channel(releases, "stable", "0.2.7a", asset)
        self.assertFalse(older["available"])
        self.assertFalse(older["reinstall"])
        self.assertEqual(older["reason"], "up_to_date")
        # Same version without the asset: not reinstallable.
        no_asset = [rel("0.2.7a", True)]
        no_asset[0]["assets"] = []
        missing = backend.select_release_channel(no_asset, "beta", "0.2.7a", asset)
        self.assertFalse(missing["available"])
        self.assertFalse(missing["reinstall"])
        self.assertEqual(missing["reason"], "up_to_date")
        # The auto-check helper only reports genuine newer versions.
        with mock.patch.object(backend, "check_updates", return_value={"channels": {"beta": latest}}):
            self.assertIsNone(backend.check_for_update(asset, "beta"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
