# Build dist\LiskTranslate-windows.zip from the repo virtualenv.
$ErrorActionPreference = "Stop"
$root = Resolve-Path (Join-Path $PSScriptRoot "..")
Set-Location $root

$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    throw "Missing $python. Run: python -m venv .venv; .\.venv\Scripts\pip install -e ."
}

& $python -m pip install "pyinstaller>=6.11"
if ($LASTEXITCODE -ne 0) { throw "Could not install PyInstaller." }

& $python -m PyInstaller --noconfirm --clean (Join-Path $root "lisktranslate.spec")
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed." }

$internal = Join-Path $root "dist\LiskTranslate\_internal"
$pyside = Join-Path $internal "PySide6"
if (Test-Path $pyside) {
    # The hook still copies Qt modules this app never loads.
    $drop = @(
        "qml",
        "translations",
        "Qt6WebEngine*",
        "Qt6Pdf*",
        "Qt63D*",
        "Qt6Quick*",
        "Qt6Qml*",
        "Qt6Multimedia*",
        "Qt6Charts*",
        "Qt6Graphs*",
        "Qt6DataVisualization*",
        "Qt6Designer*",
        "Qt6VirtualKeyboard*",
        "Qt6ShaderTools*",
        "avcodec*",
        "avformat*",
        "avutil*",
        "opengl32sw.dll"
    )
    $paths = foreach ($name in $drop) {
        Get-ChildItem -Path $pyside -Filter $name -Recurse -Force -ErrorAction SilentlyContinue
    }
    $paths | Sort-Object { $_.FullName.Length } -Descending | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
}

$zip = Join-Path $root "dist\LiskTranslate-windows.zip"
# Write a file: Windows PowerShell 5.1 strips quotes from arguments to python -c.
$zipScript = Join-Path $root "build\zip_dist.py"
@'
import sys
import zipfile
from pathlib import Path

root = Path(sys.argv[1])
dest = Path(sys.argv[2])
if dest.exists():
    dest.unlink()
with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
    for path in root.rglob("*"):
        if path.is_file():
            archive.write(path, Path("LiskTranslate") / path.relative_to(root))
print(dest)
'@ | Set-Content -Path $zipScript -Encoding ascii
& $python $zipScript (Join-Path $root "dist\LiskTranslate") $zip
if ($LASTEXITCODE -ne 0) { throw "Could not zip the build." }
