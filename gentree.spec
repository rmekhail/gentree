# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for Gentree (optional packaging; not built or tested yet).
# Usage (PyInstaller is not a project dependency):
#     pip install pyinstaller
#     pyinstaller gentree.spec
# Produces dist/Gentree/ (one-folder build) and, on macOS, dist/Gentree.app.
import sys
from pathlib import Path

ROOT = Path(SPECPATH)  # noqa: F821 - provided by PyInstaller

a = Analysis(  # noqa: F821
    [str(ROOT / "src" / "gentree" / "__main__.py")],
    pathex=[str(ROOT / "src")],
    binaries=[],
    datas=[],
    # bson is imported lazily by pymongo's package layout; list it explicitly.
    hiddenimports=["bson", "bson.codec_options"],
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "pytest", "hypothesis", "mypy", "ruff"],
    noarchive=False,
)
pyz = PYZ(a.pure)  # noqa: F821

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Gentree",
    debug=False,
    strip=False,
    upx=False,
    console=False,  # GUI app: no terminal window
)
coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="Gentree",
)

if sys.platform == "darwin":
    app = BUNDLE(  # noqa: F821
        coll,
        name="Gentree.app",
        bundle_identifier="org.gentree.Gentree",
        info_plist={"NSHighResolutionCapable": True},
    )
