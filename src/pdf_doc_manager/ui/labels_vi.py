"""Vietnamese UI labels, status colors, and enum translation helpers."""

from __future__ import annotations

REVIEW_STATUS_LABELS: dict[str, str] = {
    "AUTO_VERIFIED": "Tự động đạt",
    "NEEDS_REVIEW": "Cần rà soát",
    "REVIEW_REQUIRED": "Bắt buộc kiểm tra",
    "HUMAN_VERIFIED": "Đã duyệt tay",
    "IGNORED": "Bỏ qua",
    "SKIPPED_NON_TEXT": "Phi văn bản",
    "ERROR": "Lỗi xử lý",
}

REVIEW_STATUS_COLORS: dict[str, tuple[str, str]] = {
    # (background_hex, foreground_hex)
    "AUTO_VERIFIED": ("#E6F4EA", "#137333"),
    "HUMAN_VERIFIED": ("#D2E3FC", "#174EA6"),
    "NEEDS_REVIEW": ("#FEF7E0", "#B06000"),
    "REVIEW_REQUIRED": ("#FCE8E6", "#C5221F"),
    "IGNORED": ("#F1F3F4", "#5F6368"),
    "SKIPPED_NON_TEXT": ("#ECEFF1", "#546E7A"),
    "ERROR": ("#FAD2CF", "#A50E0E"),
}

SYNC_STATE_LABELS: dict[str, str] = {
    "READY": "Sẵn sàng (READY)",
    "SYNCING": "Đang đồng bộ (SYNCING)",
    "ONLINE_ONLY": "Chỉ trên Cloud (ONLINE_ONLY)",
    "LOCKED": "Đang bị khóa (LOCKED)",
    "ERROR": "Lỗi truy cập (ERROR)",
    "MISSING": "Không tìm thấy (MISSING)",
}

PDF_TYPE_LABELS: dict[str, str] = {
    "TEXT": "PDF Text",
    "SCANNED": "PDF Scan",
    "HYBRID": "PDF Hỗn hợp",
    "ENCRYPTED": "Có mật khẩu",
    "CORRUPTED": "PDF Lỗi",
    "UNKNOWN": "Chưa xác định",
}

TEXT_SOURCE_LABELS: dict[str, str] = {
    "PDF_TEXT": "Text PDF gốc",
    "OCR": "OCR (Tesseract)",
    "HYBRID": "Kết hợp PDF & OCR",
    "MANUAL": "Nhập tay",
    "AI_VISION": "Gemini Vision AI",
    "UNKNOWN": "Chưa rõ",
}

FIELD_LABELS_VI: dict[str, str] = {
    "doc_number": "Số văn bản",
    "issue_date": "Ngày ban hành",
    "doc_type": "Loại văn bản",
    "issuer_name": "Cơ quan ban hành",
    "signer_name": "Người ký",
    "signer_title": "Chức vụ người ký",
    "summary": "Trích yếu nội dung",
    "recipients_to": "Kính gửi",
    "project": "Dự án",
    "document_group": "Nhóm hồ sơ",
    "keywords": "Từ khóa",
}

WARNING_LABELS_VI: dict[str, str] = {
    "MISSING_DOC_NUMBER": "Thiếu số văn bản",
    "MISSING_OR_INVALID_DATE": "Thiếu hoặc sai ngày ban hành",
    "DATE_NUMBER_YEAR_MISMATCH": "Lệch năm giữa số văn bản và ngày",
    "MISSING_SUMMARY": "Thiếu trích yếu nội dung",
    "LOW_RECIPIENTS_CONFIDENCE": "Độ tin cậy Kính gửi thấp",
    "DUPLICATE_DOC_NUMBER": "Trùng số văn bản",
    "DUPLICATE_CONTENT": "Trùng nội dung PDF",
    "LOW_OCR_QUALITY": "Chất lượng OCR thấp",
    "MULTI_DOCUMENT_PDF": "PDF chứa nhiều văn bản",
    "ENCRYPTED_PDF": "PDF được mã hóa mật khẩu",
    "CORRUPTED_PDF": "PDF bị hỏng cấu trúc",
    "ONLINE_ONLY_SKIPPED": "File Google Drive chỉ có trên cloud",
    "DOC_TYPE_CONFLICT": "Xung đột loại văn bản",
    "PROJECT_CONFLICT": "Xung đột nhiều dự án khớp",
    "FUTURE_DATE_WARNING": "Ngày ban hành ở tương lai",
    "RECIPIENTS_END_UNCERTAIN": "Chưa rõ điểm kết thúc Kính gửi",
    "TEXT_SOURCE_CONFLICT": "Xung đột nội dung PDF Text và OCR",
    "MAIN_DOCUMENT_BOUNDARY_UNCERTAIN": "Chưa xác định chắc chắn ranh giới văn bản chính",
    "DOC_NUMBER_CONFLICT": "Kết quả nhận dạng số văn bản chưa thống nhất",
    "ISSUE_DATE_CONFLICT": "Kết quả nhận dạng ngày văn bản chưa thống nhất",
    "NON_ADMINISTRATIVE_PDF": "Phi văn bản hành chính (bỏ qua nhanh từ Trang 1)",
}

DOSSIER_GROUPS_VI: list[str] = [
    "Pháp lý",
    "Quản lý dự án",
    "Khảo sát",
    "Thiết kế",
    "Thẩm tra/Thẩm định",
    "GPMB",
    "Đấu thầu",
    "Hợp đồng",
    "Thi công",
    "Chất lượng/Nghiệm thu",
    "An toàn/RAMS",
    "Tài chính/Thanh toán",
    "Quyết toán",
    "Báo cáo",
    "Khác",
]


def label_review_status(value: str | None) -> str:
    if not value:
        return "Chưa rõ"
    return REVIEW_STATUS_LABELS.get(value, value)


def label_sync_state(value: str | None) -> str:
    if not value:
        return "Chưa rõ"
    return SYNC_STATE_LABELS.get(value, value)


def label_pdf_type(value: str | None) -> str:
    if not value:
        return "Chưa rõ"
    return PDF_TYPE_LABELS.get(value, value)


def label_warning(code: str) -> str:
    return WARNING_LABELS_VI.get(code, code)
