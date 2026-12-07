"""v1.4.7: Renaming inside very deep folders must not fail with `[WinError 3]` (MAX_PATH 260)."""

from __future__ import annotations

from pathlib import Path

from pdf_doc_manager.application.file_renamer import (
    MAX_SAFE_FULL_PATH,
    FileOperationPlanItem,
    execute_file_operation,
    fit_filename_to_path_limit,
)
from pdf_doc_manager.constants import SAVE_MODE_IN_PLACE


def _deep_dir(base: Path, target_len: int = 200) -> Path:
    d = base
    i = 0
    while len(str(d)) < target_len - 25:
        d = d / f"Ho so de xuat Phan {i:02d}"
        i += 1
    d.mkdir(parents=True, exist_ok=True)
    return d


def test_fit_filename_keeps_extension_and_limit(tmp_path: Path) -> None:
    deep = _deep_dir(tmp_path)
    long_name = "241121_HD_305-HDNT-2024_" + "Goi-thau-XL-CL-Thi-cong-xay-dung-tuyen-" * 4 + ".pdf"
    fitted = fit_filename_to_path_limit(deep, long_name)
    assert fitted.endswith(".pdf")
    assert len(str(deep / fitted)) + 4 <= MAX_SAFE_FULL_PATH
    assert fitted.startswith("241121_HD_305-HDNT-2024_")
    # Short names in shallow folders are untouched
    assert fit_filename_to_path_limit(tmp_path, "a.pdf") == "a.pdf"


def test_in_place_rename_in_deep_folder_succeeds(tmp_path: Path) -> None:
    deep = _deep_dir(tmp_path)
    src = deep / "305 HĐNT Bảo hiểm MIC.pdf"
    src.write_bytes(b"%PDF-1.4 test")
    target = "241121_HD_305-HDNT-2024_" + "Goi-thau-XL-CL-Thi-cong-xay-dung-tuyen-cong-trinh-" * 3 + ".pdf"
    out = execute_file_operation(
        FileOperationPlanItem(doc_id=1, source_path=src, target_filename=target),
        save_mode=SAVE_MODE_IN_PLACE,
    )
    assert out.action == "RENAMED", out.message
    assert out.dest_path is not None and out.dest_path.is_file()
    assert len(str(out.dest_path)) <= MAX_SAFE_FULL_PATH
    assert not src.exists()
