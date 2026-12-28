"""设置对话框：参考品种参数、到价提醒。"""

from __future__ import annotations

import threading
from datetime import date

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QSlider,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .reference import REFERENCE_PRODUCTS, ReferenceProduct
from .history_chart import HistoryTrendChart
from .netcheck import probe_proxy
from .global_markets import (
    list_markets,
    market_coverage_status,
    market_statuses,
)
from .market import BEIJING_TZ
from .market_status_ui import MARKET_SHORT_NAMES
from .settings import ALLOWED_INTERVALS, ALLOWED_MARKET_ALERT_LEAD, Settings
from .updater import UpdateInfo


class ProxyProbeBridge(QObject):
    finished = Signal(bool, str)


def _make_price_spin(
    value: float,
    *,
    low: float,
    high: float,
    step: float,
    suffix: str = " 元/克",
) -> QDoubleSpinBox:
    spin = QDoubleSpinBox()
    spin.setRange(low, high)
    spin.setDecimals(2)
    spin.setSingleStep(step)
    spin.setSuffix(suffix)
    spin.setValue(value)
    spin.setAlignment(Qt.AlignmentFlag.AlignRight)
    return spin


class ReferenceParamsDialog(QDialog):
    """调整当前参考品种的点差、溢价偏移和区间带宽。"""

    def __init__(
        self,
        parent=None,
        product: ReferenceProduct | None = None,
    ) -> None:
        super().__init__(parent)
        if product is None:
            product = REFERENCE_PRODUCTS["generic"]
        self.product = product
        self.setWindowTitle(f"参考参数 · {product.label}")
        self.setModal(True)
        layout = QVBoxLayout(self)
        source_text = "自定义参数（基于内置预设）" if product.custom else "内置预设"
        header = QLabel(
            f"<b>当前品种：{product.label}</b><br>"
            f"参数来源：{source_text}<br>"
            "以下数值仅用于估算参考，不代表银行实际成交点差。"
        )
        header.setWordWrap(True)
        layout.addWidget(header)

        form = QFormLayout()
        self.spread_spin = _make_price_spin(product.spread, low=0.0, high=50.0, step=0.5)
        self.bias_spin = _make_price_spin(product.bias, low=-50.0, high=50.0, step=0.5)
        self.band_spin = _make_price_spin(product.band, low=0.5, high=30.0, step=0.5)
        form.addRow("参考点差（买卖价差）", self.spread_spin)
        form.addRow("溢价偏移（加到中间价）", self.bias_spin)
        form.addRow("区间带宽（± 不确定范围）", self.band_spin)
        layout.addLayout(form)

        note = QLabel(
            "参考买入价 = 中间参考价 + 点差 / 2；参考卖出价 = 中间参考价 − 点差 / 2。\n"
            "区间上限 / 下限 = 中间参考价 ± 带宽（带宽还会随溢价离散度和报价陈旧度自动加宽）。"
        )
        note.setWordWrap(True)
        note.setStyleSheet("color: #98A39E;")
        layout.addWidget(note)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
            | QDialogButtonBox.StandardButton.RestoreDefaults
        )
        buttons.button(QDialogButtonBox.StandardButton.RestoreDefaults).setText("恢复预设")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        buttons.button(QDialogButtonBox.StandardButton.RestoreDefaults).clicked.connect(
            self.restore_defaults
        )
        layout.addWidget(buttons)

    def restore_defaults(self) -> None:
        preset = REFERENCE_PRODUCTS.get(self.product.key, REFERENCE_PRODUCTS["generic"])
        self.spread_spin.setValue(preset.spread)
        self.bias_spin.setValue(preset.bias)
        self.band_spin.setValue(preset.band)

    def values(self) -> dict[str, float]:
        return {
            "spread": round(float(self.spread_spin.value()), 2),
            "bias": round(float(self.bias_spin.value()), 2),
            "band": round(float(self.band_spin.value()), 2),
        }


class AlertDialog(QDialog):
    """同时设置上限/下限到价、百分比变动、重复、静音与暂停。"""

    def __init__(
        self,
        parent=None,
        settings: Settings | None = None,
        current_price: float | None = None,
        price_source: str = "AU9999 现价",
    ) -> None:
        super().__init__(parent)
        if settings is None:
            settings = Settings()
        self.setWindowTitle("到价提醒设置")
        self.setModal(True)
        layout = QVBoxLayout(self)
        price_text = (
            f"当前展示价：<b>¥{current_price:.2f}</b>（{price_source}）"
            if current_price is not None
            else "当前没有可用展示价；百分比提醒需要先有价格。"
        )
        header = QLabel(price_text + "<br>填写 0 表示不设置；可同时设置上限与下限。")
        header.setWordWrap(True)
        layout.addWidget(header)

        self.upper_spin = QDoubleSpinBox()
        self.upper_spin.setRange(0.0, 100000.0)
        self.upper_spin.setDecimals(2)
        self.upper_spin.setSingleStep(0.5)
        self.upper_spin.setSuffix(" 元/克")
        self.upper_spin.setSpecialValueText("不设置")
        self.upper_spin.setValue(settings.alert_upper or 0.0)
        self.upper_spin.setAlignment(Qt.AlignmentFlag.AlignRight)

        self.lower_spin = QDoubleSpinBox()
        self.lower_spin.setRange(0.0, 100000.0)
        self.lower_spin.setDecimals(2)
        self.lower_spin.setSingleStep(0.5)
        self.lower_spin.setSuffix(" 元/克")
        self.lower_spin.setSpecialValueText("不设置")
        self.lower_spin.setValue(settings.alert_lower or 0.0)
        self.lower_spin.setAlignment(Qt.AlignmentFlag.AlignRight)

        self.percent_spin = QDoubleSpinBox()
        self.percent_spin.setRange(0.0, 50.0)
        self.percent_spin.setDecimals(2)
        self.percent_spin.setSingleStep(0.1)
        self.percent_spin.setSuffix(" %")
        self.percent_spin.setSpecialValueText("不设置")
        self.percent_spin.setValue(settings.alert_percent or 0.0)
        self.percent_spin.setAlignment(Qt.AlignmentFlag.AlignRight)

        form = QFormLayout()
        form.addRow("上限到价（涨到）", self.upper_spin)
        form.addRow("下限到价（跌到）", self.lower_spin)
        form.addRow("百分比变动（较设置时）", self.percent_spin)
        layout.addLayout(form)

        self.repeat_check = QCheckBox("重复提醒（需要回落/反向移动后重新布防）")
        self.repeat_check.setChecked(bool(settings.alert_repeat))
        self.muted_check = QCheckBox("静音通知（仍记录触发历史）")
        self.muted_check.setChecked(bool(settings.alert_muted))
        self.paused_check = QCheckBox("暂停提醒检查")
        self.paused_check.setChecked(bool(settings.alert_paused))
        layout.addWidget(self.repeat_check)
        layout.addWidget(self.muted_check)
        layout.addWidget(self.paused_check)

        note = QLabel(
            "到价按当前展示价触发（AU9999 现价或参考估算价）；触发后托盘通知一次，"
            "未开启重复提醒时自动清除该条目标。百分比提醒以保存时的展示价为基准。"
        )
        note.setWordWrap(True)
        note.setStyleSheet("color: #98A39E;")
        layout.addWidget(note)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
            | QDialogButtonBox.StandardButton.RestoreDefaults
        )
        buttons.button(QDialogButtonBox.StandardButton.RestoreDefaults).setText("全部清除")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        buttons.button(QDialogButtonBox.StandardButton.RestoreDefaults).clicked.connect(
            self.restore_defaults
        )
        layout.addWidget(buttons)

    def restore_defaults(self) -> None:
        self.upper_spin.setValue(0.0)
        self.lower_spin.setValue(0.0)
        self.percent_spin.setValue(0.0)
        self.repeat_check.setChecked(False)
        self.muted_check.setChecked(False)
        self.paused_check.setChecked(False)

    def values(self) -> dict[str, object]:
        def optional(value: float) -> float | None:
            return None if value <= 0 else round(float(value), 2)

        return {
            "upper": optional(self.upper_spin.value()),
            "lower": optional(self.lower_spin.value()),
            "percent": optional(self.percent_spin.value()),
            "repeat": self.repeat_check.isChecked(),
            "muted": self.muted_check.isChecked(),
            "paused": self.paused_check.isChecked(),
        }


class UpdateDialog(QDialog):
    """发现新版本：显示版本号、更新说明，并让用户选择安装/打开发布页/稍后。"""

    def __init__(
        self,
        parent=None,
        update: UpdateInfo | None = None,
        current_version: str = "",
        can_install: bool = False,
    ) -> None:
        super().__init__(parent)
        self.update_info = update
        self.choice = "later"
        version = update.version if update is not None else "?"
        self.setWindowTitle(f"发现新版本 v{version}")
        self.setModal(True)
        self.setMinimumWidth(440)
        layout = QVBoxLayout(self)

        header = QLabel(
            f"<b>发现新版本 v{version}</b>"
            + (f"（当前 v{current_version}）" if current_version else "")
        )
        layout.addWidget(header)
        if update is not None:
            details = f"发布：{update.name or update.tag}"
            if update.published_at:
                details += f" · {update.published_at[:10]}"
            if update.size > 0:
                details += f" · 更新包 {update.size / (1024 * 1024):.1f} MB"
            details += " · SHA-256 校验"
            info_label = QLabel(details)
            info_label.setStyleSheet("color: #98A39E;")
            info_label.setWordWrap(True)
            layout.addWidget(info_label)

            notes = QPlainTextEdit()
            notes.setReadOnly(True)
            notes.setPlainText((update.notes or "（该版本没有填写更新说明）").strip())
            notes.setMaximumHeight(180)
            layout.addWidget(notes)

        if can_install:
            hint = "下载并校验后会退出当前程序，由独立更新脚本替换便携文件夹并重新启动。"
        else:
            hint = "当前不是可写的 PyInstaller 便携版，无法自动替换；请打开 GitHub 发布页手动下载。"
        self.hint_label = QLabel(hint)
        self.hint_label.setWordWrap(True)
        self.hint_label.setStyleSheet("color: #98A39E;")
        layout.addWidget(self.hint_label)

        buttons = QDialogButtonBox()
        self.install_button = QPushButton("下载并安装")
        self.install_button.setEnabled(bool(can_install and update is not None))
        self.install_button.clicked.connect(lambda: self._choose("install"))
        buttons.addButton(self.install_button, QDialogButtonBox.ButtonRole.AcceptRole)
        self.open_button = QPushButton("打开发布页")
        self.open_button.clicked.connect(lambda: self._choose("open"))
        buttons.addButton(self.open_button, QDialogButtonBox.ButtonRole.ActionRole)
        self.skip_button = QPushButton("跳过此版本")
        self.skip_button.setEnabled(update is not None)
        self.skip_button.clicked.connect(lambda: self._choose("skip"))
        buttons.addButton(self.skip_button, QDialogButtonBox.ButtonRole.ActionRole)
        self.later_button = QPushButton("稍后")
        self.later_button.clicked.connect(lambda: self._choose("later"))
        buttons.addButton(self.later_button, QDialogButtonBox.ButtonRole.RejectRole)
        layout.addWidget(buttons)

    def _choose(self, choice: str) -> None:
        self.choice = choice
        self.accept()


class SettingsDialog(QDialog):
    """集中设置显示模式、两套透明度、刷新、自启、代理与自动更新。"""

    def __init__(
        self,
        parent=None,
        settings: Settings | None = None,
        *,
        tray_available: bool = True,
    ) -> None:
        super().__init__(parent)
        settings = settings or Settings()
        self._tray_available = bool(tray_available)
        self.setWindowTitle("设置中心")
        self.setModal(True)
        self.setMinimumWidth(460)
        layout = QVBoxLayout(self)
        header = QLabel("<b>设置中心</b><br>所有选项保存到 settings.json，重启后保留。")
        header.setWordWrap(True)
        layout.addWidget(header)

        form = QFormLayout()
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("完整卡片", "full")
        self.mode_combo.addItem("仅保留数字和折线", "minimal")
        mode_index = self.mode_combo.findData(settings.display_mode)
        self.mode_combo.setCurrentIndex(max(0, mode_index))
        form.addRow("显示模式", self.mode_combo)

        self.full_slider = QSlider(Qt.Orientation.Horizontal)
        self.full_slider.setRange(70, 100)
        self.full_slider.setSingleStep(1)
        self.full_slider.setValue(int(round(settings.background_alpha * 100)))
        self.full_slider.setTickInterval(5)
        self.full_slider.setTickPosition(QSlider.TickPosition.TicksBelow)
        self.full_value_label = QLabel(f"{self.full_slider.value()}%")
        self.full_value_label.setMinimumWidth(38)
        self.full_slider.valueChanged.connect(
            lambda value: self.full_value_label.setText(f"{value}%")
        )
        full_row = QWidget()
        full_layout = QHBoxLayout(full_row)
        full_layout.setContentsMargins(0, 0, 0, 0)
        full_layout.addWidget(self.full_slider, 1)
        full_layout.addWidget(self.full_value_label)
        form.addRow("完整卡片背景不透明度", full_row)

        self.minimal_slider = QSlider(Qt.Orientation.Horizontal)
        self.minimal_slider.setRange(0, 60)
        self.minimal_slider.setSingleStep(1)
        self.minimal_slider.setValue(int(round(settings.minimal_alpha * 100)))
        self.minimal_slider.setTickInterval(10)
        self.minimal_slider.setTickPosition(QSlider.TickPosition.TicksBelow)
        self.minimal_value_label = QLabel(f"{self.minimal_slider.value()}%")
        self.minimal_value_label.setMinimumWidth(38)
        self.minimal_slider.valueChanged.connect(
            lambda value: self.minimal_value_label.setText(f"{value}%")
        )
        minimal_row = QWidget()
        minimal_layout = QHBoxLayout(minimal_row)
        minimal_layout.setContentsMargins(0, 0, 0, 0)
        minimal_layout.addWidget(self.minimal_slider, 1)
        minimal_layout.addWidget(self.minimal_value_label)
        form.addRow("精简背景不透明度", minimal_row)

        self.interval_combo = QComboBox()
        for seconds in ALLOWED_INTERVALS:
            label = f"{seconds} 秒" + ("（推荐）" if seconds == 10 else "")
            self.interval_combo.addItem(label, seconds)
        interval_index = self.interval_combo.findData(settings.refresh_seconds)
        self.interval_combo.setCurrentIndex(max(0, interval_index))
        form.addRow("刷新间隔", self.interval_combo)

        self.top_check = QCheckBox("始终置顶")
        self.top_check.setChecked(bool(settings.always_on_top))
        form.addRow("窗口", self.top_check)

        self.click_through_check = QCheckBox("点击穿透（鼠标操作下层窗口）")
        self.click_through_check.setChecked(
            bool(settings.click_through) and self._tray_available
        )
        self.click_through_check.setEnabled(self._tray_available)
        if self._tray_available:
            self.click_through_check.setToolTip(
                "开启后悬浮窗不再接收鼠标点击；请在系统托盘菜单中关闭。"
            )
        else:
            self.click_through_check.setToolTip(
                "系统托盘不可用；为避免开启后无法关闭，此开关已禁用。"
            )
        form.addRow("鼠标", self.click_through_check)

        self.autostart_check = QCheckBox("开机自启")
        self.autostart_check.setChecked(bool(settings.autostart))
        form.addRow("启动", self.autostart_check)

        self.offhours_check = QCheckBox("休市/周末跟踪积存金参考（估算）")
        self.offhours_check.setChecked(bool(settings.offhours_reference))
        form.addRow("参考估算", self.offhours_check)

        self.market_status_check = QCheckBox("显示全球市场开闭市")
        self.market_status_check.setChecked(bool(settings.market_status_enabled))
        self.market_status_check.setToolTip(
            "只显示已接入市场并标注“仅接入”；数据过期会显示数据过期。"
        )
        form.addRow("市场开闭市", self.market_status_check)

        self.market_list = QListWidget()
        self.market_list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.market_list.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.market_list.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.market_list.setFixedHeight(128)
        self.market_list.setToolTip("勾选要显示的市场；拖动条目可调整显示顺序")
        selected_markets = set(settings.market_status_markets)
        infos = list_markets()
        ordered_market_ids: list[str] = []
        for market_id in settings.market_status_markets:
            if any(str(item.get("id")) == market_id for item in infos):
                if market_id not in ordered_market_ids:
                    ordered_market_ids.append(market_id)
        for info in infos:
            market_id = str(info.get("id") or "")
            if not market_id or market_id in ordered_market_ids:
                continue
            ordered_market_ids.append(market_id)
        for market_id in ordered_market_ids:
            item = QListWidgetItem(
                MARKET_SHORT_NAMES.get(market_id, market_id)
            )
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
        form.addRow("显示市场", self.market_list)

        market_mode_row = QWidget()
        market_mode_layout = QHBoxLayout(market_mode_row)
        market_mode_layout.setContentsMargins(0, 0, 0, 0)
        self.market_full_check = QCheckBox("完整卡片显示")
        self.market_full_check.setChecked(bool(settings.market_status_show_full))
        self.market_minimal_check = QCheckBox("精简模式显示")
        self.market_minimal_check.setChecked(
            bool(settings.market_status_show_minimal)
        )
        market_mode_layout.addWidget(self.market_full_check)
        market_mode_layout.addWidget(self.market_minimal_check)
        market_mode_layout.addStretch(1)
        form.addRow("显示模式", market_mode_row)

        self.market_alert_check = QCheckBox("开闭市提醒（仅用上方已选市场）")
        self.market_alert_check.setChecked(bool(settings.market_alerts_enabled))
        form.addRow("市场提醒", self.market_alert_check)

        self.market_alert_lead_combo = QComboBox()
        for minutes in ALLOWED_MARKET_ALERT_LEAD:
            self.market_alert_lead_combo.addItem(
                "不提前" if minutes == 0 else f"{minutes} 分钟", minutes
            )
        lead_index = self.market_alert_lead_combo.findData(
            settings.market_alert_lead_minutes
        )
        self.market_alert_lead_combo.setCurrentIndex(max(0, lead_index))
        form.addRow("提前提醒", self.market_alert_lead_combo)

        alert_events_box = QWidget()
        alert_events_layout = QGridLayout(alert_events_box)
        alert_events_layout.setContentsMargins(0, 0, 0, 0)
        alert_events_layout.setHorizontalSpacing(14)
        alert_events_layout.setVerticalSpacing(4)
        self.market_alert_event_checks: dict[str, QCheckBox] = {}
        event_labels = (
            ("before_open", "开市前"),
            ("open", "开市时"),
            ("before_close", "休市前"),
            ("close", "休市时"),
        )
        for index, (event_key, label) in enumerate(event_labels):
            checkbox = QCheckBox(label)
            checkbox.setChecked(event_key in settings.market_alert_events)
            self.market_alert_event_checks[event_key] = checkbox
            alert_events_layout.addWidget(checkbox, index // 2, index % 2)
        form.addRow("提醒时点", alert_events_box)
        self.market_alert_check.toggled.connect(
            self._sync_market_alert_controls
        )
        self.market_alert_lead_combo.currentIndexChanged.connect(
            self._sync_market_alert_controls
        )
        self.market_status_check.toggled.connect(
            self._sync_market_checkboxes_enabled
        )
        self._sync_market_checkboxes_enabled(self.market_status_check.isChecked())
        self._sync_market_alert_controls()

        self.auto_update_check = QCheckBox("启动时自动检查更新")
        self.auto_update_check.setChecked(bool(settings.auto_check_updates))
        form.addRow("自动更新", self.auto_update_check)

        self.proxy_edit = QLineEdit(settings.proxy_url)
        self.proxy_edit.setPlaceholderText("http://127.0.0.1:7890（留空使用系统/环境代理）")
        self.proxy_test_btn = QPushButton("测试代理")
        self.proxy_test_btn.setToolTip("测试当前输入框中的代理地址（不要求先保存）")
        self.proxy_test_btn.clicked.connect(self._on_proxy_test_clicked)
        proxy_row = QWidget()
        proxy_layout = QHBoxLayout(proxy_row)
        proxy_layout.setContentsMargins(0, 0, 0, 0)
        proxy_layout.addWidget(self.proxy_edit, 1)
        proxy_layout.addWidget(self.proxy_test_btn)
        form.addRow("HTTP/HTTPS 代理", proxy_row)
        layout.addLayout(form)

        note = QLabel(
            "完整卡片与精简模式分别保存自己的背景不透明度；"
            "菜单里的预设仍可快速切换。代理仅影响本程序的行情与更新请求。"
        )
        note.setWordWrap(True)
        note.setStyleSheet("color: #98A39E;")
        layout.addWidget(note)
        market_note = QLabel(
            "开闭市状态只显示已接入市场，未接入市场不会出现；市场提示与提醒时间为北京时间。"
            "开闭市提醒沿用“提醒检查/静音”的暂停和静音设置；LBMA 场外定价不参与开闭市提醒。"
        )
        market_note.setWordWrap(True)
        market_note.setStyleSheet("color: #98A39E;")
        layout.addWidget(market_note)
        coverage_summary = self._market_coverage_summary()
        self.market_coverage_label = QLabel(coverage_summary)
        self.market_coverage_label.setWordWrap(True)
        self.market_coverage_label.setStyleSheet("color: #98A39E;")
        layout.addWidget(self.market_coverage_label)
        self.proxy_test_result: tuple[bool, str] | None = None
        self.proxy_result_label = QLabel("")
        self.proxy_result_label.setWordWrap(True)
        layout.addWidget(self.proxy_result_label)
        self._proxy_bridge = ProxyProbeBridge(self)
        self._proxy_bridge.finished.connect(self._on_proxy_probe_finished)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def values(self) -> dict:
        return {
            "display_mode": str(self.mode_combo.currentData() or "full"),
            "background_alpha": round(self.full_slider.value() / 100.0, 3),
            "minimal_alpha": round(self.minimal_slider.value() / 100.0, 3),
            "refresh_seconds": int(self.interval_combo.currentData() or 10),
            "always_on_top": self.top_check.isChecked(),
            "click_through": self.click_through_check.isChecked(),
            "autostart": self.autostart_check.isChecked(),
            "offhours_reference": self.offhours_check.isChecked(),
            "auto_check_updates": self.auto_update_check.isChecked(),
            "market_status_enabled": self.market_status_check.isChecked(),
            "market_status_markets": self._selected_market_ids(),
            "market_status_show_full": self.market_full_check.isChecked(),
            "market_status_show_minimal": self.market_minimal_check.isChecked(),
            "market_alerts_enabled": self.market_alert_check.isChecked(),
            "market_alert_lead_minutes": int(
                self.market_alert_lead_combo.currentData() or 0
            ),
            "market_alert_events": [
                event_key
                for event_key, checkbox in self.market_alert_event_checks.items()
                if checkbox.isChecked()
            ],
            "proxy_url": self.proxy_edit.text().strip(),
        }

    def _selected_market_ids(self) -> list[str]:
        selected: list[str] = []
        for index in range(self.market_list.count()):
            item = self.market_list.item(index)
            if item.checkState() == Qt.CheckState.Checked:
                selected.append(str(item.data(Qt.ItemDataRole.UserRole) or ""))
        return [market_id for market_id in selected if market_id]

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
            "可在右键菜单 → 参考设置 → 检查全球市场日历更新。"
        )

    def _sync_market_checkboxes_enabled(self, checked: bool) -> None:
        enabled = bool(checked)
        self.market_list.setEnabled(enabled)
        self.market_full_check.setEnabled(enabled)
        self.market_minimal_check.setEnabled(enabled)

    def _sync_market_alert_controls(self, *_args) -> None:
        enabled = self.market_alert_check.isChecked()
        self.market_alert_lead_combo.setEnabled(enabled)
        for checkbox in self.market_alert_event_checks.values():
            checkbox.setEnabled(enabled)

    def _on_proxy_test_clicked(self) -> None:
        self.proxy_test_btn.setEnabled(False)
        self.proxy_test_result = None
        self.proxy_result_label.setText("正在测试代理连接…")
        self.proxy_result_label.setStyleSheet("color: #A7B1AC;")
        proxy_url = self.proxy_edit.text().strip()
        threading.Thread(
            target=self._probe_proxy_worker,
            args=(proxy_url,),
            daemon=True,
        ).start()

    def _probe_proxy_worker(self, proxy_url: str) -> None:
        try:
            ok, message = probe_proxy(proxy_url)
        except Exception as exc:  # noqa: BLE001
            ok, message = False, f"代理测试异常：{exc}"
        try:
            self._proxy_bridge.finished.emit(bool(ok), str(message))
        except RuntimeError:
            pass

    def _on_proxy_probe_finished(self, ok: bool, message: str) -> None:
        self.proxy_test_result = (bool(ok), str(message))
        self.proxy_test_btn.setEnabled(True)
        self.proxy_result_label.setText(message)
        self.proxy_result_label.setStyleSheet(
            "color: #45D5A1;" if ok else "color: #F08A65;"
        )


class MarketDetailDialog(QDialog):
    """Show every connected market, its current state and calendar metadata."""

    STATUS_LABELS = {
        "open": "开市",
        "closed": "休市",
        "benchmark": "定价日",
        "expired": "数据过期",
        "unknown": "未覆盖",
    }

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("全球市场开闭市详情")
        self.resize(1180, 520)
        layout = QVBoxLayout(self)
        title = QLabel(
            "<b>全球市场开闭市与数据覆盖</b><br>"
            "仅包含已接入市场；时间显示为北京时间。"
            "LBMA 为场外/基准定价市场，不表示交易所统一开闭市。"
        )
        title.setWordWrap(True)
        layout.addWidget(title)

        infos = list_markets()
        warnings = []
        for info in infos:
            market_id = str(info.get("id") or "")
            if not market_id:
                continue
            status = market_coverage_status(market_id, date.today())
            if status["level"] != "ok":
                if status["level"] == "expired":
                    warnings.append(f"{market_id} 已过期（覆盖至 {status['coverage_end']}）")
                else:
                    warnings.append(
                        f"{market_id} 剩余 {status['days_left']} 天（覆盖至 {status['coverage_end']}）"
                    )
        self.summary_label = QLabel(
            "覆盖提醒：" + "；".join(warnings)
            if warnings
            else "所有已接入市场的日历都在覆盖期内。"
        )
        self.summary_label.setWordWrap(True)
        self.summary_label.setStyleSheet("color: #F08A65;" if warnings else "")
        layout.addWidget(self.summary_label)

        self.table = QTableWidget(0, 8, self)
        self.table.setHorizontalHeaderLabels(
            [
                "市场",
                "状态",
                "本地时间",
                "说明",
                "下一变化（北京时间）",
                "数据覆盖",
                "更新",
                "来源",
            ]
        )
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table, 1)
        self.note_label = QLabel(
            "来源列可横向滚动查看；悬停“市场”可查看来源网址。"
        )
        self.note_label.setWordWrap(True)
        layout.addWidget(self.note_label)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.refresh_button = QPushButton("刷新")
        self.close_button = QPushButton("关闭")
        self.refresh_button.clicked.connect(self.refresh)
        self.close_button.clicked.connect(self.accept)
        buttons.addWidget(self.refresh_button)
        buttons.addWidget(self.close_button)
        layout.addLayout(buttons)
        self.refresh()

    def refresh(self) -> None:
        infos = list_markets()
        info_by_id = {str(info.get("id") or ""): info for info in infos}
        statuses = market_statuses()
        self.table.setRowCount(len(statuses))
        for row, status in enumerate(statuses):
            info = info_by_id.get(status.market_id, {})
            name = MARKET_SHORT_NAMES.get(status.market_id, status.name)
            status_label = self.STATUS_LABELS.get(status.status, status.status)
            local = status.local_datetime.strftime("%Y-%m-%d %H:%M")
            description_parts: list[str] = []
            if status.kind == "benchmark":
                auctions = info.get("auction_times") or []
                times = "/".join(
                    str(item.get("time") or "") for item in auctions if isinstance(item, dict)
                )
                description_parts.append(f"基准定价 {times}".strip())
            if status.session_label and status.kind != "benchmark":
                description_parts.append(status.session_label)
            if status.holiday_name:
                description_parts.append(status.holiday_name)
            if status.status == "expired" and status.coverage_end is not None:
                description_parts.append(
                    f"覆盖截止 {status.coverage_end.isoformat()}"
                )
            if status.next_change is not None:
                action = (
                    "定价"
                    if status.kind == "benchmark"
                    else ("休市" if status.status == "open" else "开市")
                )
                next_text = (
                    f"{action} "
                    + status.next_change.astimezone(BEIJING_TZ).strftime("%m-%d %H:%M")
                )
            else:
                next_text = "—"
            coverage = info.get("coverage", ["", ""])
            coverage_text = (
                f"{coverage[0]} ~ {coverage[1]}"
                if isinstance(coverage, list) and len(coverage) == 2
                else "—"
            )
            values = [
                f"{name}（{status.market_id}）",
                status_label,
                f"{local}（{status.timezone_name}）",
                " · ".join(description_parts) or "—",
                next_text,
                coverage_text,
                str(info.get("updated_at") or status.updated_at or "—"),
                str(info.get("source") or status.source or "—"),
            ]
            for column, text in enumerate(values):
                item = QTableWidgetItem(text)
                if column in (1,):
                    item.setForeground(
                        QColor(
                            "#31BD8D"
                            if status.status == "open"
                            else "#F08A65"
                            if status.status in ("expired", "unknown")
                            else "#E7BF6B"
                            if status.status == "benchmark"
                            else "#F5F0E5"
                        )
                    )
                if column == 0:
                    item.setToolTip(
                        "\n".join(str(url) for url in info.get("source_urls", []))
                        or str(info.get("source") or "")
                    )
                self.table.setItem(row, column, item)
        self.table.resizeColumnsToContents()


class HistoryDialog(QDialog):
    """展示多日行情摘要与到价提醒历史，可导出 CSV。"""

    def __init__(
        self,
        parent=None,
        rows: list[dict] | None = None,
        alert_text: str = "",
        *,
        on_export_prices=None,
        on_export_alerts=None,
    ) -> None:
        super().__init__(parent)
        rows = list(rows or [])
        self.setWindowTitle("历史与导出")
        self.setModal(True)
        self.resize(740, 560)
        layout = QVBoxLayout(self)
        header = QLabel(
            "<b>多日行情摘要与到价提醒记录</b><br>"
            "行情摘要按北京时间自然日保存最近 90 天；提醒历史保留最近 200 条。"
        )
        header.setWordWrap(True)
        layout.addWidget(header)

        tabs = QTabWidget(self)
        self.trend_chart = HistoryTrendChart(rows, self)
        tabs.addTab(self.trend_chart, "多日走势")
        self.price_table = QTableWidget(0, 7)
        self.price_table.setHorizontalHeaderLabels(
            ["日期", "开盘", "最高", "最低", "收盘", "样本", "较前日"]
        )
        self.price_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.price_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.price_table.verticalHeader().setVisible(False)
        self.price_table.horizontalHeader().setStretchLastSection(True)
        self.price_table.setRowCount(len(rows))
        for row_index, row in enumerate(rows):
            change = row.get("change_pct")
            change_text = "—" if change is None else f"{float(change):+.2f}%"
            values = [
                str(row.get("date", "")),
                f"¥{float(row.get('open', 0.0)):.2f}",
                f"¥{float(row.get('high', 0.0)):.2f}",
                f"¥{float(row.get('low', 0.0)):.2f}",
                f"¥{float(row.get('close', 0.0)):.2f}",
                str(int(row.get("samples", 0))),
                change_text,
            ]
            for column, text in enumerate(values):
                item = QTableWidgetItem(text)
                if column > 0:
                    item.setTextAlignment(
                        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                    )
                self.price_table.setItem(row_index, column, item)
        self.price_table.resizeColumnsToContents()
        tabs.addTab(self.price_table, f"多日行情（{len(rows)}）")

        self.alert_view = QPlainTextEdit()
        self.alert_view.setReadOnly(True)
        self.alert_view.setPlainText(alert_text or "暂无触发记录。")
        tabs.addTab(self.alert_view, "到价提醒")
        layout.addWidget(tabs, 1)

        bottom = QHBoxLayout()
        self.export_prices_btn = QPushButton("导出行情 CSV…")
        self.export_prices_btn.setEnabled(bool(rows) and on_export_prices is not None)
        if on_export_prices is not None:
            self.export_prices_btn.clicked.connect(lambda: on_export_prices())
        bottom.addWidget(self.export_prices_btn)
        self.export_alerts_btn = QPushButton("导出提醒 CSV…")
        self.export_alerts_btn.setEnabled(
            bool(alert_text and alert_text != "暂无触发记录。")
            and on_export_alerts is not None
        )
        if on_export_alerts is not None:
            self.export_alerts_btn.clicked.connect(lambda: on_export_alerts())
        bottom.addWidget(self.export_alerts_btn)
        bottom.addStretch(1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        bottom.addWidget(buttons)
        layout.addLayout(bottom)
