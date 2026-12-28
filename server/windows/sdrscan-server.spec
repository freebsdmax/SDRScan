# -*- mode: python ; coding: utf-8 -*-
# PyInstaller ONEDIR build of the SDR Scan server (Windows).
#
# Onedir (exe + _internal folder) is intentional: a one-file exe has to unpack
# its whole Python runtime into %TEMP%\_MEI* on every start.  When the fresh
# installer starts the server immediately after an update, antivirus scanning
# of the just-written exe can interrupt that extraction and Python then dies
# with "Failed to import encodings module / ModuleNotFoundError: encodings".
# A onedir build starts directly from Program Files with no temp extraction.
#
#   pyinstaller --noconfirm --clean --distpath dist/windows/build \
#               --workpath dist/windows/pywork server/windows/sdrscan-server.spec
import os
from PyInstaller.utils.hooks import collect_submodules

spec_dir = os.path.abspath(SPECPATH)
repo_root = os.path.abspath(os.path.join(spec_dir, "..", ".."))
core_dir = os.path.join(repo_root, "server", "core")
entry_point = os.path.join(repo_root, "server", "tools", "run_server.py")
icon_file = os.path.join(repo_root, "installer", "windows", "server.ico")

hiddenimports = ["wsproto", "h11"]
hiddenimports += collect_submodules("uvicorn")
hiddenimports += collect_submodules("websockets")

a = Analysis(
    [entry_point],
    pathex=[core_dir],
    binaries=[],
    datas=[],
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="sdrscan-server",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=icon_file if os.path.exists(icon_file) else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="sdrscan-server",
)
