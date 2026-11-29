# -*- mode: python ; coding: utf-8 -*-
"""
NovaDAW.spec - Configuration PyInstaller (--onedir) pour l'empaquetage Windows de NovaDAW.
"""
from pathlib import Path
from PyInstaller.utils.hooks import collect_submodules

PROJECT_ROOT = Path(SPECPATH).resolve()

datas = [
    (str(PROJECT_ROOT / "assets"), "assets"),
    (str(PROJECT_ROOT / "presets"), "presets"),
    (str(PROJECT_ROOT / "core" / "bin" / "nova_dsp.dll"), "core/bin"),
    (str(PROJECT_ROOT / "core" / "bin" / "vst2_bridge_x86.exe"), "core/bin"),
    (str(PROJECT_ROOT / "core" / "bin" / "vst3_bridge_x64.exe"), "core/bin"),
    (str(PROJECT_ROOT / "LICENSE"), "."),
    (str(PROJECT_ROOT / "THIRD_PARTY_LICENSES.md"), "."),
]

binaries = []

hiddenimports = []
hiddenimports += collect_submodules("plugins")
hiddenimports += collect_submodules("core.actions")

a = Analysis(
    [str(PROJECT_ROOT / "main.py")],
    pathex=[str(PROJECT_ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest", "_pytest"],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="NovaDAW",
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
    icon=str(PROJECT_ROOT / "assets" / "nova_icon.ico"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="NovaDAW",
)
