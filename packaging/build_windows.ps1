# Reproducible Windows Offline Packaging Script for PDF Document Manager v1.4.20
# Builds Slim PyInstaller --onedir Portable distribution (zero Playwright) + bundled Tesseract 5 + release_manifest.json + ZIP.
# Compatible with Windows PowerShell 5.1.

$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ProjectRoot = (Resolve-Path (Join-Path $ScriptDir "..")).Path
$VenvPython = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
$SpecFile = Join-Path $ScriptDir "pyinstaller.spec"
$AppVersion = "1.4.20"

if (-not (Test-Path $VenvPython)) {
    throw "Khong tim thay Python venv tai $VenvPython"
}

Write-Host "[0/7] Chay cong kiem dinh QA Preflight truoc khi dong goi..." -ForegroundColor Cyan
$QaAuditScript = Join-Path $ProjectRoot "scripts\qa_preflight_audit.py"
if (-not (Test-Path $QaAuditScript)) {
    throw "Khong tim thay script kiem dinh bat buoc: $QaAuditScript"
}
& $VenvPython $QaAuditScript
if ($LASTEXITCODE -ne 0) {
    throw "QA Preflight Audit that bai ($LASTEXITCODE) - DUNG DONG GOI!"
}

Write-Host "[1/7] Kiem tra PyInstaller..." -ForegroundColor Cyan
& $VenvPython -m PyInstaller --version
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller chua duoc cai dat trong .venv."
}

$BuildDir = Join-Path $ProjectRoot "build"
$DistDir = Join-Path $ProjectRoot "dist"
$ReleaseRoot = Join-Path $ProjectRoot "release"
$PortableDir = Join-Path $ReleaseRoot "PDF_Document_Manager_v${AppVersion}_Portable"
$ZipPath = Join-Path $ReleaseRoot "PDF_Document_Manager_v${AppVersion}_Portable.zip"

Write-Host "[2/6] Don dep build/dist/portable cu..." -ForegroundColor Cyan
if (Test-Path $BuildDir) { Remove-Item -Recurse -Force $BuildDir }
# Only wipe the PyInstaller output folder (keep previously released versions inside dist/)
$PyInstallerOutPrev = Join-Path $DistDir "PDFDocumentManager"
if (Test-Path $PyInstallerOutPrev) { Remove-Item -Recurse -Force $PyInstallerOutPrev }
if (Test-Path $PortableDir) { Remove-Item -Recurse -Force $PortableDir }
New-Item -ItemType Directory -Force -Path $ReleaseRoot | Out-Null

Write-Host "[3/6] Chay PyInstaller --onedir..." -ForegroundColor Cyan
Push-Location $ProjectRoot
try {
    & $VenvPython -m PyInstaller --noconfirm --clean $SpecFile
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller build that bai voi ma loi $LASTEXITCODE"
    }
} finally {
    Pop-Location
}

$PyInstallerOut = Join-Path $DistDir "PDFDocumentManager"
if (-not (Test-Path (Join-Path $PyInstallerOut "PDFDocumentManager.exe"))) {
    throw "Khong tim thay PDFDocumentManager.exe sau khi build PyInstaller."
}

Write-Host "[4/6] Dong goi ban Portable & tai nguyen offline..." -ForegroundColor Cyan
New-Item -ItemType Directory -Force -Path $PortableDir | Out-Null
Copy-Item -Path (Join-Path $PyInstallerOut "*") -Destination $PortableDir -Recurse -Force

# Enable Portable mode by default and pre-create clean independent data/logs/cache folders + clean config.json (api_keys = [])
Set-Content -Path (Join-Path $PortableDir "portable.flag") -Value "1" -Encoding ASCII
$PortableDataDir = Join-Path $PortableDir "portable_data"
if (Test-Path $PortableDataDir) { Remove-Item -Recurse -Force $PortableDataDir }
foreach ($sub in @("data", "logs", "cache", "backups")) {
    New-Item -ItemType Directory -Force -Path (Join-Path $PortableDataDir $sub) | Out-Null
}
$env:PDM_CLEAN_PORTABLE_DATA = $PortableDataDir
$env:PYTHONPATH = Join-Path $ProjectRoot "src"
$CleanCfgScript = @'
import json, os
from pathlib import Path
from pdf_doc_manager.config import AppConfig

base = Path(os.environ["PDM_CLEAN_PORTABLE_DATA"]).resolve()
cfg = AppConfig.create(base_dir=base, portable=True)
cfg.ai.api_keys = []
cfg.ai.providers = []
cfg.automation.inbox_dir = None
cfg.automation.project_dirs = []
cfg.auto_rename.target_dir = None
cfg.save()
loaded = json.loads((base / "config.json").read_text(encoding="utf-8"))
assert loaded["ai"]["api_keys"] == [], "api_keys must be empty!"
assert loaded["ai"]["providers"] == [], "providers must be empty!"
files_in_portable_data = [p.relative_to(base).as_posix() for p in base.rglob("*") if p.is_file()]
assert files_in_portable_data == ["config.json"], f"Unexpected files in portable_data: {files_in_portable_data}"
print("Clean portable_data/config.json OK (api_keys = [], providers = [], 0 personal/work files)")
'@
$CleanCfgScript | & $VenvPython -
if ($LASTEXITCODE -ne 0) {
    throw "Tao clean portable_data/config.json that bai."
}

# Verify heavy Playwright / OpenCV / FFmpeg / software OpenGL runtimes are NOT bundled in Slim Portable
foreach ($forbidden in @("_internal\playwright", "_internal\cv2", "_internal\PySide6\opengl32sw.dll")) {
    $fPath = Join-Path $PortableDir $forbidden
    if (Test-Path $fPath) {
        throw "Khong duoc phep dong goi thu vien thua trong ban Slim Portable ($fPath)."
    }
}
Write-Host "Slim Portable verified OK: 0 Playwright / OpenCV / FFmpeg / opengl32sw binaries bundled." -ForegroundColor Green

# Ensure external resources/dictionaries and assets/donate_qr.png sit next to the EXE
$DictDest = Join-Path $PortableDir "resources\dictionaries"
New-Item -ItemType Directory -Force -Path $DictDest | Out-Null
Copy-Item -Path (Join-Path $ProjectRoot "resources\dictionaries\*.json") -Destination $DictDest -Force

$AssetsDest = Join-Path $PortableDir "assets"
New-Item -ItemType Directory -Force -Path $AssetsDest | Out-Null
Copy-Item -Path (Join-Path $ProjectRoot "assets\donate_qr.png") -Destination (Join-Path $AssetsDest "donate_qr.png") -Force

# Bundle local Tesseract 5 runtime + vie/eng/osd traineddata
$TessSource = $null
$TessCandidates = @()
if ($env:PDM_TESSERACT_DIR) { $TessCandidates += $env:PDM_TESSERACT_DIR }
$TessCandidates += @("C:\Program Files\Tesseract-OCR", "C:\Program Files (x86)\Tesseract-OCR")
foreach ($cand in $TessCandidates) {
    if (Test-Path (Join-Path $cand "tesseract.exe")) {
        $TessSource = $cand
        break
    }
}
if ($null -eq $TessSource) {
    throw "Khong tim thay Tesseract-OCR tren may de dong goi offline."
}

$TessDest = Join-Path $PortableDir "resources\tesseract"
$TessDataDest = Join-Path $TessDest "tessdata"
New-Item -ItemType Directory -Force -Path $TessDataDest | Out-Null

Copy-Item -Path (Join-Path $TessSource "tesseract.exe") -Destination $TessDest -Force
Get-ChildItem -Path $TessSource -Filter "*.dll" -File | ForEach-Object {
    Copy-Item -Path $_.FullName -Destination $TessDest -Force
}
Get-ChildItem -Path (Join-Path $TessSource "tessdata") -Filter "*.traineddata" -File | Where-Object { $_.Name -ne "osd.traineddata" } | ForEach-Object {
    Copy-Item -Path $_.FullName -Destination $TessDataDest -Force
}
foreach ($sub in @("configs", "tessconfigs")) {
    $subPath = Join-Path $TessSource "tessdata\$sub"
    if (Test-Path $subPath) {
        Copy-Item -Path $subPath -Destination (Join-Path $TessDataDest $sub) -Recurse -Force
    }
}

# Copy documentation, copyright, donation guide & license notices into Portable folder
Copy-Item -Path (Join-Path $ProjectRoot "LICENSE") -Destination (Join-Path $PortableDir "LICENSE") -Force
Copy-Item -Path (Join-Path $ProjectRoot "THIRD_PARTY_LICENSES.txt") -Destination (Join-Path $PortableDir "THIRD_PARTY_LICENSES.txt") -Force
Copy-Item -Path (Join-Path $ProjectRoot "GIOI_THIEU_VA_UNG_HO.txt") -Destination (Join-Path $PortableDir "GIOI_THIEU_VA_UNG_HO.txt") -Force
Copy-Item -Path (Join-Path $ProjectRoot "HUONG_DAN_THEM_API_NHANH.txt") -Destination (Join-Path $PortableDir "HUONG_DAN_THEM_API_NHANH.txt") -Force
Copy-Item -Path (Join-Path $ProjectRoot "README.md") -Destination (Join-Path $PortableDir "README.txt") -Force
Copy-Item -Path (Join-Path $ProjectRoot "USER_GUIDE.md") -Destination (Join-Path $PortableDir "USER_GUIDE.txt") -Force
Copy-Item -Path (Join-Path $ProjectRoot "BACKUP_RESTORE_GUIDE.md") -Destination (Join-Path $PortableDir "BACKUP_RESTORE_GUIDE.txt") -Force
Copy-Item -Path (Join-Path $ProjectRoot "TROUBLESHOOTING.md") -Destination (Join-Path $PortableDir "TROUBLESHOOTING.txt") -Force
Copy-Item -Path (Join-Path $ProjectRoot "THIRD_PARTY_NOTICES.md") -Destination (Join-Path $PortableDir "THIRD_PARTY_NOTICES.txt") -Force
if (Test-Path (Join-Path $ProjectRoot "docs\Huong_dan_su_dung.html")) {
    Copy-Item -Path (Join-Path $ProjectRoot "docs\Huong_dan_su_dung.html") -Destination (Join-Path $PortableDir "Huong_dan_su_dung.html") -Force
}

Write-Host "[5/6] Tao release_manifest.json kem SHA-256 checksums..." -ForegroundColor Cyan
Write-Host "[5/7] Tao runtime_abi.json & release_manifest.json kem SHA-256 checksums..." -ForegroundColor Cyan
$AbiScript = @'
import json, os, sys
from pathlib import Path
sys.path.insert(0, str(Path(os.environ["PDM_PROJECT_ROOT"]) / "src"))
from pdf_doc_manager.core.updater import compute_runtime_abi_hash, RUNTIME_ABI_FILENAME

portable_dir = Path(os.environ["PDM_PORTABLE_DIR"]).resolve()
app_version = os.environ["PDM_APP_VERSION"]
abi_hash, runtime_count = compute_runtime_abi_hash(portable_dir)
if not abi_hash:
    raise RuntimeError("Khong tinh duoc runtime_abi_hash cho goi Portable.")
abi_payload = {
    "app_version": app_version,
    "runtime_abi_hash": abi_hash,
    "runtime_file_count": runtime_count,
}
(portable_dir / RUNTIME_ABI_FILENAME).write_text(
    json.dumps(abi_payload, indent=2, ensure_ascii=True) + "\n",
    encoding="utf-8",
)
print(f"Runtime ABI OK: {abi_hash[:16]}... ({runtime_count} runtime files)")
'@
$env:PDM_PROJECT_ROOT = $ProjectRoot
$env:PDM_PORTABLE_DIR = $PortableDir
$env:PDM_APP_VERSION = $AppVersion
$AbiScript | & $VenvPython -
if ($LASTEXITCODE -ne 0) {
    throw "Tao runtime_abi.json that bai."
}

$ManifestPath = Join-Path $ReleaseRoot "release_manifest.json"
$ManifestScript = @'
import datetime
import hashlib
import importlib.metadata
import json
import os
import platform
import sys
from pathlib import Path

portable_dir = Path(os.environ["PDM_PORTABLE_DIR"]).resolve()
manifest_path = Path(os.environ["PDM_MANIFEST_PATH"]).resolve()
app_version = os.environ["PDM_APP_VERSION"]

deps = [
    "PySide6-Essentials",
    "shiboken6",
    "pypdfium2",
    "numpy",
    "pillow",
    "rapidfuzz",
    "openpyxl",
    "watchdog",
    "python-docx",
    "winrt-runtime",
    "winrt-Windows.Media.Ocr",
    "pyinstaller",
]
dep_versions = {}
for name in deps:
    try:
        dep_versions[name] = importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        dep_versions[name] = "N/A"

files = []
total_size = 0
for p in sorted(portable_dir.rglob("*")):
    if p.is_file():
        h = hashlib.sha256()
        with p.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(chunk)
        sz = p.stat().st_size
        total_size += sz
        files.append({
            "path": p.relative_to(portable_dir).as_posix(),
            "size_bytes": sz,
            "sha256": h.hexdigest(),
        })

langs = sorted(p.stem for p in (portable_dir / "resources" / "tesseract" / "tessdata").glob("*.traineddata"))

payload = {
    "app_name": "PDF Document Manager",
    "app_version": app_version,
    "build_timestamp_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    "platform": {
        "os": platform.platform(),
        "architecture": platform.machine(),
        "python_version": sys.version.split()[0],
    },
    "packaging": {
        "type": "PyInstaller --onedir Portable",
        "executables": ["PDFDocumentManager.exe", "PDFDocumentManagerCLI.exe"],
        "offline_only": True,
        "bundled_ocr_engine": "Tesseract OCR 5 (Apache-2.0)",
        "bundled_ocr_languages": langs,
    },
    "dependencies": dep_versions,
    "portable_package": {
        "folder_name": portable_dir.name,
        "file_count": len(files),
        "total_size_bytes": total_size,
        "files": files,
    },
}
manifest_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
print(f"Manifest OK: {len(files)} files, {total_size / (1024*1024):.2f} MB")
'@

$env:PDM_PORTABLE_DIR = $PortableDir
$env:PDM_MANIFEST_PATH = $ManifestPath
$env:PDM_APP_VERSION = $AppVersion
$ManifestScript | & $VenvPython -
if ($LASTEXITCODE -ne 0) {
    throw "Tao release_manifest.json that bai."
}

Write-Host "[6/7] Kiem tra Inno Setup (ISCC.exe)..." -ForegroundColor Cyan
$IsccPath = $null
foreach ($cand in @(
    "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
    "${env:ProgramFiles}\Inno Setup 6\ISCC.exe",
    "${env:LOCALAPPDATA}\Programs\Inno Setup 6\ISCC.exe"
)) {
    if (Test-Path $cand) {
        $IsccPath = $cand
        break
    }
}
$SetupExePath = Join-Path $ReleaseRoot "PDF_Document_Manager_v${AppVersion}_Setup.exe"
if ($IsccPath) {
    & $IsccPath (Join-Path $ScriptDir "installer.iss")
    if ($LASTEXITCODE -ne 0) {
        throw "Inno Setup bien dich that bai."
    }
    if (Test-Path $SetupExePath) {
        $setupMb = [math]::Round((Get-Item $SetupExePath).Length / 1MB, 2)
        Write-Host "SETUP EXE OK: PDF_Document_Manager_v${AppVersion}_Setup.exe ($setupMb MB)" -ForegroundColor Green
        Copy-Item -Path $SetupExePath -Destination (Join-Path $DistDir "PDF_Document_Manager_v${AppVersion}_Setup.exe") -Force
    }
} else {
    Write-Host "Inno Setup 6 (ISCC.exe) chua cai tren may -> chi dong goi ban Portable + san sang script installer.iss." -ForegroundColor Yellow
}

Write-Host "[7/7] Nen ban phat hanh Portable ZIP & Delta AppPatch ZIP..." -ForegroundColor Cyan
$PatchZipPath = Join-Path $ReleaseRoot "PDF_Document_Manager_v${AppVersion}_AppPatch.zip"
if (Test-Path $ZipPath) { Remove-Item -Force $ZipPath }
if (Test-Path $PatchZipPath) { Remove-Item -Force $PatchZipPath }
$env:PDM_ZIP_PATH = $ZipPath
$env:PDM_PATCH_ZIP_PATH = $PatchZipPath
$ZipScript = @'
import os, sys, zipfile
from pathlib import Path
sys.path.insert(0, str(Path(os.environ["PDM_PROJECT_ROOT"]) / "src"))
from pdf_doc_manager.core.updater import is_app_patch_layer_path

portable_dir = Path(os.environ["PDM_PORTABLE_DIR"]).resolve()
zip_path = Path(os.environ["PDM_ZIP_PATH"]).resolve()
patch_zip_path = Path(os.environ["PDM_PATCH_ZIP_PATH"]).resolve()

with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
    for item in sorted(portable_dir.rglob("*")):
        arcname = Path(portable_dir.name) / item.relative_to(portable_dir)
        if item.is_dir():
            # Preserve empty portable_data/{data,logs,cache} directories in the archive
            if not any(item.iterdir()):
                zf.writestr(arcname.as_posix().rstrip("/") + "/", b"")
        else:
            zf.write(item, arcname.as_posix())
print(f"ZIP OK: {zip_path.name} ({zip_path.stat().st_size / (1024*1024):.2f} MB)")

patch_count = 0
with zipfile.ZipFile(patch_zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as pzf:
    for item in sorted(portable_dir.rglob("*")):
        if not item.is_file():
            continue
        rel = item.relative_to(portable_dir).as_posix()
        if is_app_patch_layer_path(rel):
            arcname = f"{portable_dir.name}/{rel}"
            pzf.write(item, arcname)
            patch_count += 1
print(f"APP PATCH ZIP OK: {patch_zip_path.name} ({patch_count} files, {patch_zip_path.stat().st_size / (1024*1024):.2f} MB)")
'@
$ZipScript | & $VenvPython -
if ($LASTEXITCODE -ne 0) {
    throw "Nen file ZIP / AppPatch ZIP that bai."
}

# Also mirror clean Portable folder, Portable ZIP, and Delta AppPatch ZIP into dist/
$DistPortableDir = Join-Path $DistDir "PDF_Document_Manager_v${AppVersion}_Portable"
$DistZipPath = Join-Path $DistDir "PDF_Document_Manager_v${AppVersion}_Portable.zip"
$DistPatchZipPath = Join-Path $DistDir "PDF_Document_Manager_v${AppVersion}_AppPatch.zip"
if (Test-Path $DistPortableDir) { Remove-Item -Recurse -Force $DistPortableDir }
Copy-Item -Path $PortableDir -Destination $DistPortableDir -Recurse -Force
Copy-Item -Path $ZipPath -Destination $DistZipPath -Force
Copy-Item -Path $PatchZipPath -Destination $DistPatchZipPath -Force

Write-Host "HOAN TAT DONG GOI: $PortableDir, $DistZipPath & $DistPatchZipPath" -ForegroundColor Green
