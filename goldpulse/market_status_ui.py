"""Compact always-on-top panel showing open/closed status for covered markets."""

from __future__ import annotations

import logging
from datetime import datetime

from PySide6.QtCore import QEvent, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from . import theme
from .global_markets import MarketStatus, list_markets, market_statuses
from .market import BEIJING_TZ, now_beijing

log = logging.getLogger(__name__)

MARKET_SHORT_NAMES = {
    "sge": "SGE 上海",
    "comex": "COMEX 纽约",
    "ose": "OSE 大阪",
    "mcx": "MCX 印度",
}

_PANEL_WIDTH = 316
_STATUS_TEXT = {"open": "开市", "closed": "休市", "unknown": "未覆盖"}
_STATUS_COLORS = {
    "open": ("#45D5A1", "rgba(69, 213, 161, 0.16)"),
    "closed": ("#A7B1AC", "rgba(255, 255, 255, 0.06)"),
    "unknown": ("#7C8883", "rgba(255, 255, 255, 0.04)"),
}


class MarketStatusPanel(QWidget):
    """Read-only floating panel; all times shown to the user are Beijing time."""

    REFRESH_MS = 30_000

    def __init__(
        self,
        parent: QWidget | None,
        market_ids: list[str] | tuple[str, ...] | None = None,
        *,
        always_on_top: bool = False,
    ) -> None:
        flags = (
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        if always_on_top:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        super().__init__(parent, flags)
        self._always_on_top = bool(always_on_top)
        self._selected: list[str] = []
        self._statuses: dict[str, MarketStatus] = {}
        self.status_labels: dict[str, QLabel] = {}
        self.detail_labels: dict[str, QLabel] = {}
        self.name_labels: dict[str, QLabel] = {}
        self._rows: dict[str, QWidget] = {}

        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setFixedWidth(_PANEL_WIDTH)

        self._root = QVBoxLayout(self)
        self._root.setContentsMargins(14, 11, 14, 12)
        self._root.setSpacing(0)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(6)
        self.title_label = self._make_label("全球黄金市场", 12.0, theme.TEXT, bold=True)
        self.timezone_label = self._make_label("北京时间", 8.5, theme.TEXT_MUTED)
        self.timezone_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        header.addWidget(self.title_label)
        header.addStretch(1)
        header.addWidget(self.timezone_label)
        self._root.addLayout(header)

        self.subtitle_label = self._make_label(
            "仅覆盖已接入市场 · SGE / COMEX / OSE / MCX",
            8.8,
            theme.TEXT_SOFT,
        )
        self._root.addSpacing(2)
        self._root.addWidget(self.subtitle_label)

        self.coverage_label = self._make_label(
            "数据 2026–2027 · 未覆盖市场不显示", 8.5, theme.TEXT_MUTED
        )
        self._root.addSpacing(1)
        self._root.addWidget(self.coverage_label)

        separator = QFrame(self)
        separator.setFrameShape(QFrame.Shape.HLine)
        separator.setFixedHeight(1)
        separator.setStyleSheet("background: rgba(255, 255, 255, 0.08); border: none;")
        self._root.addSpacing(6)
        self._root.addWidget(separator)
        self._root.addSpacing(3)

        infos = list_markets()
        self._market_order = [str(item.get("id") or "") for item in infos]
        for item in infos:
            market_id = str(item.get("id") or "")
            if not market_id:
                continue
            name = MARKET_SHORT_NAMES.get(market_id, str(item.get("name") or market_id))
            row = QWidget(self)
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(6)
            name_label = self._make_label(name, 9.2, theme.TEXT_SOFT)
            name_label.setFixedWidth(78)
            status_label = self._make_label("—", 8.8, theme.TEXT_MUTED, bold=True)
            status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            status_label.setFixedSize(44, 20)
            detail_label = self._make_label("", 8.8, theme.TEXT_MUTED)
            detail_label.setAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            row_layout.addWidget(name_label, 0, Qt.AlignmentFlag.AlignVCenter)
            row_layout.addWidget(status_label, 0, Qt.AlignmentFlag.AlignVCenter)
            row_layout.addWidget(detail_label, 1, Qt.AlignmentFlag.AlignVCenter)
            row.setFixedHeight(22)
            row.hide()
            self._root.addWidget(row)
            self._rows[market_id] = row
            self.name_labels[market_id] = name_label
            self.status_labels[market_id] = status_label
            self.detail_labels[market_id] = detail_label

        self.placeholder_label = self._make_label(
            "未选择市场，请在设置中心勾选要显示的市场。",
            8.8,
            theme.TEXT_MUTED,
        )
        self.placeholder_label.setWordWrap(True)
        self.placeholder_label.hide()
        self._root.addWidget(self.placeholder_label)
        self._update_height()

        self._refresh_timer = QTimer(self)
        self._refresh_timer.setInterval(self.REFRESH_MS)
        self._refresh_timer.timeout.connect(self.refresh)
        if parent is not None:
            parent.installEventFilter(self)
        self.set_markets(market_ids or [])
        self._update_coverage_text()

    @staticmethod
    def _make_label(
        text: str, px: float, color: str, *, bold: bool = False
    ) -> QLabel:
        label = QLabel(text)
        weight = (
            theme.QFont.Weight.DemiBold if bold else theme.QFont.Weight.Medium
        )
        label.setFont(theme.ui_font(px, weight))
        label.setStyleSheet(f"color: {color}; background: transparent;")
        label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        return label

    def _update_coverage_text(self) -> None:
        try:
            infos = list_markets()
            starts = [str(item.get("coverage", [""])[0]) for item in infos]
            ends = [str(item.get("coverage", ["", ""])[1]) for item in infos]
            start = min(starts) if all(starts) else ""
            end = max(ends) if all(ends) else ""
            if start and end:
                self.coverage_label.setText(
                    f"数据 {start[:4]}–{end[:4]} · 未覆盖市场不显示"
                )
        except Exception:  # noqa: BLE001
            log.exception("更新市场覆盖年份文本失败")

    def selected_markets(self) -> list[str]:
        return list(self._selected)

    def set_markets(self, market_ids: list[str] | tuple[str, ...]) -> None:
        requested = {str(market_id) for market_id in (market_ids or [])}
        self._selected = [
            market_id for market_id in self._market_order if market_id in requested
        ]
        for market_id, row in self._rows.items():
            row.setVisible(market_id in self._selected)
        self.placeholder_label.setVisible(not self._selected)
        self._update_height()
        self.refresh()

    def _update_height(self) -> None:
        self._root.activate()
        self.setFixedHeight(max(40, self._root.sizeHint().height()))
        if self.isVisible():
            QTimer.singleShot(0, self.reposition_to_parent)

    def refresh(self) -> None:
        try:
            statuses = market_statuses()
        except Exception as exc:  # noqa: BLE001
            log.warning("读取全球市场开闭市状态失败: %s", exc)
            statuses = []
        self._statuses = {status.market_id: status for status in statuses}
        for market_id in self._selected:
            status = self._statuses.get(market_id)
            if status is None:
                self._set_row(market_id, "unknown", "读取失败", "无法读取市场日历状态")
            else:
                self._apply_status(status)

    def _apply_status(self, status: MarketStatus) -> None:
        kind = status.status if status.status in _STATUS_TEXT else "unknown"
        if kind == "open":
            detail = (
                f"至 {self._format_next(status.next_change)}"
                if status.next_change is not None
                else "交易中"
            )
        elif kind == "closed":
            detail = (
                f"下次 {self._format_next(status.next_change)}"
                if status.next_change is not None
                else "下次未知"
            )
        else:
            detail = "超出数据覆盖"
        tooltip_parts = [
            f"{self.name_labels.get(status.market_id, status.name).text()} · {_STATUS_TEXT[kind]}",
            f"本地时间：{status.local_datetime:%Y-%m-%d %H:%M}（{status.timezone_name}）",
        ]
        if status.session_label:
            tooltip_parts.append(f"当前时段：{status.session_label}")
        if status.holiday_name:
            tooltip_parts.append(f"节假日：{status.holiday_name}")
        if status.next_change is not None:
            tooltip_parts.append(
                "下一变化："
                + status.next_change.astimezone(BEIJING_TZ).strftime(
                    "%Y-%m-%d %H:%M"
                )
                + "（北京时间）"
            )
        if not status.covered:
            tooltip_parts.append("日期超出该市场数据覆盖范围")
        self._set_row(status.market_id, kind, detail, "\n".join(tooltip_parts))

    def _set_row(
        self, market_id: str, kind: str, detail: str, tooltip: str
    ) -> None:
        status_label = self.status_labels.get(market_id)
        detail_label = self.detail_labels.get(market_id)
        row = self._rows.get(market_id)
        if status_label is None or detail_label is None or row is None:
            return
        color, background = _STATUS_COLORS.get(kind, _STATUS_COLORS["unknown"])
        status_label.setText(_STATUS_TEXT.get(kind, "未知"))
        status_label.setStyleSheet(
            f"color: {color}; background: {background};"
            "border-radius: 6px; padding: 1px 4px;"
        )
        detail_label.setText(detail)
        tooltip_text = tooltip
        row.setToolTip(tooltip_text)
        status_label.setToolTip(tooltip_text)
        detail_label.setToolTip(tooltip_text)

    @staticmethod
    def _format_next(value: datetime | None) -> str:
        if value is None:
            return "—"
        local = value.astimezone(BEIJING_TZ)
        today = now_beijing().date()
        if local.date() == today:
            return local.strftime("%H:%M")
        if local.year == today.year:
            return local.strftime("%m-%d %H:%M")
        return local.strftime("%Y-%m-%d %H:%M")

    def set_always_on_top(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if enabled == self._always_on_top:
            return
        was_visible = self.isVisible()
        self._always_on_top = enabled
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, enabled)
        if was_visible:
            self.show()
            self.reposition_to_parent()

    def reposition_to_parent(self) -> None:
        parent = self.parentWidget()
        if parent is None or not parent.isVisible():
            return
        screen = QApplication.screenAt(parent.geometry().center())
        if screen is None:
            screen = QApplication.primaryScreen()
        if screen is None:
            return
        available = screen.availableGeometry()
        width = self.width()
        height = self.height()
        x = parent.geometry().center().x() - width // 2
        y = parent.geometry().bottom() + 2
        if y + height > available.bottom():
            y = parent.geometry().top() - height - 2
        x = max(available.left() + 4, min(x, available.right() - width - 4))
        y = max(available.top() + 4, min(y, available.bottom() - height - 4))
        self.move(x, y)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        if (
            watched is self.parentWidget()
            and event.type()
            in (
                QEvent.Type.Move,
                QEvent.Type.Resize,
                QEvent.Type.Show,
            )
            and self.isVisible()
        ):
            self.reposition_to_parent()
        return super().eventFilter(watched, event)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self.refresh()
        self.reposition_to_parent()
        self._refresh_timer.start()

    def hideEvent(self, event) -> None:  # noqa: N802
        self._refresh_timer.stop()
        super().hideEvent(event)

    def shutdown(self) -> None:
        self._refresh_timer.stop()
        self.hide()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.setPen(QPen(QColor(231, 191, 107, 52), 1.0))
        painter.setBrush(QColor(18, 23, 21, 240))
        painter.drawRoundedRect(rect, 14.0, 14.0)
        painter.end()
