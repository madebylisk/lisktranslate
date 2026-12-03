# -*- mode: python ; coding: utf-8 -*-
"""Windows folder build. Run scripts/build.ps1, which calls this spec."""

from pathlib import Path

from PyInstaller.utils.hooks import (
    collect_data_files,
    collect_dynamic_libs,
    collect_submodules,
)

root = Path(SPECPATH)

try:
    import fugashi
except ImportError as exc:
    raise SystemExit(
        "This Python does not have LiskTranslate installed. "
        "From the repo: python -m venv .venv; .\\.venv\\Scripts\\activate; pip install -e ."
    ) from exc

libs = Path(fugashi.__file__).resolve().parents[1] / "fugashi.libs"
binaries = [(str(path), "fugashi.libs") for path in libs.glob("*.dll")]
binaries += collect_dynamic_libs("winrt")

datas = []
datas += collect_data_files("lisktranslate")
datas += collect_data_files("unidic_lite")
datas += collect_data_files("jamdict")

hiddenimports = [
    "oneocr",
    "winocr",
    "fugashi",
    "unidic_lite",
    "jamdict",
    "winrt.windows.media.ocr",
    "winrt.windows.globalization",
    "winrt.windows.storage.streams",
    "winrt.windows.graphics.imaging",
]
hiddenimports += collect_submodules("jamdict")
hiddenimports += collect_submodules("winrt")

# Widgets-only app. These Qt modules are what make a PySide6 folder huge.
excludes = [
    "cv2",
    "tkinter",
    "PySide6.Qt3DAnimation",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DExtras",
    "PySide6.Qt3DInput",
    "PySide6.Qt3DLogic",
    "PySide6.Qt3DRender",
    "PySide6.QtBluetooth",
    "PySide6.QtCharts",
    "PySide6.QtDataVisualization",
    "PySide6.QtDesigner",
    "PySide6.QtGraphs",
    "PySide6.QtGraphsWidgets",
    "PySide6.QtHelp",
    "PySide6.QtHttpServer",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtNetworkAuth",
    "PySide6.QtNfc",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.QtPositioning",
    "PySide6.QtQml",
    "PySide6.QtQuick",
    "PySide6.QtQuick3D",
    "PySide6.QtQuickControls2",
    "PySide6.QtQuickWidgets",
    "PySide6.QtRemoteObjects",
    "PySide6.QtScxml",
    "PySide6.QtSensors",
    "PySide6.QtSerialPort",
    "PySide6.QtSpatialAudio",
    "PySide6.QtSql",
    "PySide6.QtStateMachine",
    "PySide6.QtSvg",
    "PySide6.QtSvgWidgets",
    "PySide6.QtTest",
    "PySide6.QtTextToSpeech",
    "PySide6.QtWebChannel",
    "PySide6.QtWebEngine",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineQuick",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebSockets",
]

a = Analysis(
    [str(root / "lisktranslate" / "__main__.py")],
    pathex=[str(root)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="LiskTranslate",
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
    icon=str(root / "lisktranslate" / "icon.ico"),
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="LiskTranslate",
)
