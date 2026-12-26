"""Compact market-status row embedded in the GoldPulse card."""

from __future__ import annotations

import logging

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QHBoxLayout, QLabel, QWidget

from . import theme
from .global_markets import MarketStatus, list_markets, market_statuses
from .market import BEIJING_TZ

log = logging.getLogger(__name__)

MARKET_SHORT_NAMES = {
    "sge": "SGE 上海",
    "comex": "COMEX 纽约",
    "ose": "OSE 大阪",
    "mcx": "MCX 印度",
}

_CHIP_COLORS = {
    "open": ("#45D5A1", "rgba(69, 213, 161, 0.16)"),
    "closed": ("#A7B1AC", "rgba(255, 255, 255, 0.07)"),
    "unknown": ("#7C8883", "rgba(255, 255, 255, 0.04)"),
}
_STATUS_SHORT = {"open": "开", "closed": "休", "unknown": "未覆盖"}


class MarketStatusStrip(QWidget):
    """One-line inline status strip; all visible refresh data is Beijing time."""

    HEIGHT = 22
    COMPACT_HEIGHT = 16
    REFRESH_MS = 30_000

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._scale = 1.0
        self._compact = False
        self._selected: list[str] = []
        self._statuses: dict[str, MarketStatus] = {}
        self.chips: dict[str, QLabel] = {}

        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(5)
        self.title_label = self._make_label("全球市场", 8.6, theme.GOLD, bold=True)
        self.caption_label = self._make_label(
            "仅覆盖已接入市场", 8.0, theme.TEXT_FAINT
        )
        layout.addWidget(self.title_label)
        self._layout = layout

        infos = list_markets()
        self._market_order = [str(item.get("id") or "") for item in infos]
        for item in infos:
            market_id = str(item.get("id") or "")
            if not market_id:
                continue
            chip = self._make_label(
                MARKET_SHORT_NAMES.get(market_id, market_id), 8.4, theme.TEXT_SOFT
            )
            chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
            chip.hide()
            self.chips[market_id] = chip
            layout.addWidget(chip, 0, Qt.AlignmentFlag.AlignVCenter)
        self.placeholder_label = self._make_label(
            "未选择市场", 8.4, theme.TEXT_MUTED
        )
        self.placeholder_label.hide()
        layout.addWidget(self.placeholder_label)
        layout.addStretch(1)
        layout.addWidget(self.caption_label)

        self._refresh_timer = QTimer(self)
        self._refresh_timer.setInterval(self.REFRESH_MS)
        self._refresh_timer.timeout.connect(self.refresh)
        self._apply_metrics()
        self.set_markets([])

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

    def set_ui_scale(self, scale: float) -> None:
        self._scale = float(scale)
        self._apply_metrics()

    def set_compact(self, compact: bool) -> None:
        compact = bool(compact)
        if compact == self._compact:
            return
        self._compact = compact
        self._apply_metrics()

    def _apply_metrics(self) -> None:
        scale = self._scale
        compact = self._compact
        self.setFixedHeight(
            max(
                1,
                int(
                    round(
                        (self.COMPACT_HEIGHT if compact else self.HEIGHT) * scale
                    )
                ),
            )
        )
        self._layout.setSpacing(4 if compact else 5)
        self.title_label.setFont(
            theme.ui_font((7.5 if compact else 8.6) * scale, theme.QFont.Weight.DemiBold)
        )
        self.caption_label.setFont(
            theme.ui_font((7.0 if compact else 8.0) * scale, theme.QFont.Weight.Medium)
        )
        self.placeholder_label.setFont(
            theme.ui_font((7.6 if compact else 8.4) * scale, theme.QFont.Weight.Medium)
        )
        chip_margin = 2 if compact else 4
        chip_height = max(1, int(round((14 if compact else 18) * scale)))
        for chip in self.chips.values():
            chip.setFont(
                theme.ui_font(
                    (7.6 if compact else 8.4) * scale,
                    theme.QFont.Weight.Medium,
                )
            )
            chip.setContentsMargins(chip_margin, 0, chip_margin, 0)
            chip.setFixedHeight(chip_height)

    def selected_markets(self) -> list[str]:
        return list(self._selected)

    def set_markets(self, market_ids: list[str] | tuple[str, ...]) -> None:
        requested = {str(market_id) for market_id in (market_ids or [])}
        self._selected = [
            market_id for market_id in self._market_order if market_id in requested
        ]
        for market_id, chip in self.chips.items():
            chip.setVisible(market_id in self._selected)
        self.placeholder_label.setVisible(not self._selected)
        self.refresh()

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
                self._set_chip(
                    market_id, "unknown", "无法读取市场日历状态",
                    MARKET_SHORT_NAMES.get(market_id, market_id),
                )
            else:
                self._apply_status(status)

    def _apply_status(self, status: MarketStatus) -> None:
        kind = status.status if status.status in _STATUS_SHORT else "unknown"
        name = MARKET_SHORT_NAMES.get(status.market_id, status.name)
        tooltip = [
            f"{name} · {'开市' if kind == 'open' else '休市' if kind == 'closed' else '未覆盖'}",
            f"本地时间：{status.local_datetime:%Y-%m-%d %H:%M}（{status.timezone_name}）",
        ]
        if status.session_label:
            tooltip.append(f"当前时段：{status.session_label}")
        if status.holiday_name:
            tooltip.append(f"节假日：{status.holiday_name}")
        if status.next_change is not None:
            direction = "下一休市" if kind == "open" else "下一开市"
            tooltip.append(
                f"{direction}："
                + status.next_change.astimezone(BEIJING_TZ).strftime(
                    "%Y-%m-%d %H:%M"
                )
                + "（北京时间）"
            )
        if not status.covered:
            tooltip.append("日期超出该市场数据覆盖范围")
        self._set_chip(status.market_id, kind, "\n".join(tooltip), name)

    def _set_chip(self, market_id: str, kind: str, tooltip: str, name: str) -> None:
        chip = self.chips.get(market_id)
        if chip is None:
            return
        color, background = _CHIP_COLORS.get(kind, _CHIP_COLORS["unknown"])
        chip.setText(f"{name.split(' ')[0]} {_STATUS_SHORT.get(kind, '未覆盖')}")
        chip.setStyleSheet(
            f"color: {color}; background: {background}; border-radius: 6px;"
        )
        chip.setToolTip(tooltip)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self.refresh()
        self._refresh_timer.start()

    def hideEvent(self, event) -> None:  # noqa: N802
        self._refresh_timer.stop()
        super().hideEvent(event)
