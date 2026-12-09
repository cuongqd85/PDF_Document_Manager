"""Interactive dialog for browsing ANY local folder or arbitrary PDF files, re-running AI/OCR
extraction to propose clean standardized filenames, previewing PDFs, and renaming safely with Undo."""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Callable, Sequence

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from pdf_doc_manager.application.adhoc_rename_service import (
    AdHocFileItem,
    AdHocRenameService,
    discover_pdfs_in_folder,
)
from pdf_doc_manager.application.document_service import DocumentService
from pdf_doc_manager.application.file_renamer import _is_file_safe, sanitize_target_filename
from pdf_doc_manager.application.settings_service import SettingsService
from pdf_doc_manager.infrastructure.ai.multi_provider_client import MultiProviderAiClient
from pdf_doc_manager.infrastructure.pdf.factory import create_pdf_engine
from pdf_doc_manager.infrastructure.watcher.win_context_menu import (
    install_windows_context_menu,
    is_windows_context_menu_installed,
    uninstall_windows_context_menu,
)
from pdf_doc_manager.ui.widgets.wheel_guard import install_wheel_guard
from pdf_doc_manager.ui.workers.async_runner import UiTaskSlot


class _AdHocExtractWorker(QThread):
    """Background worker extracting metadata & updating filename proposals for selected ad-hoc PDFs."""

    item_updated = Signal(int)
    progress_changed = Signal(int, int, str)
    finished_batch = Signal(int, int, bool)

    def __init__(
        self,
        service: AdHocRenameService,
        items: list[AdHocFileItem],
        indices: list[int],
        *,
        settings_service: SettingsService,
        use_ai: bool,
        high_dpi_full_page: bool,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._service = service
        self._items = items
        self._indices = list(indices)
        self._settings_service = settings_service
        self._use_ai = use_ai
        self._high_dpi_full_page = high_dpi_full_page
        self._cancel_event = threading.Event()

    def request_stop(self) -> None:
        self._cancel_event.set()

    def run(self) -> None:
        cfg = self._settings_service.get_config()
        pdf_engine = create_pdf_engine()
        ai_client = MultiProviderAiClient(cfg.ai) if self._use_ai else None
        total = len(self._indices)
        ok_count = 0
        err_count = 0
        cancelled = False

        for step, row_idx in enumerate(self._indices, start=1):
            if self._cancel_event.is_set():
                cancelled = True
                break
            if not (0 <= row_idx < len(self._items)):
                continue
            item = self._items[row_idx]
            self.progress_changed.emit(step - 1, total, f"({step}/{total}) {item.file_path.name}")
            try:
                self._service.extract_and_propose_item(
                    item,
                    rename_config=cfg.auto_rename,
                    ai_config=cfg.ai,
                    ocr_config=cfg.ocr,
                    use_ai=self._use_ai,
                    high_dpi_full_page=self._high_dpi_full_page,
                    ai_client=ai_client,
                    pdf_engine=pdf_engine,
                )
                if item.error_message:
                    err_count += 1
                else:
                    ok_count += 1
            except Exception as exc:
                item.error_message = str(exc)
                item.source_info = f"⚠ Lỗi: {str(exc)[:60]}"
                err_count += 1
            self.item_updated.emit(row_idx)
            self.progress_changed.emit(step, total, f"({step}/{total}) Xong {item.file_path.name}")

        self.finished_batch.emit(ok_count, err_count, cancelled)


class AdHocRenameDialog(QDialog):
    """Browse ANY local folder or arbitrary PDF files, re-extract to propose clean names, preview, and rename."""

    files_renamed = Signal()

    COL_CHECK = 0
    COL_ORIGINAL = 1
    COL_TARGET = 2
    COL_SOURCE = 3

    def __init__(
        self,
        doc_service: DocumentService,
        settings_service: SettingsService,
        *,
        suppress_cb: Callable[[Path], None] | None = None,
        initial_dir: Path | str | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.doc_service = doc_service
        self.settings_service = settings_service
        self._suppress_cb = suppress_cb
        self._last_browse_dir = str(initial_dir or "")
        self.service = AdHocRenameService(doc_service.db, pdf_engine=doc_service.pdf_engine)
        self._items: list[AdHocFileItem] = []
        self._last_renamed_batch: list[tuple[Path, Path, int | None]] = []
        self._worker: _AdHocExtractWorker | None = None
        self._preview_slot = UiTaskSlot(self)
        self._preview_row_idx: int = -1
        self._preview_page: int = 1
        self._preview_page_count: int = 1
        self._preview_pixmap: QPixmap | None = None

        self.setWindowTitle("Đổi tên trực tiếp từ Thư mục / File PDF bất kỳ")
        self.setWindowFlags(
            self.windowFlags()
            | Qt.WindowType.WindowMaximizeButtonHint
            | Qt.WindowType.WindowMinimizeButtonHint
        )
        self.resize(1180, 720)

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(8)

        # 1. Source picker bar
        src_row = QHBoxLayout()
        src_row.setSpacing(6)
        self.btn_pick_folder = QPushButton("📂 Chọn thư mục bất kỳ...")
        self.btn_pick_folder.setToolTip(
            "Mở bất kỳ thư mục nào trên máy (không cần thêm vào Thư mục quét) để chọn file PDF và đề xuất đổi tên"
        )
        self.btn_pick_files = QPushButton("📄 Chọn các file PDF...")
        self.btn_pick_files.setToolTip(
            "Chọn trực tiếp 1 hoặc nhiều file PDF bất kỳ để chạy lại trích xuất và đề xuất tên chuẩn"
        )
        self.chk_recursive = QCheckBox("Gồm thư mục con")
        self.chk_recursive.setToolTip("Khi chọn thư mục, nạp luôn các file PDF nằm trong thư mục con")
        self.lbl_source = QLabel("Chưa chọn thư mục / file nào.")
        self.lbl_source.setStyleSheet("color: #475569; font-style: italic;")
        self.btn_win_context_menu = QPushButton("🖱️ Gắn chuột phải Windows")
        self.btn_win_context_menu.setToolTip(
            "Gắn/gỡ lựa chọn 'Trích xuất lại & Đề xuất đổi tên...' vào menu chuột phải Windows Explorer "
            "(không cần quyền Admin — hỗ trợ chọn nhiều file PDF hoặc thư mục)"
        )
        self.btn_win_context_menu.setVisible(os.name == "nt")
        self.btn_clear_list = QPushButton("Xóa danh sách")
        src_row.addWidget(self.btn_pick_folder)
        src_row.addWidget(self.btn_pick_files)
        src_row.addWidget(self.chk_recursive)
        src_row.addWidget(self.lbl_source, 1)
        src_row.addWidget(self.btn_win_context_menu)
        src_row.addWidget(self.btn_clear_list)
        root.addLayout(src_row)

        # 2. Extraction & Selection toolbar
        act_row = QHBoxLayout()
        act_row.setSpacing(6)
        self.btn_sel_all = QPushButton("☑ Chọn tất cả")
        self.btn_sel_none = QPushButton("☐ Bỏ chọn")
        self.btn_extract_ai = QPushButton("✨ Trích xuất lại & Đề xuất tên (AI)")
        self.btn_extract_ai.setProperty("primary", True)
        self.btn_extract_ai.setToolTip(
            "Chạy lại AI Vision trên các file đã tích [✓] để đọc bìa/tiêu đề và đề xuất tên chuẩn mới (HSTKKT, TKBVTC, BCKS, CV, QĐ...)"
        )
        self.chk_fullpage_hd = QCheckBox("Quét nét nguyên Tr.1")
        self.chk_fullpage_hd.setChecked(True)
        self.chk_fullpage_hd.setToolTip(
            "Gửi nguyên Trang 1 độ phân giải cao (khuyên dùng cho Hồ sơ thiết kế, Khảo sát, Hợp đồng, Phụ lục, Biên bản)"
        )
        self.btn_extract_local = QPushButton("⚡ Đề xuất nhanh (Text/OCR)")
        self.btn_extract_local.setToolTip(
            "Đọc text PDF / OCR cục bộ (không tốn AI) và tạo đề xuất tên theo quy tắc hiện tại"
        )
        self.btn_stop_extract = QPushButton("Dừng")
        self.btn_stop_extract.setVisible(False)
        act_row.addWidget(self.btn_sel_all)
        act_row.addWidget(self.btn_sel_none)
        act_row.addSpacing(8)
        act_row.addWidget(self.btn_extract_ai)
        act_row.addWidget(self.chk_fullpage_hd)
        act_row.addWidget(self.btn_extract_local)
        act_row.addWidget(self.btn_stop_extract)
        act_row.addStretch(1)
        root.addLayout(act_row)

        # Progress strip (hidden when idle)
        self.progress_bar = QProgressBar()
        self.progress_bar.setTextVisible(True)
        self.progress_bar.setFixedHeight(18)
        self.progress_bar.setVisible(False)
        root.addWidget(self.progress_bar)

        # 3. Main splitter: editable table + live PDF preview
        splitter = QSplitter(Qt.Orientation.Horizontal)

        self.tbl_files = QTableWidget(0, 4)
        self.tbl_files.setHorizontalHeaderLabels(
            [
                "Chọn",
                "Tên file gốc (Hiện tại)",
                "Tên file đích đề xuất (Nhấp đúp để sửa)",
                "Nguồn / Loại hồ sơ",
            ]
        )
        self.tbl_files.setAlternatingRowColors(True)
        self.tbl_files.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl_files.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tbl_files.verticalHeader().setVisible(False)
        hdr = self.tbl_files.horizontalHeader()
        hdr.setSectionResizeMode(self.COL_CHECK, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(self.COL_ORIGINAL, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(self.COL_TARGET, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(self.COL_SOURCE, QHeaderView.ResizeMode.ResizeToContents)
        splitter.addWidget(self.tbl_files)

        # Lightweight standalone PDF preview pane (works for ANY local PDF path)
        preview_w = QWidget()
        pv_l = QVBoxLayout(preview_w)
        pv_l.setContentsMargins(4, 0, 0, 0)
        pv_l.setSpacing(4)
        pv_hdr = QHBoxLayout()
        self.btn_pv_prev = QPushButton("◀")
        self.btn_pv_prev.setFixedWidth(30)
        self.lbl_pv_page = QLabel("Trang 0 / 0")
        self.btn_pv_next = QPushButton("▶")
        self.btn_pv_next.setFixedWidth(30)
        self.btn_pv_open = QPushButton("Mở ngoài")
        pv_hdr.addWidget(self.btn_pv_prev)
        pv_hdr.addWidget(self.lbl_pv_page)
        pv_hdr.addWidget(self.btn_pv_next)
        pv_hdr.addStretch(1)
        pv_hdr.addWidget(self.btn_pv_open)
        pv_l.addLayout(pv_hdr)

        self.pv_scroll = QScrollArea()
        self.pv_scroll.setWidgetResizable(True)
        self.lbl_pv_img = QLabel("Chọn một tệp bên trái để xem trước trang PDF.")
        self.lbl_pv_img.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_pv_img.setStyleSheet("color: #64748B; background-color: #F8FAFC; padding: 12px;")
        self.pv_scroll.setWidget(self.lbl_pv_img)
        pv_l.addWidget(self.pv_scroll, 1)
        splitter.addWidget(preview_w)
        splitter.setStretchFactor(0, 62)
        splitter.setStretchFactor(1, 38)
        splitter.setSizes([720, 440])
        root.addWidget(splitter, 1)

        # 4. Footer bar
        footer = QHBoxLayout()
        self.lbl_status = QLabel("Chưa có file nào.")
        self.lbl_status.setStyleSheet("font-weight: 600; color: #1B3A5C;")
        self.btn_undo_last = QPushButton("↶ Hoàn tác lần vừa đổi")
        self.btn_undo_last.setEnabled(False)
        self.btn_execute = QPushButton("✓ Đổi tên các file đã chọn (0)")
        self.btn_execute.setProperty("primary", True)
        self.btn_execute.setEnabled(False)
        self.btn_close = QPushButton("Đóng")
        footer.addWidget(self.lbl_status, 1)
        footer.addWidget(self.btn_undo_last)
        footer.addWidget(self.btn_execute)
        footer.addWidget(self.btn_close)
        root.addLayout(footer)

        # Signals
        self.btn_pick_folder.clicked.connect(self._on_pick_folder)
        self.btn_pick_files.clicked.connect(self._on_pick_files)
        self.btn_win_context_menu.clicked.connect(lambda _=False: self._toggle_win_context_menu())
        self.btn_clear_list.clicked.connect(self._clear_all)
        self.btn_sel_all.clicked.connect(lambda: self._set_all_selected(True))
        self.btn_sel_none.clicked.connect(lambda: self._set_all_selected(False))
        self.btn_extract_ai.clicked.connect(lambda: self._start_extraction(use_ai=True))
        self.btn_extract_local.clicked.connect(lambda: self._start_extraction(use_ai=False))
        self.btn_stop_extract.clicked.connect(self._stop_extraction)
        self.tbl_files.itemChanged.connect(self._on_table_item_changed)
        self.tbl_files.cellClicked.connect(lambda r, _c: self._preview_row(r))
        self.tbl_files.currentCellChanged.connect(lambda r, _c, _pr, _pc: self._preview_row(r))
        self.tbl_files.customContextMenuRequested.connect(self._show_table_context_menu)
        self.btn_pv_prev.clicked.connect(self._pv_prev_page)
        self.btn_pv_next.clicked.connect(self._pv_next_page)
        self.btn_pv_open.clicked.connect(self._pv_open_external)
        self.btn_execute.clicked.connect(lambda _=False: self.execute_selected_renames())
        self.btn_undo_last.clicked.connect(self.undo_last_batch)
        self.btn_close.clicked.connect(self.close)

        self._sync_win_context_menu_button()
        self._update_counters()
        install_wheel_guard(self)

    # ------------------------------------------------------------------
    # Loading folders / files
    # ------------------------------------------------------------------
    def load_folder(self, folder: Path | str, *, recursive: bool | None = None) -> int:
        rec = self.chk_recursive.isChecked() if recursive is None else bool(recursive)
        self._last_browse_dir = str(folder)
        pdfs = discover_pdfs_in_folder(folder, recursive=rec)
        cfg = self.settings_service.get_config()
        self._items = self.service.load_items(pdfs, cfg.auto_rename)
        self.lbl_source.setText(f"Thư mục: {folder} ({len(self._items)} PDF)")
        self._populate_table()
        if self._items:
            self._preview_row(0)
        return len(self._items)

    def add_files(self, file_paths: Sequence[Path | str], *, replace: bool = False) -> int:
        cfg = self.settings_service.get_config()
        new_items = self.service.load_items(list(file_paths), cfg.auto_rename)
        if replace:
            self._items = new_items
        else:
            existing_keys = {str(it.file_path).lower() for it in self._items}
            for it in new_items:
                if str(it.file_path).lower() not in existing_keys:
                    self._items.append(it)
                    existing_keys.add(str(it.file_path).lower())
        if file_paths:
            self._last_browse_dir = str(Path(file_paths[0]).parent)
        self.lbl_source.setText(f"Đã nạp {len(self._items)} file PDF")
        self._populate_table()
        if self._items and self._preview_row_idx < 0:
            self._preview_row(0)
        return len(self._items)

    def load_mixed_paths(
        self,
        paths: Sequence[Path | str],
        *,
        append: bool = True,
        recursive: bool | None = None,
    ) -> int:
        """Load any mix of local folders and individual `.pdf` files (e.g. from Windows Explorer or in-app context menus)."""
        rec = self.chk_recursive.isChecked() if recursive is None else bool(recursive)
        collected: list[Path] = []
        single_folder: Path | None = None
        folder_count = 0
        for raw in paths:
            if not raw:
                continue
            p = Path(raw)
            try:
                if p.is_dir():
                    folder_count += 1
                    single_folder = p
                    collected.extend(discover_pdfs_in_folder(p, recursive=rec))
                elif p.suffix.lower() == ".pdf" and _is_file_safe(p):
                    collected.append(p)
            except OSError:
                continue
        count = self.add_files(collected, replace=not append)
        if folder_count == 1 and single_folder is not None and len(paths) == 1:
            self._last_browse_dir = str(single_folder)
            self.lbl_source.setText(f"Thư mục: {single_folder} ({count} PDF)")
        elif count > 0:
            self.lbl_source.setText(f"Đã nạp {count} file PDF từ vùng chọn")
        return count

    def _sync_win_context_menu_button(self) -> None:
        if os.name != "nt":
            return
        installed = is_windows_context_menu_installed()
        if installed:
            self.btn_win_context_menu.setText("✓ Đã gắn chuột phải Windows")
            self.btn_win_context_menu.setStyleSheet(
                "QPushButton { color: #166534; background-color: #DCFCE7; border: 1px solid #86EFAC; }"
            )
        else:
            self.btn_win_context_menu.setText("🖱️ Gắn chuột phải Windows")
            self.btn_win_context_menu.setStyleSheet("")

    def _toggle_win_context_menu(self) -> None:
        if is_windows_context_menu_installed():
            reply = QMessageBox.question(
                self,
                "Gỡ menu chuột phải Windows Explorer",
                "Gỡ mục 'PDF Document Manager — Trích xuất lại & Đề xuất đổi tên...' khỏi menu chuột phải Windows Explorer?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
            ok, msg = uninstall_windows_context_menu()
        else:
            ok, msg = install_windows_context_menu()
        self._sync_win_context_menu_button()
        if ok:
            QMessageBox.information(self, "Menu chuột phải Windows Explorer", msg)
        else:
            QMessageBox.warning(self, "Menu chuột phải Windows Explorer", msg)

    def _show_table_context_menu(self, pos: object) -> None:
        row = self.tbl_files.rowAt(pos.y())  # type: ignore[attr-defined]
        if not (0 <= row < len(self._items)):
            return
        item = self._items[row]
        menu = QMenu(self)
        act_ai = menu.addAction("✨ Trích xuất lại & Đề xuất tên (AI) cho dòng này")
        act_local = menu.addAction("⚡ Đề xuất nhanh (Text/OCR) cho dòng này")
        menu.addSeparator()
        act_toggle = menu.addAction("☐ Bỏ tích dòng này" if item.selected else "☑ Tích chọn dòng này")
        menu.addSeparator()
        act_open_dir = menu.addAction("📂 Mở tại nguồn (Windows Explorer)")
        act_open_pdf = menu.addAction("📄 Mở file PDF")

        chosen = menu.exec(self.tbl_files.viewport().mapToGlobal(pos))  # type: ignore[arg-type]
        if chosen is None:
            return
        if chosen == act_ai:
            self._start_extraction(use_ai=True, indices=[row])
        elif chosen == act_local:
            self._start_extraction(use_ai=False, indices=[row])
        elif chosen == act_toggle:
            item.selected = not item.selected
            self.tbl_files.blockSignals(True)
            chk = self.tbl_files.item(row, self.COL_CHECK)
            if chk is not None:
                chk.setCheckState(
                    Qt.CheckState.Checked if item.selected else Qt.CheckState.Unchecked
                )
            self.tbl_files.blockSignals(False)
            self._update_counters()
        elif chosen == act_open_dir:
            self.doc_service.open_containing_folder(item.file_path)
        elif chosen == act_open_pdf:
            self.doc_service.open_pdf_external(item.file_path)

    def _on_pick_folder(self) -> None:
        chosen = QFileDialog.getExistingDirectory(
            self,
            "Chọn thư mục chứa file PDF cần đề xuất đổi tên",
            self._last_browse_dir,
        )
        if not chosen:
            return
        count = self.load_folder(chosen)
        if count == 0:
            QMessageBox.information(
                self,
                "Không có tệp PDF",
                f"Không tìm thấy tệp PDF nào trong thư mục:\n{chosen}",
            )

    def _on_pick_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "Chọn 1 hoặc nhiều file PDF để đề xuất đổi tên",
            self._last_browse_dir,
            "PDF Files (*.pdf);;All Files (*.*)",
        )
        if paths:
            self.add_files(paths, replace=False)

    def _clear_all(self) -> None:
        self._items.clear()
        self._preview_row_idx = -1
        self.lbl_source.setText("Chưa chọn thư mục / file nào.")
        self.lbl_pv_img.setPixmap(QPixmap())
        self.lbl_pv_img.setText("Chọn một tệp bên trái để xem trước trang PDF.")
        self.lbl_pv_page.setText("Trang 0 / 0")
        self._populate_table()

    # ------------------------------------------------------------------
    # Table rendering & editing
    # ------------------------------------------------------------------
    def _populate_table(self) -> None:
        self.tbl_files.blockSignals(True)
        self.tbl_files.setRowCount(len(self._items))
        for r, item in enumerate(self._items):
            self._write_row(r, item)
        self.tbl_files.blockSignals(False)
        self._update_counters()

    def _write_row(self, row: int, item: AdHocFileItem) -> None:
        chk = QTableWidgetItem()
        chk.setFlags(
            Qt.ItemFlag.ItemIsEnabled
            | Qt.ItemFlag.ItemIsUserCheckable
            | Qt.ItemFlag.ItemIsSelectable
        )
        chk.setCheckState(Qt.CheckState.Checked if item.selected else Qt.CheckState.Unchecked)
        self.tbl_files.setItem(row, self.COL_CHECK, chk)

        it_orig = QTableWidgetItem(item.file_path.name)
        it_orig.setToolTip(str(item.file_path))
        it_orig.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        self.tbl_files.setItem(row, self.COL_ORIGINAL, it_orig)

        it_tgt = QTableWidgetItem(item.proposed_name or item.file_path.name)
        it_tgt.setFlags(
            Qt.ItemFlag.ItemIsEnabled
            | Qt.ItemFlag.ItemIsSelectable
            | Qt.ItemFlag.ItemIsEditable
        )
        if item.will_change:
            f = QFont(it_tgt.font())
            f.setBold(True)
            it_tgt.setFont(f)
            it_tgt.setForeground(QColor("#0F4C75"))
        else:
            it_tgt.setForeground(QColor("#64748B"))
        self.tbl_files.setItem(row, self.COL_TARGET, it_tgt)

        it_src = QTableWidgetItem(item.source_info or "")
        it_src.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        if item.error_message:
            it_src.setToolTip(item.error_message)
            it_src.setForeground(QColor("#B91C1C"))
        self.tbl_files.setItem(row, self.COL_SOURCE, it_src)

    def _on_table_item_changed(self, tbl_item: QTableWidgetItem) -> None:
        row = tbl_item.row()
        col = tbl_item.column()
        if not (0 <= row < len(self._items)):
            return
        item = self._items[row]
        if col == self.COL_CHECK:
            item.selected = tbl_item.checkState() == Qt.CheckState.Checked
            self._preview_row(row)
        elif col == self.COL_TARGET:
            cleaned = sanitize_target_filename(
                tbl_item.text(), fallback_ext=item.file_path.suffix.lower() or ".pdf"
            )
            item.proposed_name = cleaned
            self.tbl_files.blockSignals(True)
            tbl_item.setText(cleaned)
            f = QFont(tbl_item.font())
            f.setBold(item.will_change)
            tbl_item.setFont(f)
            tbl_item.setForeground(QColor("#0F4C75" if item.will_change else "#64748B"))
            self.tbl_files.blockSignals(False)
        self._update_counters()

    def _set_all_selected(self, checked: bool) -> None:
        self.tbl_files.blockSignals(True)
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for r, item in enumerate(self._items):
            item.selected = checked
            it = self.tbl_files.item(r, self.COL_CHECK)
            if it is not None:
                it.setCheckState(state)
        self.tbl_files.blockSignals(False)
        self._update_counters()

    def _update_counters(self) -> None:
        total = len(self._items)
        selected = [it for it in self._items if it.selected]
        will_change = [it for it in selected if it.will_change]
        busy = self._worker is not None and self._worker.isRunning()
        self.lbl_status.setText(
            f"Đã nạp {total} tệp · Đã tích {len(selected)} · {len(will_change)} tệp sẽ đổi tên"
            if total > 0
            else "Hãy chọn 1 thư mục bất kỳ hoặc các file PDF để bắt đầu."
        )
        self.btn_extract_ai.setEnabled(len(selected) > 0 and not busy)
        self.btn_extract_local.setEnabled(len(selected) > 0 and not busy)
        self.btn_execute.setText(f"✓ Đổi tên các file đã chọn ({len(will_change)})")
        self.btn_execute.setEnabled(len(will_change) > 0 and not busy)
        self.btn_undo_last.setEnabled(bool(self._last_renamed_batch) and not busy)

    # ------------------------------------------------------------------
    # Background extraction & proposal
    # ------------------------------------------------------------------
    def _start_extraction(self, *, use_ai: bool, indices: list[int] | None = None) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        if indices is None:
            indices = [i for i, it in enumerate(self._items) if it.selected]
        if not indices:
            QMessageBox.information(
                self, "Chưa chọn tệp", "Vui lòng tích chọn ít nhất 1 tệp PDF để trích xuất & đề xuất tên."
            )
            return
        self.progress_bar.setRange(0, len(indices))
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("Đang khởi chạy trích xuất...")
        self.progress_bar.setVisible(True)
        self.btn_stop_extract.setVisible(True)
        self.btn_pick_folder.setEnabled(False)
        self.btn_pick_files.setEnabled(False)

        self._worker = _AdHocExtractWorker(
            self.service,
            self._items,
            indices,
            settings_service=self.settings_service,
            use_ai=use_ai,
            high_dpi_full_page=self.chk_fullpage_hd.isChecked(),
            parent=self,
        )
        self._worker.item_updated.connect(self._on_worker_item_updated)
        self._worker.progress_changed.connect(self._on_worker_progress)
        self._worker.finished_batch.connect(self._on_worker_finished)
        self._worker.start()
        self._update_counters()

    def _stop_extraction(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.request_stop()
            self.btn_stop_extract.setEnabled(False)

    def _on_worker_item_updated(self, row: int) -> None:
        if 0 <= row < len(self._items):
            self.tbl_files.blockSignals(True)
            self._write_row(row, self._items[row])
            self.tbl_files.blockSignals(False)
            self._update_counters()

    def _on_worker_progress(self, current: int, total: int, label: str) -> None:
        self.progress_bar.setRange(0, max(1, total))
        self.progress_bar.setValue(current)
        self.progress_bar.setFormat(label)

    def _on_worker_finished(self, ok_count: int, err_count: int, cancelled: bool) -> None:
        self.progress_bar.setVisible(False)
        self.btn_stop_extract.setVisible(False)
        self.btn_stop_extract.setEnabled(True)
        self.btn_pick_folder.setEnabled(True)
        self.btn_pick_files.setEnabled(True)
        self._update_counters()
        tail = " (đã dừng theo yêu cầu)" if cancelled else ""
        self.lbl_status.setText(
            f"Hoàn tất đề xuất tên: {ok_count} thành công, {err_count} cảnh báo/lỗi{tail}."
        )

    # ------------------------------------------------------------------
    # Standalone PDF preview
    # ------------------------------------------------------------------
    def _preview_row(self, row: int) -> None:
        if not (0 <= row < len(self._items)):
            return
        if row == self._preview_row_idx and self._preview_pixmap is not None:
            return
        self._preview_row_idx = row
        self._preview_page = 1
        item = self._items[row]
        self._preview_page_count = max(1, int(item.page_count or 1))
        self._render_preview_page(item.file_path, 1)

    def _render_preview_page(self, file_path: Path, page_no: int) -> None:
        if not _is_file_safe(file_path):
            self.lbl_pv_img.setPixmap(QPixmap())
            self.lbl_pv_img.setText(f"Không tìm thấy tệp:\n{file_path}")
            return
        self.lbl_pv_page.setText(f"Trang {page_no} / {self._preview_page_count}")

        def _work() -> tuple[bytes | None, int, str | None]:
            try:
                eng = self.doc_service.pdf_engine
                info = eng.inspect_document(file_path)
                total_p = max(1, int(info.page_count or 1))
                eff_p = max(1, min(page_no, total_p))
                png = eng.render_page_image(file_path, page_number=eff_p, dpi=130)
                return png, total_p, None
            except Exception as exc:
                return None, 1, str(exc)

        def _done(payload: tuple[bytes | None, int, str | None]) -> None:
            png, total_p, err = payload
            self._preview_page_count = total_p
            self.lbl_pv_page.setText(f"Trang {min(page_no, total_p)} / {total_p}")
            self.btn_pv_prev.setEnabled(page_no > 1)
            self.btn_pv_next.setEnabled(page_no < total_p)
            if err or not png:
                self.lbl_pv_img.setPixmap(QPixmap())
                self.lbl_pv_img.setText(f"Không hiển thị được trang PDF:\n{err or ''}")
                return
            img = QImage.fromData(png)
            if img.isNull():
                return
            pm = QPixmap.fromImage(img)
            self._preview_pixmap = pm
            target_w = max(260, self.pv_scroll.viewport().width() - 24)
            self.lbl_pv_img.setPixmap(
                pm.scaledToWidth(target_w, Qt.TransformationMode.SmoothTransformation)
            )

        self._preview_slot.submit(_work, _done)

    def _pv_prev_page(self) -> None:
        if 0 <= self._preview_row_idx < len(self._items) and self._preview_page > 1:
            self._preview_page -= 1
            self._render_preview_page(self._items[self._preview_row_idx].file_path, self._preview_page)

    def _pv_next_page(self) -> None:
        if (
            0 <= self._preview_row_idx < len(self._items)
            and self._preview_page < self._preview_page_count
        ):
            self._preview_page += 1
            self._render_preview_page(self._items[self._preview_row_idx].file_path, self._preview_page)

    def _pv_open_external(self) -> None:
        if 0 <= self._preview_row_idx < len(self._items):
            self.doc_service.open_pdf_external(self._items[self._preview_row_idx].file_path)

    # ------------------------------------------------------------------
    # Rename execution & Undo
    # ------------------------------------------------------------------
    def execute_selected_renames(
        self, *, silent: bool = False, confirm: bool | None = None
    ) -> tuple[int, int, list[str]]:
        actionable = [it for it in self._items if it.selected and it.will_change]
        if not actionable:
            if not silent:
                QMessageBox.information(
                    self,
                    "Chưa có tệp cần đổi tên",
                    "Hãy tích chọn ít nhất 1 tệp có tên đích khác tên gốc (hoặc bấm Trích xuất & Đề xuất tên trước).",
                )
            return 0, 0, []

        need_confirm = (not silent) if confirm is None else bool(confirm)
        if need_confirm:
            samples = "\n".join(
                f"  • {it.file_path.name}\n      → {it.proposed_name}" for it in actionable[:5]
            )
            more = f"\n  … và {len(actionable) - 5} tệp khác" if len(actionable) > 5 else ""
            reply = QMessageBox.question(
                self,
                "Xác nhận đổi tên tệp",
                f"Bạn sắp ĐỔI TÊN TRỰC TIẾP {len(actionable)} tệp PDF:\n\n{samples}{more}\n\n"
                "Có thể bấm '↶ Hoàn tác lần vừa đổi' ngay sau khi thực hiện. Tiếp tục?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return 0, 0, []

        self._preview_slot.cancel_pending()
        self._wait_preview_idle()
        renamed_pairs, skipped, errors = self.service.execute_renames(
            actionable, suppress_cb=self._suppress_cb
        )
        if renamed_pairs:
            self._last_renamed_batch = list(renamed_pairs)
            self.files_renamed.emit()
        self._populate_table()

        if not silent:
            msg = f"Đã đổi tên thành công {len(renamed_pairs)} tệp (bỏ qua: {skipped}, lỗi: {len(errors)})."
            if errors:
                QMessageBox.warning(self, "Hoàn tất (có cảnh báo)", msg + "\n\n" + "\n".join(errors[:8]))
            else:
                QMessageBox.information(self, "Hoàn tất đổi tên", msg)
        return len(renamed_pairs), skipped, errors

    def _wait_preview_idle(self, timeout_s: float = 1.0) -> None:
        import time as _time
        from PySide6.QtWidgets import QApplication

        deadline = _time.monotonic() + timeout_s
        while self._preview_slot.is_loading() and _time.monotonic() < deadline:
            QApplication.processEvents()
            _time.sleep(0.015)

    def undo_last_batch(self, *, silent: bool = False) -> tuple[int, list[str]]:
        if not self._last_renamed_batch:
            return 0, []
        self._preview_slot.cancel_pending()
        self._wait_preview_idle()
        restored, errors = self.service.undo_renames(
            self._last_renamed_batch, suppress_cb=self._suppress_cb
        )
        # Update displayed paths in-place for items restored
        by_new = {str(new_p).lower(): old_p for old_p, new_p, _ in self._last_renamed_batch}
        for item in self._items:
            old_p = by_new.get(str(item.file_path).lower())
            if old_p is not None and _is_file_safe(old_p):
                item.file_path = old_p
                item.proposed_name = old_p.name
        self._last_renamed_batch.clear()
        if restored > 0:
            self.files_renamed.emit()
        self._populate_table()
        if not silent:
            msg = f"Đã khôi phục tên gốc cho {restored} tệp."
            if errors:
                QMessageBox.warning(self, "Hoàn tác (có cảnh báo)", msg + "\n\n" + "\n".join(errors[:8]))
            else:
                QMessageBox.information(self, "Đã hoàn tác", msg)
        return restored, errors

    def closeEvent(self, event) -> None:  # type: ignore[override]
        if self._worker is not None and self._worker.isRunning():
            self._worker.request_stop()
            self._worker.wait(3000)
        self._preview_slot.shutdown()
        super().closeEvent(event)
