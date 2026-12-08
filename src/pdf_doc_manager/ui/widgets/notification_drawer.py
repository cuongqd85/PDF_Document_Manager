"""In-app 'Trung tâm Thông báo theo Dự án' collapsible drawer grouped strictly by Project / Folder."""

from __future__ import annotations

from collections import OrderedDict

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from pdf_doc_manager.application.notification_service import ProjectNotificationItem
from pdf_doc_manager.domain.models import format_scan_timestamp


class ProjectNotificationCenterDrawer(QFrame):
    """Collapsible right-side panel grouping notifications strictly by Project / Folder."""

    notification_selected = Signal(object)  # ProjectNotificationItem
    mark_all_read_requested = Signal()
    scan_sla_requested = Signal()
    close_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("ProjectNotificationDrawer")
        self.setFixedWidth(360)
        self.setStyleSheet(
            "QFrame#ProjectNotificationDrawer {"
            "  background-color: #FFFFFF; border-left: 2px solid #CBD5E1;"
            "}"
        )
        self._items: list[ProjectNotificationItem] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(8)

        # Header
        hdr = QHBoxLayout()
        lbl_title = QLabel("🔔 Trung tâm Thông báo theo Dự án")
        lbl_title.setStyleSheet("font-size: 10.5pt; font-weight: 700; color: #1B3A5C;")
        self.btn_close = QPushButton("✕")
        self.btn_close.setFixedWidth(28)
        self.btn_close.setToolTip("Đóng bảng thông báo")
        hdr.addWidget(lbl_title, 1)
        hdr.addWidget(self.btn_close)
        root.addLayout(hdr)

        # Action bar
        act_row = QHBoxLayout()
        self.btn_scan_sla = QPushButton("Quét hạn SLA")
        self.btn_scan_sla.setToolTip("Kiểm tra văn bản quá hạn / sắp đến hạn theo từng dự án")
        self.btn_mark_all_read = QPushButton("Đánh dấu đã đọc hết")
        act_row.addWidget(self.btn_scan_sla)
        act_row.addStretch(1)
        act_row.addWidget(self.btn_mark_all_read)
        root.addLayout(act_row)

        self.lbl_empty = QLabel(
            "Chưa có thông báo mới.\n"
            "Mọi thông báo văn bản mới, Hỏa tốc và quá hạn SLA sẽ được nhóm riêng theo từng Dự án / Thư mục."
        )
        self.lbl_empty.setWordWrap(True)
        self.lbl_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_empty.setStyleSheet("color: #64748B; padding: 18px 8px;")
        root.addWidget(self.lbl_empty)

        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setIndentation(14)
        self.tree.setWordWrap(True)
        self.tree.setStyleSheet(
            "QTreeWidget { border: 1px solid #E2E8F0; border-radius: 6px; background: #F8FAFC; }"
            "QTreeWidget::item { padding: 5px 4px; }"
        )
        root.addWidget(self.tree, 1)

        lbl_hint = QLabel("💡 Bấm vào một thông báo dự án để lọc ngay sang dự án & văn bản liên quan.")
        lbl_hint.setWordWrap(True)
        lbl_hint.setStyleSheet("color: #475569; font-size: 8.5pt;")
        root.addWidget(lbl_hint)

        self.btn_close.clicked.connect(self.close_requested.emit)
        self.btn_mark_all_read.clicked.connect(self.mark_all_read_requested.emit)
        self.btn_scan_sla.clicked.connect(self.scan_sla_requested.emit)
        self.tree.itemClicked.connect(self._on_item_clicked)

        self._render()

    def set_notifications(self, items: list[ProjectNotificationItem]) -> None:
        self._items = list(items)
        self._render()

    def add_notifications(self, items: list[ProjectNotificationItem]) -> None:
        if not items:
            return
        self._items = list(items) + self._items[:99]
        self._render()

    def get_notifications(self) -> list[ProjectNotificationItem]:
        return list(self._items)

    def get_grouped_notifications(self) -> dict[int | None, list[ProjectNotificationItem]]:
        grouped: OrderedDict[int | None, list[ProjectNotificationItem]] = OrderedDict()
        for it in self._items:
            grouped.setdefault(it.folder_id, []).append(it)
        return dict(grouped)

    def unread_count(self) -> int:
        return sum(1 for it in self._items if not it.is_read)

    def mark_all_read(self) -> None:
        for it in self._items:
            it.is_read = True
        self._render()

    def mark_item_read(self, item: ProjectNotificationItem) -> None:
        item.is_read = True
        self._render()

    def dismiss_document_ids(self, doc_ids: set[int] | list[int]) -> list[int]:
        """Remove handled document IDs from pending new-document alerts in the drawer.

        When every document inside a new-document alert has been handled (renamed/kept),
        the alert is removed from the drawer and its persisted `notification_id` is returned
        so the caller can mark it read in SQLite as well.
        """
        handled = {int(d) for d in (doc_ids or ()) if d is not None}
        if not handled:
            return []
        persisted_to_mark_read: list[int] = []
        kept: list[ProjectNotificationItem] = []
        changed = False
        for it in self._items:
            if not it.document_ids:
                kept.append(it)
                continue
            orig_ids = [int(x) for x in it.document_ids]
            remaining = [x for x in orig_ids if x not in handled]
            if len(remaining) == len(orig_ids):
                kept.append(it)
                continue
            changed = True
            if not remaining and it.overdue_count == 0 and it.due_soon_count == 0:
                it.is_read = True
                if it.notification_id is not None:
                    persisted_to_mark_read.append(int(it.notification_id))
                continue
            it.document_ids = remaining
            if it.new_docs_count > 0:
                it.new_docs_count = max(0, len(remaining))
            if getattr(it, "doc_previews", None) and len(it.doc_previews) == len(orig_ids):
                it.doc_previews = [
                    p for d_id, p in zip(orig_ids, it.doc_previews) if d_id not in handled
                ]
            if not remaining:
                it.is_read = True
                if it.notification_id is not None:
                    persisted_to_mark_read.append(int(it.notification_id))
            kept.append(it)
        if changed:
            self._items = kept
            self._render()
        return persisted_to_mark_read

    def _render(self) -> None:
        self.tree.clear()
        if not self._items:
            self.lbl_empty.setVisible(True)
            self.tree.setVisible(False)
            return

        self.lbl_empty.setVisible(False)
        self.tree.setVisible(True)

        grouped = self.get_grouped_notifications()
        bold_font = QFont()
        bold_font.setBold(True)

        for _folder_id, proj_items in grouped.items():
            sample = proj_items[0]
            unread_in_proj = sum(1 for x in proj_items if not x.is_read)
            header_suffix = f" ({unread_in_proj} chưa đọc)" if unread_in_proj > 0 else f" ({len(proj_items)})"
            group_node = QTreeWidgetItem([f"📁 {sample.project_tag}{header_suffix}"])
            group_node.setFont(0, bold_font)
            group_node.setBackground(0, QBrush(QColor("#E2E8F0")))
            group_node.setForeground(0, QBrush(QColor("#1B3A5C")))
            group_node.setFlags(Qt.ItemFlag.ItemIsEnabled)
            self.tree.addTopLevelItem(group_node)

            for it in proj_items:
                ts_short = format_scan_timestamp(it.created_at, fallback="")
                dot = "● " if not it.is_read else "○ "
                head = it.format_toast_message().split("\n", 1)[0]
                previews = list(getattr(it, "doc_previews", []) or [])
                preview_txt = ""
                if previews:
                    shown = previews[:3]
                    preview_txt = "\n" + "\n".join(
                        "   " + ln.replace("\n", "\n   ") for ln in shown
                    )
                    rest = max(0, len(it.document_ids) - len(shown))
                    if rest:
                        preview_txt += f"\n   … và {rest} văn bản khác"
                label = f"{dot}{head}{preview_txt}\n   {ts_short}"
                child = QTreeWidgetItem([label])
                if previews:
                    child.setToolTip(0, "\n".join(previews))
                child.setData(0, Qt.ItemDataRole.UserRole, it)
                if not it.is_read:
                    child.setFont(0, bold_font)
                    if it.urgent_count > 0 or it.overdue_count > 0:
                        child.setBackground(0, QBrush(QColor("#FEF2F2")))
                        child.setForeground(0, QBrush(QColor("#991B1B")))
                    else:
                        child.setBackground(0, QBrush(QColor("#EFF6FF")))
                        child.setForeground(0, QBrush(QColor("#1E3A8A")))
                else:
                    child.setForeground(0, QBrush(QColor("#475569")))
                group_node.addChild(child)
            group_node.setExpanded(True)

    def _on_item_clicked(self, tree_item: QTreeWidgetItem, _col: int) -> None:
        payload = tree_item.data(0, Qt.ItemDataRole.UserRole)
        if isinstance(payload, ProjectNotificationItem):
            self.notification_selected.emit(payload)
