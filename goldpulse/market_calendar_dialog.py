"""Unified market status, reminder, and calendar-update center."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from .dialogs import MarketDetailDialog
from .global_markets import list_markets, market_coverage_status
from .market_status_ui import MARKET_SHORT_NAMES
from .settings import ALLOWED_MARKET_ALERT_LEAD, Settings
from .trading_calendar import calendar_status


class MarketCalendarDialog(QDialog):
    """One place for display, reminders, data updates and calendar notes."""

    def __init__(
        self,
        parent=None,
        settings: Settings | None = None,
        *,
        on_check=None,
        is_checking=None,
    ) -> None:
        super().__init__(parent)
        settings = settings or Settings()
        self._settings = settings
        self._on_check = on_check
        self._is_checking = is_checking
        self.check_requested = False
        self.import_sge_requested = False
        self.restore_sge_requested = False
        self.setWindowTitle("市场与日历")
        self.setMinimumWidth(640)
        layout = QVBoxLayout(self)
        header = QLabel(
            "<b>市场与日历</b><br>"
            "管理全球市场状态条、开闭市提醒，以及上金所/全球市场日历的自动更新。"
        )
        header.setWordWrap(True)
        layout.addWidget(header)
        tabs = QTabWidget(self)
        tabs.addTab(self._build_display_tab(settings), "显示")
        tabs.addTab(self._build_alert_tab(settings), "提醒")
        tabs.addTab(self._build_update_tab(settings), "数据与更新")
        tabs.addTab(self._build_about_tab(), "关于日历")
        layout.addWidget(tabs, 1)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    # ---- tabs -------------------------------------------------------------
    def _build_display_tab(self, settings: Settings) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        self.market_status_check = QCheckBox("显示全球市场开闭市")
        self.market_status_check.setChecked(bool(settings.market_status_enabled))
        layout.addWidget(self.market_status_check)

        layout.addWidget(QLabel("显示市场（勾选参与显示和开闭市提醒；拖动可调整顺序）"))
        self.market_list = QListWidget()
        self.market_list.setDragDropMode(
            QAbstractItemView.DragDropMode.InternalMove
        )
        self.market_list.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.market_list.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.market_list.setFixedHeight(150)
        self.market_list.setToolTip("勾选要显示的市场；拖动条目可调整显示顺序")
        selected_markets = set(settings.market_status_markets)
        infos = list_markets()
        ordered_ids: list[str] = []
        for market_id in settings.market_status_markets:
            if any(str(item.get("id")) == market_id for item in infos):
                if market_id not in ordered_ids:
                    ordered_ids.append(market_id)
        for info in infos:
            market_id = str(info.get("id") or "")
            if market_id and market_id not in ordered_ids:
                ordered_ids.append(market_id)
        for market_id in ordered_ids:
            item = QListWidgetItem(MARKET_SHORT_NAMES.get(market_id, market_id))
            item.setData(Qt.ItemDataRole.UserRole, market_id)
            item.setFlags(
                item.flags()
                | Qt.ItemFlag.ItemIsUserCheckable
                | Qt.ItemFlag.ItemIsDragEnabled
            )
            item.setCheckState(
                Qt.CheckState.Checked
                if market_id in selected_markets
                else Qt.CheckState.Unchecked
            )
            self.market_list.addItem(item)
        layout.addWidget(self.market_list)

        mode_row = QHBoxLayout()
        self.market_full_check = QCheckBox("完整卡片显示")
        self.market_full_check.setChecked(bool(settings.market_status_show_full))
        self.market_minimal_check = QCheckBox("精简模式显示")
        self.market_minimal_check.setChecked(
            bool(settings.market_status_show_minimal)
        )
        mode_row.addWidget(self.market_full_check)
        mode_row.addWidget(self.market_minimal_check)
        mode_row.addStretch(1)
        layout.addLayout(mode_row)
        note = QLabel(
            "状态条只显示已接入市场，并标注覆盖范围与数据更新日期；"
            "所有所选市场休市时会压缩为“全部休市”。至少保留一个显示市场。"
        )
        note.setWordWrap(True)
        note.setStyleSheet("color: #98A39E;")
        layout.addWidget(note)
        layout.addStretch(1)
        self.market_status_check.toggled.connect(
            self._sync_market_display_enabled
        )
        self._sync_market_display_enabled(self.market_status_check.isChecked())
        return tab

    def _build_alert_tab(self, settings: Settings) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        self.market_alert_check = QCheckBox(
            "开启开闭市提醒（仅使用“显示”页勾选的市场）"
        )
        self.market_alert_check.setChecked(bool(settings.market_alerts_enabled))
        layout.addWidget(self.market_alert_check)

        lead_row = QHBoxLayout()
        lead_row.addWidget(QLabel("提前提醒"))
        self.market_alert_lead_combo = QComboBox()
        for minutes in ALLOWED_MARKET_ALERT_LEAD:
            self.market_alert_lead_combo.addItem(
                "不提前" if minutes == 0 else f"{minutes} 分钟", minutes
            )
        lead_index = self.market_alert_lead_combo.findData(
            settings.market_alert_lead_minutes
        )
        self.market_alert_lead_combo.setCurrentIndex(max(0, lead_index))
        lead_row.addWidget(self.market_alert_lead_combo)
        lead_row.addStretch(1)
        layout.addLayout(lead_row)

        event_box = QWidget()
        event_layout = QGridLayout(event_box)
        event_layout.setContentsMargins(0, 0, 0, 0)
        event_layout.setHorizontalSpacing(14)
        self.market_alert_event_checks: dict[str, QCheckBox] = {}
        for index, (key, label) in enumerate(
            (
                ("before_open", "开市前"),
                ("open", "开市时"),
                ("before_close", "休市前"),
                ("close", "休市时"),
            )
        ):
            checkbox = QCheckBox(label)
            checkbox.setChecked(key in settings.market_alert_events)
            self.market_alert_event_checks[key] = checkbox
            event_layout.addWidget(checkbox, index // 2, index % 2)
        layout.addWidget(QLabel("提醒时点"))
        layout.addWidget(event_box)
        note = QLabel(
            "提醒时间为北京时间。沿用“到价提醒”的暂停/静音状态；"
            "仅交易所开闭市提醒，LBMA 场外定价不参与开闭市提醒。"
        )
        note.setWordWrap(True)
        note.setStyleSheet("color: #98A39E;")
        layout.addWidget(note)
        layout.addStretch(1)
        self.market_alert_check.toggled.connect(
            self._sync_market_alert_controls
        )
        self._sync_market_alert_controls()
        return tab

    def _build_update_tab(self, settings: Settings) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        self.auto_update_check = QCheckBox(
            "自动检查并应用已签名更新（启动后约 5 秒 + 每 24 小时）"
        )
        self.auto_update_check.setChecked(bool(settings.auto_update_calendar))
        layout.addWidget(self.auto_update_check)

        self.market_coverage_label = QLabel(self._market_coverage_summary())
        self.market_coverage_label.setWordWrap(True)
        layout.addWidget(self.market_coverage_label)
        self.market_table = QTableWidget(0, 5, self)
        self.market_table.setHorizontalHeaderLabels(
            ["市场", "覆盖截止", "剩余", "更新", "状态"]
        )
        self.market_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )
        self.market_table.verticalHeader().setVisible(False)
        self.market_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self.market_table.setFixedHeight(190)
        self.market_table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.market_table)
        self._refresh_market_table()

        action_row = QHBoxLayout()
        self.check_now_button = QPushButton("立即检查全部日历更新")
        self.details_button = QPushButton("查看全部市场详情…")
        action_row.addWidget(self.check_now_button)
        action_row.addWidget(self.details_button)
        action_row.addStretch(1)
        layout.addLayout(action_row)
        self.check_now_button.clicked.connect(self._request_check)
        self.details_button.clicked.connect(self._open_details)
        self.check_status_label = QLabel("尚未检查")
        self.check_status_label.setWordWrap(True)
        layout.addWidget(self.check_status_label)
        self._check_timer = QTimer(self)
        self._check_timer.setInterval(300)
        self._check_timer.timeout.connect(self._poll_check)

        self.sge_label = QLabel()
        self.sge_label.setWordWrap(True)
        layout.addWidget(self.sge_label)
        self.last_check_label = QLabel()
        self.last_check_label.setWordWrap(True)
        layout.addWidget(self.last_check_label)
        self._refresh_calendar_labels()
        advanced = QLabel("高级：手动导入/恢复上金所休市日历")
        advanced.setStyleSheet("color: #98A39E;")
        layout.addWidget(advanced)
        import_row = QHBoxLayout()
        self.import_sge_button = QPushButton("导入本地休市日历…")
        self.restore_sge_button = QPushButton("恢复内置休市日历")
        import_row.addWidget(self.import_sge_button)
        import_row.addWidget(self.restore_sge_button)
        import_row.addStretch(1)
        layout.addLayout(import_row)
        self.import_sge_button.clicked.connect(self._request_import_sge)
        self.restore_sge_button.clicked.connect(self._request_restore_sge)
        layout.addStretch(1)
        return tab

    def _build_about_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        browser = QTextBrowser(tab)
        browser.setOpenExternalLinks(True)
        browser.setHtml(self._about_html())
        layout.addWidget(browser)
        return tab

    # ---- data helpers -----------------------------------------------------
    def _refresh_calendar_labels(self) -> None:
        sge_status = calendar_status()
        self.sge_label.setText(
            "上金所休市日历（行情休市判断）："
            f"覆盖 {sge_status.get('earliest')} 至 {sge_status.get('latest')}，"
            f"更新 {sge_status.get('updated_at') or '未记录'}，"
            f"来源 {sge_status.get('source') or '未记录'}"
            + (
                f"；错误：{sge_status.get('error')}"
                if sge_status.get("error")
                else ""
            )
        )
        self.last_check_label.setText(
            "上次检查："
            f"上金所 {self._settings.calendar_last_check or '未记录'}；"
            f"全球市场 {self._settings.market_calendar_last_check or '未记录'}"
            + (
                f"；上金所错误：{self._settings.calendar_last_error}"
                if self._settings.calendar_last_error
                else ""
            )
            + (
                f"；市场错误：{self._settings.market_calendar_last_error}"
                if self._settings.market_calendar_last_error
                else ""
            )
        )

    def _market_coverage_summary(self) -> str:
        try:
            infos = list_markets()
        except Exception:  # noqa: BLE001
            return "全球市场日历读取失败，请检查市场数据文件。"
        if not infos:
            return "尚未接入全球市场日历。"
        by_coverage: dict[str, list[str]] = {}
        for info in infos:
            coverage = info.get("coverage", ["", ""])
            if isinstance(coverage, list) and len(coverage) == 2:
                by_coverage.setdefault(str(coverage[1]), []).append(
                    str(info.get("id") or "")
                )
        coverage_parts = [
            f"{end}（{', '.join(ids)}）" for end, ids in sorted(by_coverage.items())
        ]
        updated = max(str(info.get("updated_at") or "") for info in infos)
        return (
            f"已接入 {len(infos)} 个市场；覆盖截止：{'；'.join(coverage_parts)}；"
            f"数据最近更新：{updated or '未记录'}。"
        )

    def _market_rows(self) -> list[list[str]]:
        rows: list[list[str]] = []
        for info in list_markets():
            market_id = str(info.get("id") or "")
            status = market_coverage_status(market_id)
            level_label = {
                "ok": "正常",
                "90d": "90 天内到期",
                "30d": "30 天内到期",
                "expired": "数据过期",
            }.get(str(status["level"]), str(status["level"]))
            rows.append(
                [
                    MARKET_SHORT_NAMES.get(market_id, market_id),
                    str(status["coverage_end"]),
                    f"{status['days_left']} 天",
                    str(status["updated_at"] or "未记录"),
                    level_label,
                ]
            )
        return rows

    def _about_html(self) -> str:
        lines = [
            "<p><b>两类日历</b></p>",
            "<p>上金所休市日历用于行情休市判断、夜盘/无夜市和长假参考；"
            "全球市场交易日历用于主卡片的市场状态条和开闭市提醒。"
            "SGE 的市场状态复用上金所休市日历。</p>",
            "<p><b>更新方式</b></p>",
            "<p>点击“立即检查全部日历更新”会下载并验证已签名文件；"
            "自动检查使用同一开关，启动后约 5 秒检查一次，之后每 24 小时检查。"
            "只有签名、结构校验通过且 updated_at 更新的数据才会覆盖本机缓存。</p>",
            "<p><b>覆盖与限制</b></p>",
            "<ul>",
            "<li>LBMA 为场外/基准定价市场（上午/下午定价及半日休市），"
            "不代表伦敦整个 OTC 市场关闭，也不参与开闭市提醒。</li>",
            "<li>HKGX 目前仅覆盖 2026 年，2027 年通知尚未发布；"
            "到期时状态条显示“过期”，并在 90/30 天前提醒。</li>",
            "<li>DGCX 仅覆盖黄金期货；MCX 特殊/穆胡拉特时段尚未建模；"
            "交易所临时公告仍需以官方来源核对。</li>",
            "<li>全球市场日历发布前可运行 tools/check_market_calendars.py "
            "检查是否覆盖未来一年。</li>",
            "</ul>",
            "<p><b>已接入市场</b></p><ul>",
        ]
        for info in list_markets():
            market_id = str(info.get("id") or "")
            source_urls = info.get("source_urls") or []
            links = " ".join(
                f'<a href="{url}">{url}</a>' for url in source_urls[:3]
            )
            lines.append(
                f"<li>{MARKET_SHORT_NAMES.get(market_id, market_id)}："
                f"{info.get('source', '')}"
                + (f"<br>{links}" if links else "")
                + "</li>"
            )
        lines.append("</ul>")
        return "".join(lines)

    # ---- controls ---------------------------------------------------------
    def _sync_market_display_enabled(self, checked: bool) -> None:
        enabled = bool(checked)
        self.market_list.setEnabled(enabled)
        self.market_full_check.setEnabled(enabled)
        self.market_minimal_check.setEnabled(enabled)

    def _sync_market_alert_controls(self, *_args) -> None:
        enabled = self.market_alert_check.isChecked()
        self.market_alert_lead_combo.setEnabled(enabled)
        for checkbox in self.market_alert_event_checks.values():
            checkbox.setEnabled(enabled)

    def _request_check(self) -> None:
        if self._is_checking is not None and self._is_checking():
            self.check_status_label.setText("正在检查全部日历更新…")
            self._check_timer.start()
            return
        if not callable(self._on_check):
            self.check_status_label.setText("当前未连接日历检查器。")
            return
        self._on_check()
        self.check_status_label.setText(
            "正在检查全部日历更新…（页面保持打开，完成后会提示结果）"
        )
        self._check_timer.start()

    def _poll_check(self) -> None:
        if self._is_checking is not None and self._is_checking():
            return
        self._check_timer.stop()
        self._refresh_market_table()
        self._refresh_calendar_labels()
        self.check_status_label.setText("检查完成；请查看结果提示。")

    def done(self, result: int) -> None:
        self._check_timer.stop()
        super().done(result)

    def _refresh_market_table(self) -> None:
        rows = self._market_rows()
        self.market_table.setRowCount(len(rows))
        for row_index, row in enumerate(rows):
            for column, text in enumerate(row):
                self.market_table.setItem(
                    row_index, column, QTableWidgetItem(text)
                )
        self.market_table.resizeColumnsToContents()
        if hasattr(self, "market_coverage_label"):
            self.market_coverage_label.setText(self._market_coverage_summary())

    def _open_details(self) -> None:
        dialog = MarketDetailDialog(self)
        dialog.exec()
        dialog.deleteLater()

    def _request_import_sge(self) -> None:
        self.import_sge_requested = True
        self.accept()

    def _request_restore_sge(self) -> None:
        self.restore_sge_requested = True
        self.accept()

    def _selected_market_ids(self) -> list[str]:
        selected: list[str] = []
        for index in range(self.market_list.count()):
            item = self.market_list.item(index)
            if item.checkState() == Qt.CheckState.Checked:
                market_id = str(item.data(Qt.ItemDataRole.UserRole) or "")
                if market_id:
                    selected.append(market_id)
        return selected

    def values(self) -> dict:
        return {
            "market_status_enabled": self.market_status_check.isChecked(),
            "market_status_markets": self._selected_market_ids(),
            "market_status_show_full": self.market_full_check.isChecked(),
            "market_status_show_minimal": self.market_minimal_check.isChecked(),
            "market_alerts_enabled": self.market_alert_check.isChecked(),
            "market_alert_lead_minutes": int(
                self.market_alert_lead_combo.currentData() or 0
            ),
            "market_alert_events": [
                key
                for key, checkbox in self.market_alert_event_checks.items()
                if checkbox.isChecked()
            ],
            "auto_update_calendar": self.auto_update_check.isChecked(),
        }
