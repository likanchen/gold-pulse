"""Compact market-status strip embedded in the GoldPulse card."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from . import theme
from .global_markets import MarketStatus, list_markets, market_statuses
from .market import BEIJING_TZ

log = logging.getLogger(__name__)

MARKET_SHORT_NAMES = {
    "sge": "SGE 上海",
    "lbma": "LBMA 伦敦",
    "comex": "COMEX 纽约",
    "ose": "OSE 大阪",
    "mcx": "MCX 印度",
    "dgcx": "DGCX 迪拜",
    "hkgx": "HKGX 香港",
}

_CHIP_COLORS = {
    "open": ("#45D5A1", "rgba(69, 213, 161, 0.16)"),
    "closed": ("#A7B1AC", "rgba(255, 255, 255, 0.07)"),
    "benchmark": ("#E7BF6B", "rgba(231, 191, 107, 0.14)"),
    "expired": ("#F08A65", "rgba(240, 138, 101, 0.12)"),
    "unknown": ("#7C8883", "rgba(255, 255, 255, 0.04)"),
}
_STATUS_SHORT = {
    "open": "开",
    "closed": "休",
    "benchmark": "定价",
    "expired": "过期",
    "unknown": "未知",
}
_STATUS_WORD = {
    "open": "开市",
    "closed": "休市",
    "benchmark": "定价日",
    "expired": "数据过期",
    "unknown": "未覆盖",
}


class MarketStatusStrip(QWidget):
    """Two-line inline strip: market chips plus countdown and data coverage."""

    HEIGHT = 30
    COMPACT_HEIGHT = 24
    REFRESH_MS = 30_000

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._scale = 1.0
        self._compact = False
        self._selected: list[str] = []
        self._statuses: dict[str, MarketStatus] = {}
        self._infos: dict[str, dict] = {}
        self.chips: dict[str, QLabel] = {}

        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self._root_layout = root
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        bottom = QHBoxLayout()
        bottom.setContentsMargins(0, 0, 0, 0)
        self._top_layout = top
        self._bottom_layout = bottom

        self.title_label = self._make_label("全球市场", theme.GOLD, bold=True, size=8.6)
        self.title_label.setToolTip(
            "仅覆盖已接入市场：SGE、LBMA、COMEX、OSE、MCX、DGCX、HKGX"
        )
        top.addWidget(self.title_label)
        infos = list_markets()
        self._market_order = [str(item.get("id") or "") for item in infos]
        self._infos = {str(item.get("id") or ""): item for item in infos}
        for market_id in self._market_order:
            if not market_id:
                continue
            chip = self._make_label(
                MARKET_SHORT_NAMES.get(market_id, market_id), size=8.0
            )
            chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
            chip.hide()
            self.chips[market_id] = chip
            top.addWidget(chip, 0, Qt.AlignmentFlag.AlignVCenter)
        self.all_closed_label = self._make_label("全部休市", size=8.2, color=theme.TEXT_SOFT)
        self.all_closed_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.all_closed_label.setToolTip("当前所选市场全部休市")
        self.all_closed_label.hide()
        top.addWidget(self.all_closed_label, 0, Qt.AlignmentFlag.AlignVCenter)
        self.placeholder_label = self._make_label("未选择市场", size=8.2)
        self.placeholder_label.hide()
        top.addWidget(self.placeholder_label)
        top.addStretch(1)

        self.next_label = self._make_label("", size=7.2, color=theme.TEXT_SOFT)
        self.next_label.setToolTip("")
        self.caption_label = self._make_label("", size=7.0, color=theme.TEXT_FAINT)
        self.caption_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        bottom.addWidget(self.next_label)
        bottom.addStretch(1)
        bottom.addWidget(self.caption_label)
        root.addLayout(top)
        root.addSpacing(1)
        root.addLayout(bottom)

        self._refresh_timer = QTimer(self)
        self._refresh_timer.setInterval(self.REFRESH_MS)
        self._refresh_timer.timeout.connect(self.refresh)
        self._apply_metrics()
        self.set_markets([])

    @staticmethod
    def _make_label(
        text: str,
        color: str = theme.TEXT_SOFT,
        *,
        bold: bool = False,
        size: float = 8.4,
    ) -> QLabel:
        label = QLabel(text)
        weight = (
            theme.QFont.Weight.DemiBold if bold else theme.QFont.Weight.Medium
        )
        label.setFont(theme.ui_font(size, weight))
        label.setStyleSheet(f"color: {color}; background: transparent;")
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
        self._top_layout.setSpacing(max(1, int(round((3 if compact else 4) * scale))))
        self._bottom_layout.setSpacing(max(1, int(round(4 * scale))))
        title_px = (7.4 if compact else 8.4) * scale
        chip_px = (6.9 if compact else 7.9) * scale
        self.title_label.setFont(
            theme.ui_font(title_px, theme.QFont.Weight.DemiBold)
        )
        self.placeholder_label.setFont(
            theme.ui_font(chip_px, theme.QFont.Weight.Medium)
        )
        self.all_closed_label.setFont(
            theme.ui_font(chip_px, theme.QFont.Weight.Medium)
        )
        self.next_label.setFont(
            theme.ui_font((6.6 if compact else 7.3) * scale, theme.QFont.Weight.Medium)
        )
        self.caption_label.setFont(
            theme.ui_font((6.4 if compact else 7.0) * scale, theme.QFont.Weight.Medium)
        )
        chip_margin = max(1, int(round((2 if compact else 3) * scale)))
        chip_height = max(1, int(round((14 if compact else 16) * scale)))
        for chip in self.chips.values():
            chip.setFont(
                theme.ui_font(chip_px, theme.QFont.Weight.Medium)
            )
            chip.setContentsMargins(chip_margin, 0, chip_margin, 0)
            chip.setFixedHeight(chip_height)
        self._update_caption()

    def set_markets(self, market_ids: list[str] | tuple[str, ...]) -> None:
        requested = [str(market_id) for market_id in (market_ids or [])]
        selected: list[str] = []
        for market_id in requested:
            if (
                market_id in self.chips
                and market_id not in selected
            ):
                selected.append(market_id)
        self._selected = selected
        for market_id in selected:
            self._top_layout.removeWidget(self.chips[market_id])
        for index, market_id in enumerate(selected):
            self._top_layout.insertWidget(
                index + 1, self.chips[market_id], 0, Qt.AlignmentFlag.AlignVCenter
            )
        for market_id, chip in self.chips.items():
            chip.setVisible(market_id in self._selected)
        self.placeholder_label.setVisible(not self._selected)
        self._refresh_metadata()
        self.refresh()

    def _refresh_metadata(self) -> None:
        try:
            infos = list_markets()
        except Exception:  # noqa: BLE001
            log.exception("读取市场日历元数据失败")
            return
        self._infos = {str(item.get("id") or ""): item for item in infos}
        self._update_caption()

    def _update_caption(self) -> None:
        selected_infos = [
            self._infos[mid] for mid in self._selected if mid in self._infos
        ]
        if not selected_infos:
            self.caption_label.setText("")
            return
        end = min(str(info.get("coverage", ["", ""])[1]) for info in selected_infos)
        updated = max(
            (str(info.get("updated_at") or "") for info in selected_infos),
            default="",
        )
        if self._compact:
            self.caption_label.setText(
                f"仅接入·至{end}·更新{updated[:10]}"
            )
        else:
            self.caption_label.setText(
                f"仅覆盖已接入市场 · 至 {end} · 更新 {updated[:10]}"
            )

    def selected_markets(self) -> list[str]:
        return list(self._selected)

    def refresh(self) -> None:
        now = datetime.now(timezone.utc)
        try:
            statuses = market_statuses(now)
        except Exception as exc:  # noqa: BLE001
            log.warning("读取全球市场开闭市状态失败: %s", exc)
            statuses = []
        self._statuses = {status.market_id: status for status in statuses}
        for market_id in self._selected:
            status = self._statuses.get(market_id)
            if status is None:
                self._set_chip(
                    market_id,
                    "unknown",
                    "无法读取市场日历状态",
                )
            else:
                self._apply_status(status)
        self._update_summary(now)
        self._update_caption()

    def _apply_status(self, status: MarketStatus) -> None:
        kind = status.status if status.status in _STATUS_SHORT else "unknown"
        tooltip = [
            f"{MARKET_SHORT_NAMES.get(status.market_id, status.name)} · {_STATUS_WORD[kind]}",
            f"本地时间：{status.local_datetime:%Y-%m-%d %H:%M}（{status.timezone_name}）",
        ]
        if status.kind == "benchmark":
            tooltip.append("场外/基准定价市场，非交易所统一开闭市")
        if status.session_label:
            tooltip.append(f"当前时段：{status.session_label}")
        if status.holiday_name:
            tooltip.append(f"节假日：{status.holiday_name}")
        if status.next_change is not None:
            direction = "下一场定价" if status.kind == "benchmark" else (
                "下一休市" if kind == "open" else "下一开市"
            )
            tooltip.append(
                f"{direction}："
                + status.next_change.astimezone(BEIJING_TZ).strftime("%Y-%m-%d %H:%M")
                + "（北京时间）"
            )
        if status.coverage_end is not None:
            tooltip.append(
                f"数据覆盖至 {status.coverage_end.isoformat()}，更新于 {status.updated_at or '未记录'}"
            )
        if kind == "expired":
            tooltip.append("当前日期超出数据覆盖范围，请在设置中心或菜单检查更新")
        self._set_chip(status.market_id, kind, "\n".join(tooltip))

    def _set_chip(self, market_id: str, kind: str, tooltip: str) -> None:
        chip = self.chips.get(market_id)
        if chip is None:
            return
        color, background = _CHIP_COLORS.get(kind, _CHIP_COLORS["unknown"])
        code = MARKET_SHORT_NAMES.get(market_id, market_id).split(" ")[0]
        chip.setText(f"{code} {_STATUS_SHORT.get(kind, '未知')}")
        chip.setStyleSheet(
            f"color: {color}; background: {background}; border-radius: 5px;"
        )
        chip.setToolTip(tooltip)

    def _update_summary(self, now: datetime) -> None:
        statuses = [
            self._statuses[mid]
            for mid in self._selected
            if mid in self._statuses
        ]
        if not statuses:
            self.all_closed_label.hide()
            for market_id, chip in self.chips.items():
                chip.setVisible(market_id in self._selected)
            self.placeholder_label.setVisible(not self._selected)
            self.next_label.setText("")
            self.next_label.setToolTip("")
            return
        all_closed = all(status.status == "closed" for status in statuses)
        if all_closed:
            for chip in self.chips.values():
                chip.hide()
            self.all_closed_label.show()
            self.all_closed_label.setToolTip(
                "当前所选市场全部休市\n" + "\n".join(
                    f"{MARKET_SHORT_NAMES.get(status.market_id, status.name)}："
                    f"下一开市 {status.next_change.astimezone(BEIJING_TZ).strftime('%m-%d %H:%M') if status.next_change else '未知'}（北京时间）"
                    for status in statuses
                )
            )
        else:
            self.all_closed_label.hide()
            for market_id, chip in self.chips.items():
                chip.setVisible(market_id in self._selected)
        nearest = None
        for status in statuses:
            if (
                status.status in ("open", "closed", "benchmark")
                and status.next_change is not None
                and status.next_change > now
            ):
                if nearest is None or status.next_change < nearest.next_change:
                    nearest = status
        if nearest is None or nearest.next_change is None:
            self.next_label.setText("")
            self.next_label.setToolTip("")
            return
        remaining = self._format_remaining(
            (nearest.next_change - now).total_seconds()
        )
        code = MARKET_SHORT_NAMES.get(nearest.market_id, nearest.market_id).split(" ")[0]
        if nearest.kind == "benchmark":
            action = "定价"
        else:
            action = "休市" if nearest.status == "open" else "开市"
        text = f"最近：{code} {remaining}后{action}"
        self.next_label.setText(text)
        self.next_label.setToolTip(
            f"{nearest.name} {action}："
            + nearest.next_change.astimezone(BEIJING_TZ).strftime("%Y-%m-%d %H:%M")
            + "（北京时间）"
        )

    @staticmethod
    def _format_remaining(seconds: float) -> str:
        total = max(0, int(seconds))
        if total >= 86400:
            days, rem = divmod(total, 86400)
            hours = rem // 3600
            return f"{days}天{hours}小时"
        if total >= 3600:
            hours, rem = divmod(total, 3600)
            return f"{hours}小时{rem // 60}分"
        if total >= 60:
            return f"{total // 60}分钟"
        return "不到1分钟"

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self.refresh()
        self._refresh_timer.start()

    def hideEvent(self, event) -> None:  # noqa: N802
        self._refresh_timer.stop()
        super().hideEvent(event)
