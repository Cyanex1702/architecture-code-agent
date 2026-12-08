# -*- mode: python ; coding: utf-8 -*-

from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files

datas = [
    ("agent_app/assets/prompts", "agent_app/assets/prompts"),
    ("agent_app/assets/schemas", "agent_app/assets/schemas"),
]
if Path("agent_app/assets/web").is_dir():
    datas.append(("agent_app/assets/web", "agent_app/assets/web"))
datas += collect_data_files("certifi")

hiddenimports = [
    "win32crypt",
    "win32job",
    "win32api",
    "win32con",
]

a = Analysis(
    ["launcher.py"],
    pathex=[],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "pytest",
        "_pytest",
        "pytest_cov",
        "coverage",
        "pluggy",
        "iniconfig",
        "py",
        "ruff",
        "PyInstaller",
        "setuptools",
        "pip",
        "wheel",
    ],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="ArchitectureCodeAgent",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
