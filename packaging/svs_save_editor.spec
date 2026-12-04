# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the SVS Save Editor.

Build from the repository root with:
    pyinstaller --noconfirm --clean packaging/svs_save_editor.spec
"""

import os
import sys

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))
ASSETS = os.path.join(SPECPATH, "assets")

datas = [
    (os.path.join(ROOT, "svs_save_editor.ui"), "."),
    (os.path.join(ASSETS, "svs_save_editor.png"), "."),
]
if sys.platform == "win32":
    datas.append((os.path.join(ASSETS, "svs_save_editor.ico"), "."))

a = Analysis(
    [os.path.join(ROOT, "svs_save_gui.py")],
    pathex=[ROOT],
    binaries=[],
    datas=datas,
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="SVS_Save_Editor",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=os.path.join(ASSETS, "svs_save_editor.ico" if sys.platform == "win32" else "svs_save_editor.png"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="SVS_Save_Editor",
)
