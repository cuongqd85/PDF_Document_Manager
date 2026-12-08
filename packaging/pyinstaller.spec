# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller --onedir spec producing PDFDocumentManager.exe (GUI) and PDFDocumentManagerCLI.exe (CLI)."""

from __future__ import annotations

from pathlib import Path
from PyInstaller.utils.hooks import collect_all

SPEC_DIR = Path(SPECPATH).resolve()
PROJECT_ROOT = SPEC_DIR.parent
SRC_DIR = PROJECT_ROOT / "src"
LAUNCHER = SPEC_DIR / "launcher.py"

datas = [
    (
        str(SRC_DIR / "pdf_doc_manager" / "infrastructure" / "db" / "migrations" / "*.sql"),
        "pdf_doc_manager/infrastructure/db/migrations",
    ),
    (
        str(PROJECT_ROOT / "resources" / "dictionaries" / "*.json"),
        "resources/dictionaries",
    ),
    (
        str(PROJECT_ROOT / "assets" / "donate_qr.png"),
        "assets",
    ),
]
binaries = []
hiddenimports = [
    "sqlite3",
    "pdf_doc_manager",
    "pdf_doc_manager.app",
    "pdf_doc_manager.core",
    "pdf_doc_manager.core.updater",
    "pdf_doc_manager.application.backup_service",
    "pdf_doc_manager.application.duplicate_service",
    "pdf_doc_manager.application.file_renamer",
    "pdf_doc_manager.application.folder_watcher_service",
    "pdf_doc_manager.application.network_watcher",
    "pdf_doc_manager.application.summary_service",
    "pdf_doc_manager.infrastructure.concurrency",
    "pdf_doc_manager.infrastructure.security",
    "pdf_doc_manager.infrastructure.security.crypto_store",
    "pdf_doc_manager.infrastructure.security.secret_scrubber",
    "pdf_doc_manager.infrastructure.pdf.pypdfium2_engine",
    "pdf_doc_manager.infrastructure.ocr.pil_image_ops",
    "pdf_doc_manager.infrastructure.ocr.tesseract_engine",
    "pdf_doc_manager.infrastructure.ocr.winrt_engine",
    "pdf_doc_manager.infrastructure.ocr.signer_red_stamp_recovery",
    "pdf_doc_manager.infrastructure.ai.gemini_vision_client",
    "pdf_doc_manager.infrastructure.ai.model_router",
    "pdf_doc_manager.infrastructure.ai.multi_provider_client",
    "pdf_doc_manager.infrastructure.ai.ollama_discovery",
    "pdf_doc_manager.infrastructure.ai.proxy_vision_client",
    "pdf_doc_manager.infrastructure.ai.quota_tracker",
    "pdf_doc_manager.infrastructure.ai.scan_image_optimizer",
    "pdf_doc_manager.infrastructure.ai.weighted_scheduler",
    "pdf_doc_manager.infrastructure.extraction.document_classifier",
    "pdf_doc_manager.infrastructure.extraction.header_field_gate",
    "pdf_doc_manager.infrastructure.extraction.non_admin_filter",
    "pdf_doc_manager.infrastructure.extraction.filename_cross_checker",
    "pdf_doc_manager.infrastructure.extraction.reference_linker",
    "pdf_doc_manager.ui.views.rename_view",
    "pdf_doc_manager.ui.widgets.collapsible_box",
    "pdf_doc_manager.ui.widgets.duplicate_manager_dialog",
    "pdf_doc_manager.ui.widgets.flow_layout",
    "pdf_doc_manager.ui.widgets.notification_drawer",
    "pdf_doc_manager.ui.widgets.wheel_guard",
    "pdf_doc_manager.ui.workers.api_key_check_worker",
    "pdf_doc_manager.ui.workers.async_runner",
    "shiboken6",
    "watchdog.observers.read_directory_changes",
    "watchdog.observers.winapi",
    "winrt.runtime",
    "winrt.system",
    "winrt.windows.foundation",
    "winrt.windows.foundation.collections",
    "winrt.windows.globalization",
    "winrt.windows.graphics.imaging",
    "winrt.windows.media.ocr",
    "winrt.windows.storage.streams",
]

for pkg in ("pypdfium2", "pypdfium2_raw", "openpyxl", "rapidfuzz", "PIL", "watchdog", "docx"):
    pkg_datas, pkg_bins, pkg_hidden = collect_all(pkg)
    datas.extend(pkg_datas)
    binaries.extend(pkg_bins)
    hiddenimports.extend(pkg_hidden)
try:
    w_datas, w_bins, w_hidden = collect_all("winrt")
    datas.extend(w_datas)
    binaries.extend(w_bins)
    hiddenimports.extend(w_hidden)
except Exception:
    pass

excludes = [
    "cv2",
    "playwright",
    "greenlet",
    "pyee",
    "tkinter",
    "unittest",
    "matplotlib",
    "scipy",
    "pandas",
    "pytest",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DRender",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtQml",
    "PySide6.QtQuick",
    "PySide6.QtQuickWidgets",
]

a = Analysis(
    [str(LAUNCHER)],
    pathex=[str(SRC_DIR)],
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

# Strip unused heavy native binaries (~29 MB) while keeping 100% of QtWidgets / Pillow / PDF / OCR features intact
_DROP_BINARY_FRAGMENTS = (
    "opengl32sw.dll",
    "opencv_videoio_ffmpeg",
    "_avif",
    "qdirect2d.dll",
    "qtiff.dll",
)
a.binaries = [
    entry
    for entry in a.binaries
    if not any(frag in str(entry[0]).lower() for frag in _DROP_BINARY_FRAGMENTS)
]

pyz = PYZ(a.pure)

exe_gui = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="PDFDocumentManager",
    version=str(SPEC_DIR / "version_info.py"),
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
)

exe_cli = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="PDFDocumentManagerCLI",
    version=str(SPEC_DIR / "version_info.py"),
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
)

coll = COLLECT(
    exe_gui,
    exe_cli,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="PDFDocumentManager",
)
