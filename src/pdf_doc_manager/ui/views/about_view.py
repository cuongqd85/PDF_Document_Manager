"""Reusable About, Author Copyright, Built-in GitHub Updater, and crisp 260x260 Donate QR + Copy STK widget."""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from typing import Callable

from PySide6.QtCore import Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from pdf_doc_manager.config import detect_assets_root, detect_project_root
from pdf_doc_manager.constants import (
    APP_AUTHOR,
    APP_COPYRIGHT_FULL,
    APP_NAME,
    APP_VERSION,
    DONATE_ACCOUNT_NUMBER,
    DONATE_ACCOUNT_OWNER,
    DONATE_CHANNEL,
    DONATE_SUGGESTED_NOTE,
    GITHUB_REPO_NAME,
    GITHUB_REPO_OWNER,
)
from pdf_doc_manager.core.updater import (
    GitHubUpdater,
    ReleaseInfo,
    UpdateApplyResult,
    UpdateCheckResult,
    UpdateLaunchError,
    launch_update_script,
)

DONATE_QR_SIZE_PX = 260


class _UpdateCheckWorker(QThread):
    finished_check = Signal(object)

    def __init__(
        self,
        updater: GitHubUpdater,
        current_version: str = APP_VERSION,
        *,
        app_dir: Path | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._updater = updater
        self._current_version = current_version
        self._app_dir = app_dir

    def run(self) -> None:
        res = self._updater.check_for_updates(
            current_version=self._current_version,
            app_dir=self._app_dir,
        )
        self.finished_check.emit(res)


class _UpdateDownloadWorker(QThread):
    progress_changed = Signal(int, int)
    finished_apply = Signal(object)

    def __init__(
        self,
        updater: GitHubUpdater,
        release: ReleaseInfo,
        app_dir: Path,
        *,
        update_mode: str = "full",
        launch_helper: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._updater = updater
        self._release = release
        self._app_dir = app_dir
        self._update_mode = "patch" if update_mode == "patch" else "full"
        self._launch_helper = launch_helper

    def run(self) -> None:
        try:
            dl_dir = Path(tempfile.gettempdir()) / "pdm_updates"
            use_patch = self._update_mode == "patch"
            expected_sha256 = self._updater.resolve_release_sha256(
                self._release, use_patch=use_patch
            )
            zip_path = self._updater.download_release_zip(
                self._release,
                dl_dir,
                expected_sha256=expected_sha256,
                require_sha256=True,
                use_patch=use_patch,
                progress_cb=self.progress_changed.emit,
            )
            # Stage & re-verify SHA-256 inside worker thread; helper is launched with handshake right before quit()
            res = self._updater.stage_update_and_build_restart_script(
                zip_path,
                self._app_dir,
                expected_sha256=expected_sha256,
                downloaded_zip_path=zip_path,
                update_mode=self._update_mode,
                launch_helper=False,
            )
        except Exception as exc:
            res = UpdateApplyResult(ok=False, message=f"Lỗi tải/xác thực bản cập nhật: {exc}")
        self.finished_apply.emit(res)


class AppUpdateDialog(QDialog):
    """Built-in GitHub Releases Updater dialog (strictly preserves `portable_data/` & API keys)."""

    restart_requested = Signal()

    def __init__(
        self,
        *,
        updater: GitHubUpdater | None = None,
        current_version: str = APP_VERSION,
        app_dir: Path | None = None,
        auto_check: bool = True,
        launch_helper: bool | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.updater = updater or GitHubUpdater()
        self.current_version = current_version
        self.app_dir = app_dir or detect_project_root()
        self._launch_helper = (
            bool(getattr(sys, "frozen", False)) if launch_helper is None else bool(launch_helper)
        )
        self._check_worker: _UpdateCheckWorker | None = None
        self._dl_worker: _UpdateDownloadWorker | None = None
        self.last_check_result: UpdateCheckResult | None = None
        self.last_apply_result: UpdateApplyResult | None = None

        self.setWindowTitle(f"Kiểm tra & Cập nhật phiên bản mới — {APP_NAME}")
        self.resize(620, 460)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        lbl_head = QLabel(f"Cập nhật tự động qua GitHub Releases ({GITHUB_REPO_OWNER}/{GITHUB_REPO_NAME})")
        lbl_head.setStyleSheet("font-size: 11.5pt; font-weight: 700; color: #1B3A5C;")
        lbl_head.setWordWrap(True)
        root.addWidget(lbl_head)

        lbl_safe = QLabel(
            f"Phiên bản hiện tại: <b>v{self.current_version}</b> • "
            "Cơ chế cập nhật an toàn <b>tuyệt đối bỏ qua thư mục <code>portable_data/</code></b> "
            "(giữ nguyên 100% cơ sở dữ liệu văn bản, API Key và cấu hình AI)."
        )
        lbl_safe.setWordWrap(True)
        lbl_safe.setTextFormat(Qt.TextFormat.RichText)
        lbl_safe.setStyleSheet(
            "background: #F0FDF4; color: #166534; border: 1px solid #BBF7D0; "
            "border-radius: 6px; padding: 8px 10px;"
        )
        root.addWidget(lbl_safe)

        self.lbl_status = QLabel("Sẵn sàng kiểm tra phiên bản mới từ GitHub Releases...")
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setStyleSheet("font-weight: 600; color: #1B5E9E;")
        root.addWidget(self.lbl_status)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setVisible(False)
        root.addWidget(self.progress)

        self.txt_notes = QPlainTextEdit()
        self.txt_notes.setReadOnly(True)
        self.txt_notes.setPlaceholderText("Thông tin ghi chú phát hành (Release Notes) sẽ hiển thị tại đây...")
        root.addWidget(self.txt_notes, 1)

        btn_row = QHBoxLayout()
        self.btn_recheck = QPushButton("Kiểm tra lại")
        self.btn_open_release = QPushButton("Mở trang GitHub Release")
        self.btn_open_release.setEnabled(False)
        self.btn_download_apply = QPushButton("⬇ Tải && Cập nhật ngay (Giữ nguyên dữ liệu)")
        self.btn_download_apply.setProperty("primary", True)
        self.btn_download_apply.setEnabled(False)
        self.btn_close = QPushButton("Đóng")
        btn_row.addWidget(self.btn_recheck)
        btn_row.addWidget(self.btn_open_release)
        btn_row.addStretch(1)
        btn_row.addWidget(self.btn_download_apply)
        btn_row.addWidget(self.btn_close)
        root.addLayout(btn_row)

        self.btn_recheck.clicked.connect(self.start_check)
        self.btn_open_release.clicked.connect(self._open_release_page)
        self.btn_download_apply.clicked.connect(self.start_download_and_apply)
        self.btn_close.clicked.connect(self.accept)

        if auto_check:
            self.start_check()

    def start_check(self) -> None:
        if self._check_worker is not None and self._check_worker.isRunning():
            return
        self.btn_recheck.setEnabled(False)
        self.btn_download_apply.setEnabled(False)
        self.lbl_status.setStyleSheet("font-weight: 600; color: #1B5E9E;")
        self.lbl_status.setText("Đang kiểm tra phiên bản mới nhất trên GitHub Releases...")
        worker = _UpdateCheckWorker(
            self.updater,
            self.current_version,
            app_dir=self.app_dir,
            parent=self,
        )
        worker.finished_check.connect(self._on_check_finished)
        self._check_worker = worker
        worker.start()

    def _on_check_finished(self, result: object) -> None:
        if self._check_worker is not None:
            self._check_worker.wait(2000)
            self._check_worker.deleteLater()
            self._check_worker = None
        assert isinstance(result, UpdateCheckResult)
        self.last_check_result = result
        self.btn_recheck.setEnabled(True)

        if result.error_message:
            self.lbl_status.setStyleSheet("font-weight: 600; color: #C5221F;")
            self.lbl_status.setText(result.error_message)
            return

        rel = result.release
        if rel is not None:
            self.btn_open_release.setEnabled(bool(rel.html_url))
            self.txt_notes.setPlainText(
                f"{rel.title} ({rel.tag_name})\n\n{rel.body or '(Không có ghi chú phát hành)'}"
            )
        if result.has_update and rel is not None:
            self.lbl_status.setStyleSheet("font-weight: 600; color: #15803D;")
            use_patch = result.selected_update_mode == "patch" and bool(rel.patch_zip_url)
            if use_patch:
                patch_mb = rel.patch_zip_size / (1024 * 1024) if rel.patch_zip_size else 0.0
                full_mb = rel.portable_zip_size / (1024 * 1024) if rel.portable_zip_size else 0.0
                size_note = (
                    f" — ⚡ Cập nhật nhanh chỉ tải phần thay đổi ({patch_mb:.1f} MB thay vì {full_mb:.1f} MB)"
                    if patch_mb > 0 and full_mb > 0
                    else " — ⚡ Cập nhật nhanh chỉ tải phần thay đổi"
                )
                self.lbl_status.setText(
                    f"🎉 Có phiên bản mới: v{result.latest_version} (hiện tại: v{result.current_version}){size_note}"
                )
                btn_lbl = (
                    f"⚡ Tải bản vá nhanh ({patch_mb:.1f} MB) && Cập nhật"
                    if patch_mb > 0
                    else "⚡ Tải bản vá nhanh && Cập nhật"
                )
                self.btn_download_apply.setText(btn_lbl)
                self.btn_download_apply.setEnabled(True)
            else:
                sz_mb = f" ({rel.portable_zip_size / (1024 * 1024):.1f} MB)" if rel.portable_zip_size else ""
                self.lbl_status.setText(
                    f"🎉 Có phiên bản mới: v{result.latest_version} (hiện tại: v{result.current_version}){sz_mb}"
                )
                self.btn_download_apply.setText("⬇ Tải && Cập nhật ngay (Giữ nguyên dữ liệu)")
                self.btn_download_apply.setEnabled(bool(rel.portable_zip_url))
        else:
            self.lbl_status.setStyleSheet("font-weight: 600; color: #15803D;")
            self.lbl_status.setText(
                f"✓ Bạn đang dùng phiên bản mới nhất (v{result.current_version})."
            )
            self.btn_download_apply.setEnabled(False)

    def _open_release_page(self) -> None:
        if self.last_check_result and self.last_check_result.release and self.last_check_result.release.html_url:
            QDesktopServices.openUrl(QUrl(self.last_check_result.release.html_url))

    def start_download_and_apply(self) -> None:
        if self._dl_worker is not None and self._dl_worker.isRunning():
            return
        if not self.last_check_result or not self.last_check_result.release:
            return
        rel = self.last_check_result.release
        selected_mode = self.last_check_result.selected_update_mode
        use_patch = selected_mode == "patch" and bool(rel.patch_zip_url)
        if not (rel.patch_zip_url if use_patch else rel.portable_zip_url):
            return
        self.btn_download_apply.setEnabled(False)
        self.btn_recheck.setEnabled(False)
        self.progress.setVisible(True)
        self.progress.setValue(0)
        self.lbl_status.setStyleSheet("font-weight: 600; color: #1B5E9E;")
        target_lbl = (rel.patch_zip_name if use_patch else rel.portable_zip_name) or rel.tag_name
        self.lbl_status.setText(f"Đang tải {target_lbl}...")

        worker = _UpdateDownloadWorker(
            self.updater,
            rel,
            self.app_dir,
            update_mode=("patch" if use_patch else "full"),
            launch_helper=self._launch_helper,
            parent=self,
        )
        worker.progress_changed.connect(self._on_download_progress)
        worker.finished_apply.connect(self._on_apply_finished)
        self._dl_worker = worker
        worker.start()

    def _on_download_progress(self, downloaded: int, total: int) -> None:
        if total > 0:
            pct = int(min(100, (downloaded * 100) // total))
            self.progress.setValue(pct)
            self.lbl_status.setText(
                f"Đang tải bản cập nhật: {downloaded / (1024 * 1024):.1f} / {total / (1024 * 1024):.1f} MB ({pct}%)"
            )
        else:
            self.lbl_status.setText(f"Đang tải bản cập nhật: {downloaded / (1024 * 1024):.1f} MB...")

    def _on_apply_finished(self, result: object) -> None:
        if self._dl_worker is not None:
            self._dl_worker.wait(2000)
            self._dl_worker.deleteLater()
            self._dl_worker = None
        assert isinstance(result, UpdateApplyResult)
        self.last_apply_result = result
        self.btn_recheck.setEnabled(True)

        if not result.ok:
            self.lbl_status.setStyleSheet("font-weight: 600; color: #C5221F;")
            self.lbl_status.setText(result.message or "Cập nhật thất bại.")
            self.btn_download_apply.setEnabled(True)
            return

        self.progress.setValue(100)
        self.lbl_status.setStyleSheet("font-weight: 600; color: #15803D;")
        self.lbl_status.setText(f"✓ {result.message}")
        if self._launch_helper and result.restart_script_path is not None:
            QMessageBox.information(
                self,
                "Sẵn sàng khởi động lại để hoàn tất cập nhật",
                f"{result.message}\n\n"
                "Ứng dụng sẽ đóng ngay bây giờ để cập nhật tệp thực thi mới (giữ nguyên toàn bộ portable_data/) "
                "và tự động khởi động lại.",
            )
            try:
                launch_update_script(result.restart_script_path, app_dir=self.app_dir)
            except (UpdateLaunchError, OSError, FileNotFoundError) as exc:
                self.lbl_status.setStyleSheet("font-weight: 600; color: #C5221F;")
                self.lbl_status.setText(
                    f"Không thể khởi chạy trình cập nhật tự động: {exc}. "
                    "Vui lòng bấm 'Mở trang GitHub Release' để tải thủ công."
                )
                self.btn_download_apply.setEnabled(True)
                self.btn_open_release.setEnabled(
                    bool(
                        self.last_check_result
                        and self.last_check_result.release
                        and self.last_check_result.release.html_url
                    )
                )
                return
            self.restart_requested.emit()
            self.accept()
            QApplication.quit()


class AboutDonateWidget(QFrame):
    """Displays official copyright, built-in GitHub updater button, crisp 260x260 QR code, and one-click Copy STK."""

    restart_for_update_requested = Signal()

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        updater: GitHubUpdater | None = None,
    ) -> None:
        super().__init__(parent)
        self._updater = updater
        self.setStyleSheet(
            "QFrame { background-color: #FFFFFF; border: 1px solid #CBD5E1; border-radius: 8px; }"
        )
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 12, 14, 12)
        outer.setSpacing(10)

        head_row = QHBoxLayout()
        title_col = QVBoxLayout()
        self.lbl_title = QLabel(f"{APP_NAME} v{APP_VERSION}")
        self.lbl_title.setStyleSheet(
            "font-size: 12pt; font-weight: 700; color: #1B3A5C; border: none;"
        )
        self.lbl_copyright = QLabel(f"Tác giả: {APP_AUTHOR}  •  {APP_COPYRIGHT_FULL}")
        self.lbl_copyright.setWordWrap(True)
        self.lbl_copyright.setStyleSheet("font-weight: 600; color: #334155; border: none;")
        title_col.addWidget(self.lbl_title)
        title_col.addWidget(self.lbl_copyright)

        self.btn_check_update = QPushButton("Kiểm tra && Cập nhật phiên bản mới")
        self.btn_check_update.setProperty("primary", True)
        self.btn_check_update.setToolTip(
            "Kiểm tra phiên bản mới từ GitHub Releases và cập nhật an toàn không mất dữ liệu portable_data/"
        )
        head_row.addLayout(title_col, 1)
        head_row.addWidget(self.btn_check_update, 0, Qt.AlignmentFlag.AlignTop)
        outer.addLayout(head_row)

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
        self.btn_check_update.clicked.connect(self.open_update_dialog)

    def open_update_dialog(self) -> AppUpdateDialog:
        dlg = AppUpdateDialog(updater=self._updater, parent=self)
        dlg.restart_requested.connect(self.restart_for_update_requested.emit)
        dlg.exec()
        return dlg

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
