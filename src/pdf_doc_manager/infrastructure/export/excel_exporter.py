"""OpenPyXL implementation of IExcelExporter for Vietnamese administrative document catalogs."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Callable

from pdf_doc_manager.application.file_renamer import is_standardized_filename
from pdf_doc_manager.application.summary_service import format_list_for_display
from pdf_doc_manager.domain.enums import PdfType, ReviewStatus
from pdf_doc_manager.domain.models import DocumentRecord, ExportOptions
from pdf_doc_manager.infrastructure.export.cell_sanitizer import (
    save_workbook_atomic,
    write_safe_excel_text_cell,
)
from pdf_doc_manager.infrastructure.export.hyperlink_builder import (
    MAX_EXCEL_HYPERLINK_LENGTH,
    apply_excel_link,
    build_pdf_excel_link,
)

REVIEW_STATUS_EXPORT_VI: dict[str, str] = {
    ReviewStatus.AUTO_VERIFIED.value: "Tự động đạt",
    ReviewStatus.NEEDS_REVIEW.value: "Cần rà soát",
    ReviewStatus.REVIEW_REQUIRED.value: "Bắt buộc kiểm tra",
    ReviewStatus.HUMAN_VERIFIED.value: "Đã duyệt tay",
    ReviewStatus.IGNORED.value: "Bỏ qua",
    ReviewStatus.ERROR.value: "Lỗi xử lý",
}


class ExcelExportError(RuntimeError):
    """User-facing Vietnamese error raised during Excel export."""


@dataclass(frozen=True, slots=True)
class ExcelColumnSpec:
    """Column metadata for configurable Excel catalog export."""

    key: str
    header: str
    width: int
    wrap_text: bool = False
    align: str = "left"


DEFAULT_EXPORT_COLUMNS: list[ExcelColumnSpec] = [
    ExcelColumnSpec("stt", "STT", 7, False, "center"),
    ExcelColumnSpec("doc_number", "Số văn bản", 18, False, "left"),
    ExcelColumnSpec("issue_date", "Ngày văn bản", 14, False, "center"),
    ExcelColumnSpec("doc_type", "Loại văn bản", 16, False, "left"),
    ExcelColumnSpec("issuer_name", "Cơ quan ban hành", 28, True, "left"),
    ExcelColumnSpec("signer_name", "Người ký", 22, False, "left"),
    ExcelColumnSpec("summary", "Trích yếu nội dung", 45, True, "left"),
    ExcelColumnSpec("recipients_to", "Kính gửi", 36, True, "left"),
    ExcelColumnSpec("project_name", "Dự án", 26, True, "left"),
    ExcelColumnSpec("document_group", "Nhóm hồ sơ", 20, False, "left"),
    ExcelColumnSpec("direction", "Chiều văn bản", 15, False, "center"),
    ExcelColumnSpec("urgency_level", "Độ khẩn", 14, False, "center"),
    ExcelColumnSpec("reply_status", "Trạng thái phản hồi", 18, False, "center"),
    ExcelColumnSpec("executive_summary", "Tổng hợp ý chính (AI)", 46, True, "left"),
    ExcelColumnSpec("key_requests_or_decisions", "Yêu cầu / Quyết định chính", 40, True, "left"),
    ExcelColumnSpec("deadlines_or_assignees", "Thời hạn / Đơn vị thực hiện", 34, True, "left"),
    ExcelColumnSpec("file_name", "Tên file", 28, True, "left"),
    ExcelColumnSpec("folder_path", "Thư mục", 34, True, "left"),
    ExcelColumnSpec("page_count", "Số trang", 10, False, "center"),
    ExcelColumnSpec("review_status", "Trạng thái rà soát", 19, False, "center"),
    ExcelColumnSpec("ocr_status", "Trạng thái OCR", 18, False, "center"),
    ExcelColumnSpec("overall_confidence", "Độ tin cậy", 12, False, "center"),
    ExcelColumnSpec("notes", "Ghi chú", 28, True, "left"),
    ExcelColumnSpec("pdf_link", "Link PDF", 22, False, "center"),
]

COLUMN_SPEC_BY_KEY: dict[str, ExcelColumnSpec] = {
    col.key: col for col in DEFAULT_EXPORT_COLUMNS
}

AUDIT_EXPORT_COLUMN_KEYS: tuple[str, ...] = (
    "stt",
    "doc_number",
    "issue_date",
    "doc_type",
    "issuer_name",
    "summary",
    "document_group",
    "reply_status",
    "file_name",
    "folder_path",
    "review_status",
    "pdf_link",
)


def _parse_iso_date(value: str | None) -> date | str:
    if not value:
        return ""
    text = value.strip()
    if len(text) >= 10:
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            pass
    return text


def _format_ocr_status(doc: DocumentRecord) -> str:
    if doc.pdf_type in (PdfType.ENCRYPTED, PdfType.CORRUPTED):
        return f"Lỗi ({doc.pdf_type.value})"
    if doc.ocr_pages_count > 0:
        return f"Đã OCR ({doc.ocr_pages_count} trang)"
    if doc.needs_ocr:
        return "Cần OCR"
    if doc.pdf_type == PdfType.TEXT:
        return "PDF Text (Không cần OCR)"
    return "Chưa xử lý"


class OpenPyxlExcelExporter:
    """Writes styled, filterable XLSX document catalogs with safe PDF hyperlinks."""

    SHEET_NAME = "Danh mục tài liệu"

    def export(
        self,
        documents: list[DocumentRecord],
        output_path: Path,
        options: ExportOptions | None = None,
        *,
        selected_columns: list[str] | None = None,
        project_names: dict[int, str] | None = None,
        progress_callback: Callable[[int, int], None] | None = None,
        cancellation_token: Any = None,
    ) -> Path:
        opts = options or ExportOptions()
        extra = opts.extra_options or {}
        col_keys = selected_columns or extra.get("selected_columns")
        proj_map: dict[int, str] = project_names or extra.get("project_names") or {}

        if opts.only_verified:
            docs_to_write = [
                d
                for d in documents
                if d.review_status in (ReviewStatus.AUTO_VERIFIED, ReviewStatus.HUMAN_VERIFIED)
            ]
        else:
            docs_to_write = list(documents)

        if not docs_to_write:
            raise ExcelExportError("Không có dữ liệu phù hợp để xuất Excel.")

        if col_keys:
            specs = [COLUMN_SPEC_BY_KEY[k] for k in col_keys if k in COLUMN_SPEC_BY_KEY]
        else:
            specs = list(DEFAULT_EXPORT_COLUMNS)
        if not specs:
            raise ExcelExportError("Vui lòng chọn ít nhất một cột để xuất Excel.")

        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
        from openpyxl.utils import get_column_letter

        wb = Workbook()
        ws = wb.active
        assert ws is not None
        ws.title = self.SHEET_NAME

        header_font = Font(name="Segoe UI", size=10, bold=True, color="FFFFFF")
        header_fill = PatternFill(fill_type="solid", fgColor="1B3A5C")
        header_align = Alignment(horizontal="center", vertical="center", wrap_text=True)

        body_font = Font(name="Segoe UI", size=10, color="1E293B")
        zebra_fill = PatternFill(fill_type="solid", fgColor="F8FAFC")
        link_font = Font(name="Segoe UI", size=10, color="0563C1", underline="single")
        muted_font = Font(name="Segoe UI", size=10, italic=True, color="64748B")

        thin_side = Side(style="thin", color="CBD5E1")
        cell_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

        # Write header row
        ws.row_dimensions[1].height = 28
        for col_idx, spec in enumerate(specs, start=1):
            cell = ws.cell(row=1, column=col_idx, value=spec.header)
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = header_align
            cell.border = cell_border
            ws.column_dimensions[get_column_letter(col_idx)].width = spec.width

        total = len(docs_to_write)
        for row_num, doc in enumerate(docs_to_write, start=2):
            if cancellation_token is not None and cancellation_token.is_cancelled():
                raise ExcelExportError("Người dùng đã hủy quá trình xuất Excel.")

            stt = row_num - 1
            for col_idx, spec in enumerate(specs, start=1):
                key = spec.key
                cell = ws.cell(row=row_num, column=col_idx)
                cell.font = body_font
                cell.border = cell_border
                if row_num % 2 == 1:
                    cell.fill = zebra_fill

                if key == "stt":
                    cell.value = stt
                elif key == "doc_number":
                    write_safe_excel_text_cell(cell, doc.doc_number or "")
                elif key == "issue_date":
                    parsed = _parse_iso_date(doc.issue_date)
                    if isinstance(parsed, date):
                        cell.value = parsed
                        cell.number_format = "dd/mm/yyyy"
                    else:
                        write_safe_excel_text_cell(cell, parsed)
                elif key == "doc_type":
                    write_safe_excel_text_cell(cell, doc.doc_type or "")
                elif key == "issuer_name":
                    write_safe_excel_text_cell(cell, doc.issuer_name or "")
                elif key == "signer_name":
                    write_safe_excel_text_cell(cell, doc.signer_name or "")
                elif key == "summary":
                    write_safe_excel_text_cell(cell, doc.summary or "")
                elif key == "recipients_to":
                    write_safe_excel_text_cell(cell, doc.recipients_to or "")
                elif key == "project_name":
                    write_safe_excel_text_cell(
                        cell,
                        proj_map.get(doc.project_id, "")
                        if doc.project_id is not None
                        else "",
                    )
                elif key == "document_group":
                    write_safe_excel_text_cell(cell, doc.document_group or "")
                elif key == "direction":
                    write_safe_excel_text_cell(cell, doc.direction or "")
                elif key == "urgency_level":
                    write_safe_excel_text_cell(cell, doc.urgency_level or "")
                    if doc.urgency_level == "Hỏa tốc":
                        cell.fill = PatternFill(fill_type="solid", fgColor="FEE2E2")
                        cell.font = Font(name="Segoe UI", size=10, bold=True, color="991B1B")
                    elif doc.urgency_level in ("Thượng khẩn", "Khẩn"):
                        cell.fill = PatternFill(fill_type="solid", fgColor="FEF3C7")
                        cell.font = Font(name="Segoe UI", size=10, bold=True, color="92400E")
                elif key == "reply_status":
                    write_safe_excel_text_cell(cell, doc.reply_status or "")
                    if doc.reply_status == "Quá hạn":
                        cell.fill = PatternFill(fill_type="solid", fgColor="FEE2E2")
                        cell.font = Font(name="Segoe UI", size=10, bold=True, color="991B1B")
                    elif doc.reply_status == "Đã trả lời":
                        cell.fill = PatternFill(fill_type="solid", fgColor="DCFCE7")
                        cell.font = Font(name="Segoe UI", size=10, bold=True, color="166534")
                elif key == "executive_summary":
                    write_safe_excel_text_cell(cell, doc.executive_summary or "")
                elif key == "key_requests_or_decisions":
                    write_safe_excel_text_cell(
                        cell, format_list_for_display(doc.key_requests_or_decisions)
                    )
                elif key == "deadlines_or_assignees":
                    write_safe_excel_text_cell(
                        cell, format_list_for_display(doc.deadlines_or_assignees)
                    )
                elif key == "file_name":
                    write_safe_excel_text_cell(cell, doc.file_name or "")
                elif key == "folder_path":
                    write_safe_excel_text_cell(cell, doc.folder_path or "")
                elif key == "page_count":
                    cell.value = doc.page_count
                elif key == "review_status":
                    write_safe_excel_text_cell(
                        cell,
                        REVIEW_STATUS_EXPORT_VI.get(
                            doc.review_status.value, doc.review_status.value
                        ),
                    )
                elif key == "ocr_status":
                    write_safe_excel_text_cell(cell, _format_ocr_status(doc))
                elif key == "overall_confidence":
                    write_safe_excel_text_cell(
                        cell, f"{int(round(doc.overall_confidence * 100))}%"
                    )
                elif key == "notes":
                    write_safe_excel_text_cell(cell, doc.notes or "")
                elif key == "pdf_link":
                    link = build_pdf_excel_link(
                        doc,
                        output_path=output_path,
                        use_relative=opts.use_relative_links,
                        dos_device_query=extra.get("dos_device_query"),
                        short_path_getter=extra.get("short_path_getter"),
                    )
                    apply_excel_link(
                        cell,
                        link,
                        link_font=link_font,
                        muted_font=muted_font,
                    )

                cell.alignment = Alignment(
                    horizontal=spec.align,
                    vertical="top",
                    wrap_text=spec.wrap_text,
                )

            if progress_callback is not None and (stt % 25 == 0 or stt == total):
                progress_callback(stt, total)

        ws.freeze_panes = "A2"
        last_col_letter = get_column_letter(len(specs))
        ws.auto_filter.ref = f"A1:{last_col_letter}{total + 1}"

        # Optional Audit / Inspection inventory summary sheet (Thanh tra / Kiểm toán)
        if bool(extra.get("include_audit_summary_sheet")):
            self._write_audit_summary_sheet(
                wb,
                docs_to_write,
                header_font=header_font,
                header_fill=header_fill,
                header_align=header_align,
                body_font=body_font,
                cell_border=cell_border,
            )

        try:
            save_workbook_atomic(wb, output_path)
        except PermissionError as exc:
            raise ExcelExportError(
                f"Không thể ghi file Excel vì tệp đang được mở hoặc bị khóa: {output_path.name}"
            ) from exc
        except OSError as exc:
            raise ExcelExportError(
                f"Không thể lưu file Excel tại '{output_path}': {exc}"
            ) from exc
        finally:
            wb.close()

        return output_path

    @staticmethod
    def _write_audit_summary_sheet(
        wb: Any,
        docs: list[DocumentRecord],
        *,
        header_font: Any,
        header_fill: Any,
        header_align: Any,
        body_font: Any,
        cell_border: Any,
    ) -> None:
        """Append a styled 'Tổng hợp kiểm kê' sheet for audit/inspection reconciliation."""
        from collections import Counter
        from openpyxl.styles import Alignment, Font, PatternFill

        ws_sum = wb.create_sheet(title="Tổng hợp kiểm kê", index=0)
        ws_sum.column_dimensions["A"].width = 44
        ws_sum.column_dimensions["B"].width = 16
        ws_sum.column_dimensions["C"].width = 16

        title_font = Font(name="Segoe UI", size=13, bold=True, color="1B3A5C")
        sec_fill = PatternFill(fill_type="solid", fgColor="E2E8F0")
        sec_font = Font(name="Segoe UI", size=10, bold=True, color="1B3A5C")

        ws_sum.cell(row=1, column=1, value="BẢNG TỔNG HỢP KIỂM KÊ HỒ SƠ (THANH TRA / KIỂM TOÁN)").font = title_font
        ws_sum.cell(
            row=2,
            column=1,
            value=f"Tổng số tệp trong bảng kê: {len(docs)}",
        ).font = sec_font

        std_cnt = sum(1 for d in docs if is_standardized_filename(d.file_name))
        verified_cnt = sum(
            1
            for d in docs
            if d.review_status in (ReviewStatus.AUTO_VERIFIED, ReviewStatus.HUMAN_VERIFIED)
        )
        missing_num_cnt = sum(1 for d in docs if not (d.doc_number or "").strip())

        row = 4

        def _write_section(title: str, pairs: list[tuple[str, int]]) -> None:
            nonlocal row
            ws_sum.cell(row=row, column=1, value=title).font = header_font
            ws_sum.cell(row=row, column=1).fill = header_fill
            ws_sum.cell(row=row, column=1).alignment = header_align
            ws_sum.cell(row=row, column=1).border = cell_border
            ws_sum.cell(row=row, column=2, value="Số lượng").font = header_font
            ws_sum.cell(row=row, column=2).fill = header_fill
            ws_sum.cell(row=row, column=2).alignment = header_align
            ws_sum.cell(row=row, column=2).border = cell_border
            ws_sum.cell(row=row, column=3, value="Tỷ lệ (%)").font = header_font
            ws_sum.cell(row=row, column=3).fill = header_fill
            ws_sum.cell(row=row, column=3).alignment = header_align
            ws_sum.cell(row=row, column=3).border = cell_border
            row += 1
            total_n = max(1, len(docs))
            for lbl, cnt in pairs:
                c1 = ws_sum.cell(row=row, column=1)
                write_safe_excel_text_cell(c1, lbl)
                c1.font = body_font
                c1.border = cell_border
                c2 = ws_sum.cell(row=row, column=2, value=int(cnt))
                c2.font = body_font
                c2.alignment = Alignment(horizontal="center")
                c2.border = cell_border
                c3 = ws_sum.cell(row=row, column=3, value=round((cnt / total_n) * 100.0, 1))
                c3.font = body_font
                c3.alignment = Alignment(horizontal="center")
                c3.border = cell_border
                row += 1
            row += 1

        _write_section(
            "1. TÌNH TRẠNG CHUẨN HÓA & RÀ SOÁT",
            [
                ("Đã đặt tên chuẩn hóa", std_cnt),
                ("Chưa đổi tên chuẩn", len(docs) - std_cnt),
                ("Đã duyệt / Tự động đạt", verified_cnt),
                ("Cần rà soát / Kiểm tra thêm", len(docs) - verified_cnt),
                ("Hồ sơ không có số hiệu (kỹ thuật / tiêu chuẩn / thiếu số)", missing_num_cnt),
            ],
        )

        by_group = Counter((d.document_group or "Chưa phân nhóm") for d in docs).most_common()
        _write_section("2. PHÂN BỔ THEO NHÓM HỒ SƠ", by_group)

        by_type = Counter((d.doc_type or "Chưa phân loại") for d in docs).most_common()
        _write_section("3. PHÂN BỔ THEO LOẠI VĂN BẢN", by_type)

        by_folder = Counter((Path(d.folder_path).name or d.folder_path or "Khác") for d in docs).most_common(30)
        _write_section("4. PHÂN BỔ THEO THƯ MỤC LƯU TRỮ (TOP 30)", by_folder)

        by_year = sorted(
            Counter(((d.issue_date or "")[:4] or "Không rõ năm") for d in docs).items(),
            key=lambda kv: kv[0],
            reverse=True,
        )
        _write_section("5. PHÂN BỔ THEO NĂM BAN HÀNH", by_year)
        ws_sum.cell(row=row, column=1, value="Ghi chú: Bấm sang sheet 'Danh mục tài liệu' để xem bảng kê chi tiết & mở link PDF.").font = sec_font
        ws_sum.cell(row=row, column=1).fill = sec_fill
