"""Read-only internal PDF viewer backed by IPdfEngine with background QThreadPool rendering and 15-page LRU cache."""

from __future__ import annotations

from collections import OrderedDict
import threading

from PySide6.QtCore import QRectF, QRunnable, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from pdf_doc_manager.application.document_service import DocumentService
from pdf_doc_manager.domain.enums import TextSource
from pdf_doc_manager.domain.models import BoundingBox
from pdf_doc_manager.ui.workers.async_runner import UiTaskSlot, get_ui_thread_pool

MAX_PDF_PAGE_CACHE_SIZE = 15

CacheKey = tuple[int, str, int, int]


class LruPdfPageImageCache:
    """Thread-safe LRU cache holding the 15 most recently rendered PDF page QImages."""

    def __init__(self, max_pages: int = MAX_PDF_PAGE_CACHE_SIZE) -> None:
        self.max_pages = max(1, int(max_pages))
        self._lock = threading.Lock()
        self._entries: OrderedDict[CacheKey, QImage] = OrderedDict()

    def get(self, key: CacheKey) -> QImage | None:
        with self._lock:
            img = self._entries.get(key)
            if img is None:
                return None
            self._entries.move_to_end(key)
            return img

    def put(self, key: CacheKey, image: QImage) -> None:
        if image.isNull():
            return
        with self._lock:
            self._entries[key] = image
            self._entries.move_to_end(key)
            while len(self._entries) > self.max_pages:
                self._entries.popitem(last=False)

    def contains(self, key: CacheKey) -> bool:
        with self._lock:
            return key in self._entries

    def size(self) -> int:
        with self._lock:
            return len(self._entries)

    def __len__(self) -> int:
        return self.size()

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


class _PrefetchPageRunnable(QRunnable):
    """Fire-and-forget background QRunnable warming up the 15-page PDF image cache."""

    def __init__(
        self,
        doc_service: DocumentService,
        cache: LruPdfPageImageCache,
        key: CacheKey,
    ) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._doc_service = doc_service
        self._cache = cache
        self._key = key

    def run(self) -> None:
        if self._cache.contains(self._key):
            return
        doc_id, _, page_no, dpi = self._key
        try:
            png_bytes, err = self._doc_service.render_pdf_page(doc_id, page_no, dpi=dpi)
            if err or not png_bytes:
                return
            img = QImage.fromData(png_bytes, "PNG")
            if not img.isNull():
                self._cache.put(self._key, img)
        except Exception:
            return


class PdfViewerWidget(QWidget):
    """Read-only PDF page viewer supporting async QThreadPool render, 15-page LRU cache, zoom, and OS launch."""

    DEFAULT_RENDER_DPI = 150

    def __init__(
        self,
        doc_service: DocumentService,
        parent: QWidget | None = None,
        *,
        page_cache: LruPdfPageImageCache | None = None,
    ) -> None:
        super().__init__(parent)
        self.doc_service = doc_service
        self.page_cache = page_cache or LruPdfPageImageCache(MAX_PDF_PAGE_CACHE_SIZE)
        self._render_slot = UiTaskSlot(self)
        self._doc_id: int | None = None
        self._file_path: str = ""
        self._page_count: int = 0
        self._current_page: int = 1
        self._zoom: float = 1.0
        self._fit_mode: str = "FIT_WIDTH"
        self._last_pixmap: QPixmap | None = None
        self._highlight_bbox: BoundingBox | None = None
        self._highlight_page: int | None = None
        self._highlight_source: TextSource | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        # Toolbar
        toolbar = QHBoxLayout()
        toolbar.setSpacing(4)
        self.btn_prev = QPushButton("◀")
        self.btn_prev.setFixedWidth(30)
        self.btn_prev.setToolTip("Trang trước")
        self.btn_next = QPushButton("▶")
        self.btn_next.setFixedWidth(30)
        self.btn_next.setToolTip("Trang sau")
        self.spin_page = QSpinBox()
        self.spin_page.setMinimum(1)
        self.spin_page.setMaximum(1)
        self.lbl_total_pages = QLabel("/ 0")

        self.btn_zoom_out = QPushButton("−")
        self.btn_zoom_out.setFixedWidth(28)
        self.btn_zoom_out.setToolTip("Thu nhỏ")
        self.btn_zoom_in = QPushButton("+")
        self.btn_zoom_in.setFixedWidth(28)
        self.btn_zoom_in.setToolTip("Phóng to")
        self.btn_fit_width = QPushButton("Vừa rộng")
        self.btn_fit_page = QPushButton("Vừa trang")
        self.btn_open_external = QPushButton("Mở ngoài")
        self.btn_open_external.setToolTip("Mở file PDF bằng ứng dụng mặc định trên Windows")

        compact_btn_qss = "QPushButton { padding: 4px 7px; }"
        for w in (
            self.btn_prev,
            self.btn_next,
            self.btn_zoom_out,
            self.btn_zoom_in,
            self.btn_fit_width,
            self.btn_fit_page,
            self.btn_open_external,
        ):
            w.setStyleSheet(compact_btn_qss)

        for w in (
            self.btn_prev,
            self.spin_page,
            self.lbl_total_pages,
            self.btn_next,
            self.btn_zoom_out,
            self.btn_zoom_in,
            self.btn_fit_width,
            self.btn_fit_page,
        ):
            toolbar.addWidget(w)
        toolbar.addStretch(1)
        toolbar.addWidget(self.btn_open_external)
        root.addLayout(toolbar)

        # Scrollable canvas
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setStyleSheet("background-color: #E2E8F0; border: 1px solid #CBD5E1;")

        self.lbl_image = QLabel("Chọn một văn bản để xem trước nội dung PDF.")
        self.lbl_image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_image.setWordWrap(True)
        self.lbl_image.setStyleSheet("padding: 16px; color: #334155;")
        self.scroll.setWidget(self.lbl_image)
        root.addWidget(self.scroll, 1)

        # Signals
        self.btn_prev.clicked.connect(self._prev_page)
        self.btn_next.clicked.connect(self._next_page)
        self.spin_page.valueChanged.connect(self._on_spin_changed)
        self.btn_zoom_in.clicked.connect(self._zoom_in)
        self.btn_zoom_out.clicked.connect(self._zoom_out)
        self.btn_fit_width.clicked.connect(self._fit_width)
        self.btn_fit_page.clicked.connect(self._fit_page)
        self.btn_open_external.clicked.connect(self._open_external)

        self._update_controls()

    def is_rendering(self) -> bool:
        return self._render_slot.is_loading()

    def cached_page_count(self) -> int:
        return self.page_cache.size()

    def shutdown_async(self) -> None:
        self._render_slot.shutdown()

    def load_document(
        self,
        document_id: int,
        file_path: str,
        page_count: int,
        *,
        page: int = 1,
    ) -> None:
        self._doc_id = document_id
        self._file_path = file_path
        self._page_count = max(1, page_count)
        self._current_page = max(1, min(page, self._page_count))
        self._highlight_bbox = None
        self._highlight_page = None
        self._highlight_source = None
        self.spin_page.blockSignals(True)
        self.spin_page.setMaximum(self._page_count)
        self.spin_page.setValue(self._current_page)
        self.spin_page.blockSignals(False)
        self.lbl_total_pages.setText(f"/ {self._page_count}")
        self._render_current_page()

    def go_to_page(
        self,
        page_number: int,
        *,
        highlight_bbox: BoundingBox | None = None,
        text_source: TextSource | None = None,
    ) -> None:
        if self._doc_id is None:
            return
        target = max(1, min(page_number, self._page_count))
        self._highlight_bbox = highlight_bbox
        self._highlight_page = target if highlight_bbox is not None else None
        self._highlight_source = text_source
        if target != self._current_page:
            self._current_page = target
            self.spin_page.blockSignals(True)
            self.spin_page.setValue(target)
            self.spin_page.blockSignals(False)
            self._render_current_page()
        elif self._last_pixmap is not None:
            self._apply_pixmap_scale()
        else:
            self._render_current_page()

    def clear_view(self, message: str = "Chưa chọn văn bản.") -> None:
        self._render_slot.cancel_pending()
        self._doc_id = None
        self._file_path = ""
        self._page_count = 0
        self._last_pixmap = None
        self.lbl_image.setPixmap(QPixmap())
        self.lbl_image.setText(message)
        self.lbl_total_pages.setText("/ 0")
        self._update_controls()

    def _prev_page(self) -> None:
        if self._current_page > 1:
            self.go_to_page(self._current_page - 1)

    def _next_page(self) -> None:
        if self._current_page < self._page_count:
            self.go_to_page(self._current_page + 1)

    def _on_spin_changed(self, value: int) -> None:
        self.go_to_page(value)

    def _zoom_in(self) -> None:
        self._fit_mode = "MANUAL"
        self._zoom = min(3.0, self._zoom * 1.2)
        self._apply_pixmap_scale()

    def _zoom_out(self) -> None:
        self._fit_mode = "MANUAL"
        self._zoom = max(0.3, self._zoom / 1.2)
        self._apply_pixmap_scale()

    def _fit_width(self) -> None:
        self._fit_mode = "FIT_WIDTH"
        self._apply_pixmap_scale()

    def _fit_page(self) -> None:
        self._fit_mode = "FIT_PAGE"
        self._apply_pixmap_scale()

    def _open_external(self) -> None:
        if self._file_path:
            ok, msg = self.doc_service.open_pdf_external(self._file_path)
            if not ok:
                self.lbl_image.setText(msg)

    def _update_controls(self) -> None:
        has_doc = self._doc_id is not None and self._page_count > 0
        self.btn_prev.setEnabled(has_doc and self._current_page > 1)
        self.btn_next.setEnabled(has_doc and self._current_page < self._page_count)
        self.spin_page.setEnabled(has_doc)
        self.btn_zoom_in.setEnabled(has_doc)
        self.btn_zoom_out.setEnabled(has_doc)
        self.btn_fit_width.setEnabled(has_doc)
        self.btn_fit_page.setEnabled(has_doc)
        self.btn_open_external.setEnabled(bool(self._file_path))

    def _cache_key(self, doc_id: int, file_path: str, page_no: int) -> CacheKey:
        return (doc_id, file_path, page_no, self.DEFAULT_RENDER_DPI)

    def _schedule_neighbor_prefetch(self, doc_id: int, file_path: str, page_no: int) -> None:
        if self._page_count <= 1:
            return
        candidates: list[int] = []
        if page_no + 1 <= self._page_count:
            candidates.append(page_no + 1)
        if page_no > 1:
            candidates.append(page_no - 1)
        if self._page_count not in candidates and self._page_count != page_no:
            candidates.append(self._page_count)
        pool = get_ui_thread_pool()
        for neighbor in candidates[:2]:
            key = self._cache_key(doc_id, file_path, neighbor)
            if not self.page_cache.contains(key):
                pool.start(_PrefetchPageRunnable(self.doc_service, self.page_cache, key))

    def _render_current_page(self) -> None:
        if self._doc_id is None:
            return
        doc_id = self._doc_id
        file_path = self._file_path
        page_no = self._current_page
        dpi = self.DEFAULT_RENDER_DPI
        key = self._cache_key(doc_id, file_path, page_no)

        cached_img = self.page_cache.get(key)
        if cached_img is not None and not cached_img.isNull():
            self._render_slot.cancel_pending()
            self._last_pixmap = QPixmap.fromImage(cached_img)
            self._apply_pixmap_scale()
            self._update_controls()
            self._schedule_neighbor_prefetch(doc_id, file_path, page_no)
            return

        if self._last_pixmap is None:
            self.lbl_image.setText(f"Đang tải trang {page_no}/{self._page_count}...")
        self._update_controls()

        def _work() -> tuple[QImage | None, str | None]:
            hit = self.page_cache.get(key)
            if hit is not None and not hit.isNull():
                return hit, None
            png_bytes, err = self.doc_service.render_pdf_page(doc_id, page_no, dpi=dpi)
            if err or not png_bytes:
                return None, (err or "Không thể hiển thị trang PDF.")
            img = QImage.fromData(png_bytes, "PNG")
            if img.isNull():
                return None, "Không đọc được dữ liệu ảnh trang PDF."
            self.page_cache.put(key, img)
            return img, None

        def _on_done(payload: tuple[QImage | None, str | None]) -> None:
            if self._doc_id != doc_id or self._current_page != page_no:
                return
            img, err = payload
            if err or img is None or img.isNull():
                self._last_pixmap = None
                self.lbl_image.setPixmap(QPixmap())
                self.lbl_image.setText(err or "Không thể hiển thị trang PDF.")
                self._update_controls()
                return
            self._last_pixmap = QPixmap.fromImage(img)
            self._apply_pixmap_scale()
            self._update_controls()
            self._schedule_neighbor_prefetch(doc_id, file_path, page_no)

        def _on_error(msg: str) -> None:
            if self._doc_id != doc_id or self._current_page != page_no:
                return
            self._last_pixmap = None
            self.lbl_image.setPixmap(QPixmap())
            self.lbl_image.setText(msg or "Không thể hiển thị trang PDF.")
            self._update_controls()

        self._render_slot.submit(_work, _on_done, _on_error)

    def _apply_pixmap_scale(self) -> None:
        if self._last_pixmap is None or self._last_pixmap.isNull():
            return
        vp = self.scroll.viewport().size()
        avail_w = max(200, vp.width() - 24)
        avail_h = max(200, vp.height() - 24)
        if self._fit_mode == "FIT_WIDTH":
            scaled = self._last_pixmap.scaledToWidth(
                avail_w, Qt.TransformationMode.SmoothTransformation
            )
        elif self._fit_mode == "FIT_PAGE":
            scaled = self._last_pixmap.scaled(
                avail_w,
                avail_h,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        else:
            w = max(100, int(self._last_pixmap.width() * self._zoom * 0.55))
            scaled = self._last_pixmap.scaledToWidth(
                w, Qt.TransformationMode.SmoothTransformation
            )

        if (
            self._highlight_bbox is not None
            and self._highlight_page == self._current_page
            and self._highlight_bbox.page_width
            and self._highlight_bbox.page_height
            and self._highlight_bbox.page_width > 0
            and self._highlight_bbox.page_height > 0
        ):
            hb = self._highlight_bbox
            pw = float(hb.page_width)
            ph = float(hb.page_height)
            x0_f = max(0.0, min(1.0, hb.x0 / pw))
            x1_f = max(0.0, min(1.0, hb.x1 / pw))
            if self._highlight_source == TextSource.PDF_TEXT:
                y0_f = max(0.0, min(1.0, 1.0 - (hb.y1 / ph)))
                y1_f = max(0.0, min(1.0, 1.0 - (hb.y0 / ph)))
            else:
                y0_f = max(0.0, min(1.0, hb.y0 / ph))
                y1_f = max(0.0, min(1.0, hb.y1 / ph))

            sw = float(scaled.width())
            sh = float(scaled.height())
            rect = QRectF(
                max(0.0, x0_f * sw - 4.0),
                max(0.0, y0_f * sh - 4.0),
                max(12.0, (x1_f - x0_f) * sw + 8.0),
                max(10.0, (y1_f - y0_f) * sh + 8.0),
            )
            annotated = QPixmap(scaled)
            painter = QPainter(annotated)
            painter.setPen(QPen(QColor("#D93025"), 2.0))
            painter.setBrush(QColor(251, 188, 4, 60))
            painter.drawRect(rect)
            painter.end()
            scaled = annotated

        self.lbl_image.setPixmap(scaled)
