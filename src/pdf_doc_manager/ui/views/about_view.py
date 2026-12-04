"""Reusable About, Author Copyright, and crisp 260x260 Donate QR + One-Click Copy STK widget."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from pdf_doc_manager.config import detect_assets_root
from pdf_doc_manager.constants import (
    APP_AUTHOR,
    APP_COPYRIGHT_FULL,
    APP_NAME,
    APP_VERSION,
    DONATE_ACCOUNT_NUMBER,
    DONATE_ACCOUNT_OWNER,
    DONATE_CHANNEL,
    DONATE_SUGGESTED_NOTE,
)

DONATE_QR_SIZE_PX = 260


class AboutDonateWidget(QFrame):
    """Displays official v1.0.0 copyright, crisp 260x260 QR code, and one-click Copy STK button."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setStyleSheet(
            "QFrame { background-color: #FFFFFF; border: 1px solid #CBD5E1; border-radius: 8px; }"
        )
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 12, 14, 12)
        outer.setSpacing(10)

        self.lbl_title = QLabel(f"{APP_NAME} v{APP_VERSION}")
        self.lbl_title.setStyleSheet(
            "font-size: 12pt; font-weight: 700; color: #1B3A5C; border: none;"
        )
        self.lbl_copyright = QLabel(f"Tác giả: {APP_AUTHOR}  •  {APP_COPYRIGHT_FULL}")
        self.lbl_copyright.setWordWrap(True)
        self.lbl_copyright.setStyleSheet("font-weight: 600; color: #334155; border: none;")
        outer.addWidget(self.lbl_title)
        outer.addWidget(self.lbl_copyright)

        donate_box = QGroupBox("Ủng hộ tác giả phát triển ứng dụng (Tùy chọn tự nguyện)")
        donate_box.setStyleSheet(
            "QGroupBox { font-weight: 600; color: #1B3A5C; border: 1px solid #E2E8F0; "
            "border-radius: 6px; margin-top: 8px; padding-top: 10px; background: #F8FAFC; }"
            "QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; }"
        )
        row = QHBoxLayout(donate_box)
        row.setContentsMargins(12, 12, 12, 12)
        row.setSpacing(16)

        self.lbl_qr = QLabel()
        self.lbl_qr.setFixedSize(DONATE_QR_SIZE_PX, DONATE_QR_SIZE_PX)
        self.lbl_qr.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_qr.setContentsMargins(0, 0, 0, 0)
        self.lbl_qr.setStyleSheet(
            "background: #FFFFFF; border: 1px solid #CBD5E1; border-radius: 6px; padding: 0px;"
        )
        qr_path = detect_assets_root() / "donate_qr.png"
        pix = QPixmap(str(qr_path)) if qr_path.is_file() else QPixmap()
        if not pix.isNull():
            # Preserve exact QR pixel aspect ratio without anti-aliasing blur
            scaled_qr = pix.scaled(
                DONATE_QR_SIZE_PX,
                DONATE_QR_SIZE_PX,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.FastTransformation,
            )
            self.lbl_qr.setPixmap(scaled_qr)
        else:
            self.lbl_qr.setText("Mã QR\n(assets/donate_qr.png)")

        info_col = QVBoxLayout()
        info_col.setSpacing(8)
        self.lbl_intro = QLabel(
            "Phần mềm được cung cấp hoàn toàn miễn phí và đầy đủ tính năng. "
            "Nếu ứng dụng hữu ích cho công việc của bạn, bạn có thể quét mã QR hoặc chuyển khoản ủng hộ tác giả:"
        )
        self.lbl_intro.setWordWrap(True)
        self.lbl_intro.setStyleSheet("color: #334155; border: none; background: transparent;")

        self.lbl_details = QLabel(
            f"• Chủ tài khoản: <b>{DONATE_ACCOUNT_OWNER}</b><br>"
            f"• Số tài khoản (STK): <b><code>{DONATE_ACCOUNT_NUMBER}</code></b><br>"
            f"• Kênh nhận: {DONATE_CHANNEL}<br>"
            f"• Nội dung gợi ý: <code>{DONATE_SUGGESTED_NOTE}</code>"
        )
        self.lbl_details.setWordWrap(True)
        self.lbl_details.setTextFormat(Qt.TextFormat.RichText)
        self.lbl_details.setStyleSheet(
            "color: #1E293B; border: none; background: transparent; line-height: 1.45;"
        )

        stk_row = QHBoxLayout()
        stk_row.setSpacing(10)
        self.btn_copy_stk = QPushButton("Copy STK")
        self.btn_copy_stk.setProperty("primary", True)
        self.btn_copy_stk.setToolTip(
            f"Sao chép nhanh Số tài khoản {DONATE_ACCOUNT_NUMBER} vào bộ nhớ tạm"
        )
        self.lbl_stk_copied = QLabel("")
        self.lbl_stk_copied.setStyleSheet(
            "color: #137333; font-weight: 600; border: none; background: transparent;"
        )
        stk_row.addWidget(self.btn_copy_stk, 0)
        stk_row.addWidget(self.lbl_stk_copied, 1)

        self.lbl_thanks = QLabel("Trân trọng cảm ơn sự đồng hành của bạn!")
        self.lbl_thanks.setStyleSheet(
            "color: #0F766E; font-style: italic; border: none; background: transparent;"
        )

        info_col.addWidget(self.lbl_intro)
        info_col.addWidget(self.lbl_details)
        info_col.addLayout(stk_row)
        info_col.addWidget(self.lbl_thanks)
        info_col.addStretch(1)

        row.addWidget(self.lbl_qr, 0, Qt.AlignmentFlag.AlignTop)
        row.addLayout(info_col, 1)
        outer.addWidget(donate_box)

        self.btn_copy_stk.clicked.connect(self.copy_account_number)

    def copy_account_number(self) -> None:
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(DONATE_ACCOUNT_NUMBER)
        self.lbl_stk_copied.setText(f"Đã sao chép STK: {DONATE_ACCOUNT_NUMBER}")


def create_about_donate_widget(
    parent: QWidget | None = None,
) -> tuple[AboutDonateWidget, QLabel]:
    """Build reusable author copyright + VietQR/MoMo donation widget with crisp 260x260 QR."""
    widget = AboutDonateWidget(parent)
    return widget, widget.lbl_qr
