"""控制器历史数据与导出功能（拆分自 app.py）。"""

from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtWidgets import QFileDialog

from .dialogs import HistoryDialog
from .history import (
    export_alert_history_csv,
    export_price_history_csv,
    history_rows,
    load_daily_history,
    record_daily_price,
    save_daily_history,
)


class HistoryActionsMixin:
    def _init_price_history(self) -> None:
        self._price_history = load_daily_history(self.store.price_history_path)
        self._price_history_last_save = 0.0

    def _record_price_history(self, snapshot) -> None:
        quote_time = str(getattr(snapshot, "quote_time", ""))
        if len(quote_time) < 10:
            return
        label = quote_time[:16]
        changed = record_daily_price(
            self._price_history,
            quote_time[:10],
            label,
            float(snapshot.price),
            high=getattr(snapshot, "high", None),
            low=getattr(snapshot, "low", None),
        )
        if changed:
            self._save_price_history()

    def _save_price_history(self, force: bool = False) -> bool:
        now = time.monotonic()
        if not force and now - self._price_history_last_save < 30.0:
            return False
        if save_daily_history(self.store.price_history_path, self._price_history):
            self._price_history_last_save = now
            return True
        return False

    def _on_history_triggered(self) -> None:
        dialog = HistoryDialog(
            self.window,
            history_rows(self._price_history),
            self.format_alert_history(),
            on_export_prices=self._on_export_price_history,
            on_export_alerts=self._on_export_alert_history,
        )
        dialog.exec()
        dialog.deleteLater()

    def _on_export_price_history(self) -> bool:
        default = self.store.home / f"GoldPulse-history-{time.strftime('%Y%m%d')}.csv"
        filename, _selected = QFileDialog.getSaveFileName(
            self.window,
            "导出多日行情 CSV",
            str(default),
            "CSV 文件 (*.csv)",
        )
        if not filename:
            return False
        try:
            count = export_price_history_csv(Path(filename), self._price_history)
        except OSError as exc:
            self._notify("导出失败", str(exc))
            return False
        self._show_info("导出完成", f"已导出 {count} 天行情到 {filename}。")
        return True

    def _on_export_alert_history(self) -> bool:
        if not self.settings.alert_history:
            self._show_info("没有提醒记录", "当前没有可导出的到价提醒历史。")
            return False
        default = self.store.home / f"GoldPulse-alerts-{time.strftime('%Y%m%d')}.csv"
        filename, _selected = QFileDialog.getSaveFileName(
            self.window,
            "导出提醒记录 CSV",
            str(default),
            "CSV 文件 (*.csv)",
        )
        if not filename:
            return False
        try:
            count = export_alert_history_csv(Path(filename), self.settings.alert_history)
        except OSError as exc:
            self._notify("导出失败", str(exc))
            return False
        self._show_info("导出完成", f"已导出 {count} 条提醒记录到 {filename}。")
        return True
