"""应用控制器：菜单、托盘、快捷键与行情调度。"""

from __future__ import annotations

import logging
import html
import os
import shutil
import sys
import tempfile
import threading
import time
import traceback
from datetime import datetime, timedelta, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path

from PySide6.QtCore import (
    QObject,
    QPoint,
    QLockFile,
    QTimer,
    Qt,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QDesktopServices,
    QGuiApplication,
    QKeySequence,
    QShortcut,
)
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QMenu,
    QMessageBox,
    QProgressDialog,
    QSystemTrayIcon,
)

from . import APP_DISPLAY_NAME, __version__
from .icons import make_app_icon
from .history_ui import HistoryActionsMixin
from .calendar_update import (
    CalendarBridge,
    CalendarUpdateMixin,
    calendar_order,
    fetch_remote_calendar,
    fetch_remote_calendar_signature,
    verify_remote_calendar_signature,
)
from .global_markets import (
    configure_market_override_dir,
    list_markets,
    market_coverage_warnings,
    market_events,
    market_order,
    market_statuses,
)
from .market_calendar_update import (
    MarketCalendarBridge,
    MarketCalendarUpdateMixin,
)
from .hotkeys import (
    HOTKEY_CLICK_THROUGH_ID,
    HOTKEY_TOGGLE_WINDOW_ID,
    GlobalHotkeyManager,
)
from .notify import show_windows_toast
from .netcheck import is_valid_proxy_url
from .settings_actions import SettingsActionsMixin
from .dialogs import (
    AlertDialog,
    DataInfoDialog,
    MarketDetailDialog,
    ReferenceParamsDialog,
    SettingsDialog,
)
from .market_calendar_dialog import MarketCalendarDialog
from .diagnostics import export_diagnostics_bundle
from .market import (
    BEIJING_TZ,
    DAY_BAND_END,
    MarketFeed,
    MORNING_GAP_END,
    NIGHT_BAND_END,
    PRIMARY_SOURCE,
    Snapshot,
    classify_market_state,
    market_session_open,
    now_beijing,
    session_slot,
    unified_slot_x,
)
from .reference import (
    DEFAULT_REFERENCE_PRODUCT,
    REFERENCE_PRODUCTS,
    IntlReference,
    PremiumTracker,
    UnifiedChartData,
    build_reference_estimate,
    fetch_reference_history_provider,
    format_quote_age,
    get_reference_product,
    quote_ages,
)
from .settings import (
    ALLOWED_ALPHAS,
    ALLOWED_DISPLAY_MODES,
    ALLOWED_INTERVALS,
    ALLOWED_MARKET_ALERT_LEAD,
    ALL_MARKET_ALERT_EVENTS,
    DISPLAY_MODE_FULL,
    DISPLAY_MODE_MINIMAL,
    MINIMAL_ALPHAS,
    Settings,
    SettingsStore,
    _atomic_write_text,
    autostart_supported,
    is_autostart_enabled,
    set_autostart,
)
from .trading_calendar import (
    calendar_covers,
    calendar_status,
    is_trading_holiday,
    parse_calendar_text,
    reload_calendar,
)
from .update_ui import UpdateActionsMixin
from .updater import (
    GITHUB_REPO,
    UPDATE_KEY_ID,
    UpdateInfo,
    consume_update_notice,
    mark_update_ready,
)
from . import theme
from .window import OverlayWindow

log = logging.getLogger(__name__)

STATE_LABELS = {
    "trading": "交易中",
    "waiting": "等待开盘",
    "closed": "休市",
    "offline": "连接中断",
    "loading": "连接中",
    "estimate": "参考估算",
}

DISPLAY_MODE_LABELS = {
    DISPLAY_MODE_FULL: "完整卡片",
    DISPLAY_MODE_MINIMAL: "仅保留数字和折线",
}

ALPHA_LABELS = {
    0.70: "清透 70%",
    0.82: "均衡 82%（推荐）",
    0.92: "沉稳 92%",
    1.00: "不透明 100%",
}

MINIMAL_ALPHA_LABELS = {
    0.00: "全透明 0%",
    0.20: "淡底 20%",
    0.40: "半透 40%",
    0.60: "沉稳 60%",
}

# 休市/周末轮询放慢（秒），避免无意义刷新；交易恢复或手动刷新立即恢复。
CLOSED_REFRESH_SECONDS = 30
WEEKEND_CLOSED_REFRESH_SECONDS = 60
# 有启用的到价提醒时至少保持 10 秒轮询，保证提醒响应。
ALERT_REFRESH_SECONDS = 10
# 长假（休市间隔超过该小时数）可选“近期估算”独立视图，避免点被压成一条线。
LONG_HOLIDAY_GAP_HOURS = 72
RECENT_ESTIMATE_HOURS = 6
HISTORY_CACHE_TTL_SECONDS = 12 * 3600
MAX_ALERT_HISTORY = 200

ABOUT_HTML = """
<div style="min-width: 360px; color: #EDE7D9;">
<p style="margin-top:0;"><b>金脉 GoldPulse</b> · AU9999 金价桌面悬浮窗 v__VERSION__</p>
<p><b>行情品种</b>　上海黄金交易所 Au99.99 现货（合约代码 AU9999）<br>
<b>报价单位</b>　人民币元 / 克</p>
<p><b>实时价格</b>　默认主源为上金所官网分时 + 新浪 gds_AU9999 快照（避开东方财富 IP 限流），
每 10 秒刷新一次：新浪快照提供最新价/最高/最低，上金所官网分时每 120 秒补全走势折线。
主源缺少分时或不可用时，依次尝试东方财富实时与分钟线备用源（页脚标注“备用源”），
备用源失败后冷却 5 分钟。所有行情源都失败时才显示“连接中断”，并按指数退避重试，最长 60 秒一次。
休市/周末自动把轮询放慢到 30/60 秒，恢复交易、手动刷新或启用中的到价提醒会立即恢复较快的刷新。</p>
<p><b>交易日口径</b>　前一自然日 20:00 夜盘开盘至当日 15:30 日盘收盘（周末、法定节假日休市）。
内置上金所 2026–2027 年节假日休市日历（holidays.json，含节前无夜市日）；默认启动后及每日自动检查远端签名日历，
  也可在“市场与日历 → 数据与更新”中手动检查更新或从高级区导入本地日历，
日历过期或无效会明确提示并出现在诊断信息中；超出日历且未更新时按行情 5 分钟未更新兜底。
“交易日最高 / 最低”取该交易时段内快照与分时数据的价格极值。</p>
<p><b>价格走势</b>　当日 20:00 → 次日 02:30、09:00 → 15:30 的分钟价格折线，
横轴会压缩 02:30–09:00 的休市时间；鼠标悬停可查看任意时点价格。</p>
<p><b>休市跟踪积存金参考</b>　默认开启。AU9999 休市或行情停更时，自动改用
“伦敦金现中间价 × 离岸人民币中间价 ÷ 31.1034768 + 动态国内溢价中位数”估算积存金参考价，
并给出参考区间（通用 4 元/克起，工行/浙商 5 元/克起；溢价越不稳定、报价越陈旧区间自动越宽）；
参考价同时给出参考买入/参考卖出（中间价 ± 点差/2）；“参考设置 → 参考参数”可调整当前品种的点差、溢价偏移和区间带宽。
界面明确标注“参考估算/估算”。行情延迟时显示“行情延迟参考/延迟估算”，与真正休市区分；
AU9999 恢复报价后自动切回。国内溢价在日盘/夜盘分别统计，样本超过 24 小时失效，开盘后前 10 分钟样本仅在无其他样本时兜底。
休市走势图与实盘共用同一交易日时间轴（20:00–02:30 夜盘、09:00–15:30 日盘），
休市估算以虚线画在 02:30–09:00 或 15:30–20:00 的休市带里，并自动回补休市以来的分钟历史；
回补失败或缺失时明确画出断点，不把断点连成连续虚线。页脚会显示“回补中… / 缓存历史 / 仅实时估算 / 每 N 秒刷新”状态，
报价陈旧时显示“金价延迟/汇率延迟/报价延迟”。历史回补以新浪为主、东方财富为备用，最近成功的回补序列短时缓存。
长假期间可在“参考设置 → 长假图表用近期估算”切换独立近期视图（只显示最近 6 小时）。
行情延迟估算按真实时间画在对应交易时段。国际金与汇率以新浪为主源，失败时依次切换
gold-api + 东方财富 USDCNH / 腾讯实时 USD/CNY / open.er-api（前两者为实时备用，最后为日频兜底），
备用源时价格旁显示“估算·备用”，精简模式也画明白胶囊，悬停可看两个报价时间与年龄。
右键菜单 →“参考设置 → 参考品种”可选通用/工行/浙商；
该价格不接入银行私有报价，
银行实际买卖价以银行页面为准；日内估算不单独叠加利率项。</p>
<p><b>到价提醒</b>　右键菜单 →“到价提醒 → 设置到价提醒…”，可同时设置上限到价、下限到价和百分比变动提醒；
按当前展示价格（AU9999 现价或参考估算价）判断，触发后托盘通知（点击通知显示悬浮窗）并记录最近触发历史。
未开启“重复提醒”时目标触发一次后清除；重复提醒需要回落/反向重新布防（百分比以触发价为新基准）。
支持静音通知、暂停提醒检查；暂停时不再检查也不保持快速轮询。提醒与历史保存在 settings.json，重启后继续有效。</p>
<p><b>显示模式与背景透明度</b>　右键菜单 →“显示模式”可选“完整卡片”或“仅保留数字和折线”。
完整卡片模式在“背景不透明度”中选择清透 70% / 均衡 82% / 沉稳 92% / 不透明 100%；
仅保留数字和折线模式隐藏标题、页脚、坐标轴和卡片阴影，只保留最新价、涨跌、最高/最低与分时线，窗口约 300×126 像素，
并在“精简背景透明度”中选择全透明 0%（默认）/ 淡底 20% / 半透 40% / 沉稳 60%（背景绘制为圆角半透明面板）。
两种模式分别保存自己的背景透明度、互不影响，菜单只显示当前模式对应的透明度选项；
卡片缩放到 85% 以下时会隐藏 00:00 与右端 20:00 次要刻度；估算徽标在精简模式下也绘制胶囊并在报价陈旧时变为警示色。
拖动和右键菜单仍然可用，切回“完整卡片”即可恢复带标题和页脚的完整布局。</p>
<p><b>贴边与诊断</b>　拖动到屏幕边缘 8 像素内会吸附；切换显示模式或缩放时，原来贴住的右/下/左/上边会保持贴边。
“数据说明”显示当前数据源状态、上次成功时间、日历覆盖年份和参考参数来源，并带“复制诊断信息”按钮（菜单也有“复制诊断信息”）。</p>
<p style="color:#98A39E;">行情数据来源于公开接口，可能存在延迟或中断，仅供信息参考，
不构成任何投资或交易建议。</p>
<p style="color:#98A39E; margin-bottom:0;">交互：拖动卡片移动 · 拖动右下角手柄调节大小（75%–175%）· 右键打开菜单 ·
双击托盘图标显示/隐藏 · F5 立即刷新</p>
</div>
""".replace("__VERSION__", __version__)


class FeedBridge(QObject):
    snapshot_ready = Signal(object)
    fetch_failed = Signal(str)
    fetch_started = Signal()
    reference_ready = Signal(object)
    reference_failed = Signal(str)
    history_ready = Signal(object)
    history_failed = Signal(str)


class UpdateBridge(QObject):
    checked = Signal(object)
    check_failed = Signal(str)
    progress = Signal(int, int)
    downloaded = Signal(object, object)
    download_failed = Signal(str)


class GoldPulseController(
    UpdateActionsMixin,
    CalendarUpdateMixin,
    MarketCalendarUpdateMixin,
    HistoryActionsMixin,
    SettingsActionsMixin,
    QObject,
):
    proxy_probe_finished = Signal(bool, str)

    def __init__(
        self,
        app: QApplication,
        store: SettingsStore | None = None,
        *,
        start_feed: bool = True,
        show_window: bool = True,
    ) -> None:
        super().__init__(app)
        self.app = app
        self.store = store or SettingsStore()
        self.settings: Settings = self.store.load()
        configure_market_override_dir(self.store.home / "market_calendars")
        self._proxy_env_vars: set[str] = set()
        self._apply_proxy_env()
        if autostart_supported():
            self.settings.autostart = is_autostart_enabled()
        reload_calendar(
            user_path=self.store.home / "holidays.json", prefer_newer=True
        )

        self.window = OverlayWindow(self.settings)
        self.window.position_changed.connect(self._on_position_changed)
        self.window.menu_requested.connect(self._show_menu_at)
        self.window.close_requested.connect(self._on_close_requested)
        self.window.scale_changed.connect(self._on_scale_changed)

        self.bridge = FeedBridge()
        self.feed = MarketFeed(self.bridge, interval=self.settings.refresh_seconds)
        self.feed.set_reference_enabled(self.settings.offhours_reference)
        self.bridge.snapshot_ready.connect(self._on_snapshot)
        self.bridge.fetch_failed.connect(self._on_fetch_failed)
        self.bridge.fetch_started.connect(self._on_fetch_started)
        self.bridge.reference_ready.connect(self._on_reference)
        self.bridge.reference_failed.connect(self._on_reference_failed)
        self.bridge.history_ready.connect(self._on_reference_history)
        self.bridge.history_failed.connect(self._on_reference_history_failed)
        self.update_bridge = UpdateBridge()
        self.update_bridge.checked.connect(self._on_update_checked)
        self.update_bridge.check_failed.connect(self._on_update_check_failed)
        self.update_bridge.progress.connect(self._on_update_progress)
        self.update_bridge.downloaded.connect(self._on_update_downloaded)
        self.update_bridge.download_failed.connect(self._on_update_download_failed)
        self.calendar_bridge = CalendarBridge()
        self.calendar_bridge.checked.connect(self._on_calendar_check_checked)
        self.calendar_bridge.failed.connect(self._on_calendar_check_failed)
        self.market_calendar_bridge = MarketCalendarBridge()
        self.market_calendar_bridge.checked.connect(
            self._on_market_calendar_checked
        )
        self.market_calendar_bridge.failed.connect(
            self._on_market_calendar_check_failed
        )
        self.proxy_probe_finished.connect(self._on_proxy_probe_finished)

        self._snapshot: Snapshot | None = None
        self._ready = False
        self._offline = False
        self._fetching = False
        self._state = "loading"
        self._quitting = False
        self._shutdown_done = False
        self._last_cache_key: tuple | None = None
        self._last_cache_save = 0.0
        self._reference: IntlReference | None = None
        self._premium_tracker = PremiumTracker()
        self._reference_points: list[tuple[str, float]] = []
        self._estimate_active = False
        self._last_synced_at: str | None = None
        self._last_ref_save = 0.0
        self._reference_failed_logged = False
        self._history_thread: threading.Thread | None = None
        self._last_history_request = 0.0
        self._backfill_loaded = False
        self._estimate_gap: tuple[str, datetime, datetime] | None = None
        self._estimate_gap_key: str | None = None
        self._estimate_reason_active: str | None = None
        self._backfill_state = "done"
        self._history_from_cache = False
        self._history_provider = ""
        self._cached_history: list[tuple[str, float]] = []
        self._cached_history_saved_at = 0.0
        self._cached_history_provider = ""
        self._last_alert_message: str | None = None
        self._effective_interval = int(self.settings.refresh_seconds)
        self._displayed_refresh_seconds = int(self.settings.refresh_seconds)
        self._last_snapshot_ok_at = ""
        self._last_reference_ok_at = ""
        self._calendar_warned = False
        self._calendar_center_checking = False
        self._calendar_center_pending_start = False
        self._suppress_calendar_notifications = False
        self._calendar_center_before: tuple[
            tuple[str, str], dict[str, tuple[str, str, str]]
        ] | None = None
        self._global_calendar_warning_signature: tuple[str, ...] = ()
        self._global_calendar_warning_day: object | None = None
        self._market_alert_next_at = 0.0
        self._last_diagnostics = ""
        self._update_available: UpdateInfo | None = None
        self._update_checking = False
        self._update_check_silent = True
        self._update_downloading = False
        self._update_thread: threading.Thread | None = None
        self._update_download_thread: threading.Thread | None = None
        self._download_cancel = threading.Event()
        self._progress_dialog: QProgressDialog | None = None
        self._last_update_check_at = ""
        self._last_update_error = ""
        self._last_update_download_path: Path | None = None
        self._update_check_etag = ""
        self._startup_update_notice = None
        self._calendar_checking = False
        self._calendar_check_silent = True
        self._calendar_check_thread: threading.Thread | None = None
        self._calendar_check_etag = ""
        self._market_calendar_checking = False
        self._market_calendar_check_silent = True
        self._market_calendar_check_thread: threading.Thread | None = None
        self._snooze_resume_pending = False
        self._proxy_testing = False
        self._hotkey_manager: GlobalHotkeyManager | None = None
        self._hotkeys_registered: dict[int, str] = {}
        self._init_price_history()
        self._load_reference_state()

        self.tray: QSystemTrayIcon | None = None
        self._build_menu()
        self._setup_tray()
        self._apply_initial_state()
        self._setup_shortcuts()
        self._setup_global_hotkeys()

        self.window.card.refresh_btn.clicked.connect(self.refresh_now)
        self.window.card.menu_btn.clicked.connect(self._show_menu_from_button)

        self.app.aboutToQuit.connect(self._on_about_to_quit)
        try:
            self.app.screenAdded.connect(self._on_screens_changed)
            self.app.screenRemoved.connect(self._on_screens_changed)
            self.app.primaryScreenChanged.connect(self._on_screens_changed)
        except Exception:  # pragma: no cover - 不同平台信号差异
            log.debug("无法连接屏幕变化信号", exc_info=True)

        cached = self.store.load_cache()
        if cached is not None:
            self._snapshot = cached
            self.window.card.apply_snapshot(cached, "loading")
            self._state = "loading"
            self.window.card.set_state("loading")
        else:
            self.window.card.set_empty("loading")
            self._state = "loading"

        self._reconcile_mode(force_normal=False)
        self._sync_menu_checks()
        if show_window:
            self.show_window()
        if start_feed:
            self.feed.start()
        self._sync_pulse()
        self._update_tray_tooltip()
        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(1000)
        self._tick_timer.timeout.connect(self._on_tick)
        self._tick_timer.start()
        self._warn_calendar_if_needed()
        self._warn_global_calendar_if_needed()
        if start_feed and self.settings.auto_check_updates:
            QTimer.singleShot(2500, self._auto_check_updates)
        self._setup_calendar_auto_update(start_feed)
        self._setup_market_calendar_auto_update(start_feed)
        try:
            self._startup_update_notice = consume_update_notice(
                self.store.home, __version__
            )
            if (
                self._startup_update_notice is not None
                and self._startup_update_notice.kind == "success"
            ):
                mark_update_ready(self.store.home, __version__)
        except OSError as exc:
            log.warning("无法处理更新状态文件: %s", exc)
        if self._startup_update_notice is not None and start_feed:
            QTimer.singleShot(800, self._display_update_notice)
        if start_feed:
            QTimer.singleShot(10000, self._cleanup_update_artifacts)

    # ------------------------------------------------------------------
    # 菜单与托盘
    # ------------------------------------------------------------------
    @staticmethod
    def _style_menu(menu: QMenu) -> None:
        menu.setStyleSheet(theme.MENU_QSS)
        menu.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        menu.setWindowFlags(
            menu.windowFlags()
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint
        )

    def _build_menu(self) -> None:
        self.menu = QMenu(self.window)
        self._style_menu(self.menu)

        self.act_refresh = QAction("立即刷新", self.menu)
        self.act_refresh.triggered.connect(self.refresh_now)
        self.menu.addAction(self.act_refresh)

        self.act_hide = QAction("隐藏到托盘", self.menu)
        self.act_hide.setToolTip("全局快捷键 Ctrl+Alt+H 显示/隐藏")
        self.act_hide.triggered.connect(self.hide_window)
        self.menu.addAction(self.act_hide)

        self.act_settings = QAction("设置中心…", self.menu)
        self.act_settings.triggered.connect(self._on_settings_center_triggered)
        self.menu.addAction(self.act_settings)

        self.act_market_calendar = QAction("市场与日历…", self.menu)
        self.act_market_calendar.triggered.connect(
            self._on_market_calendar_center_triggered
        )
        self.menu.addAction(self.act_market_calendar)

        self.settings_menu = self.menu.addMenu("设置管理")
        self._style_menu(self.settings_menu)
        self.act_export_settings = QAction("导出设置…", self.settings_menu)
        self.act_export_settings.triggered.connect(self._on_export_settings_triggered)
        self.settings_menu.addAction(self.act_export_settings)
        self.act_import_settings = QAction("导入设置…", self.settings_menu)
        self.act_import_settings.triggered.connect(self._on_import_settings_triggered)
        self.settings_menu.addAction(self.act_import_settings)
        self.act_reset_settings = QAction("恢复默认设置…", self.settings_menu)
        self.act_reset_settings.triggered.connect(self._on_reset_settings_triggered)
        self.settings_menu.addAction(self.act_reset_settings)
        self.act_test_proxy = QAction("测试当前代理连接…", self.settings_menu)
        self.act_test_proxy.triggered.connect(self._on_test_proxy_triggered)
        self.settings_menu.addAction(self.act_test_proxy)
        self.menu.addSeparator()

        self.act_top = QAction("始终置顶", self.menu)
        self.act_top.setCheckable(True)
        self.act_top.triggered.connect(self._on_top_triggered)
        self.menu.addAction(self.act_top)

        self.act_lock = QAction("锁定位置与大小", self.menu)
        self.act_lock.setCheckable(True)
        self.act_lock.triggered.connect(self._on_lock_triggered)
        self.menu.addAction(self.act_lock)

        self.act_click_through = QAction("点击穿透", self.menu)
        self.act_click_through.setToolTip(
            "全局快捷键 Ctrl+Alt+X；开启后也可从系统托盘菜单关闭"
        )
        self.act_click_through.setCheckable(True)
        self.act_click_through.triggered.connect(self._on_click_through_triggered)
        self.menu.addAction(self.act_click_through)

        self.act_reset_scale = QAction("恢复默认大小", self.menu)
        self.act_reset_scale.triggered.connect(self._on_reset_scale)
        self.menu.addAction(self.act_reset_scale)

        self.reference_menu = self.menu.addMenu("参考设置")
        self._style_menu(self.reference_menu)

        self.act_offhours = QAction("休市跟踪积存金参考", self.reference_menu)
        self.act_offhours.setCheckable(True)
        self.act_offhours.triggered.connect(self._on_offhours_toggled)
        self.reference_menu.addAction(self.act_offhours)

        self.product_menu = self.reference_menu.addMenu("参考品种")
        self._style_menu(self.product_menu)
        self.reference_product_group = QActionGroup(self)
        self.reference_product_group.setExclusive(True)
        self.reference_product_actions: dict[str, QAction] = {}
        for key, product in REFERENCE_PRODUCTS.items():
            label = product.label + ("（推荐）" if key == DEFAULT_REFERENCE_PRODUCT else "")
            action = QAction(label, self.product_menu)
            action.setCheckable(True)
            action.setData(key)
            self.reference_product_group.addAction(action)
            self.product_menu.addAction(action)
            self.reference_product_actions[key] = action
        self.reference_product_group.triggered.connect(self._on_reference_product_triggered)

        self.act_reference_params = QAction("参考参数…", self.reference_menu)
        self.act_reference_params.triggered.connect(self._on_reference_params_triggered)
        self.reference_menu.addAction(self.act_reference_params)

        self.act_reset_reference_params = QAction("恢复参考预设参数", self.reference_menu)
        self.act_reset_reference_params.triggered.connect(
            self._on_reset_reference_params_triggered
        )
        self.reference_menu.addAction(self.act_reset_reference_params)

        self.act_recent_estimate = QAction("长假图表用近期估算", self.reference_menu)
        self.act_recent_estimate.setCheckable(True)
        self.act_recent_estimate.triggered.connect(self._on_recent_estimate_toggled)
        self.reference_menu.addAction(self.act_recent_estimate)
        self.act_import_calendar = QAction("导入休市日历…", self.reference_menu)
        self.act_import_calendar.triggered.connect(self._on_import_calendar_triggered)

        self.act_restore_calendar = QAction("恢复内置休市日历", self.reference_menu)
        self.act_restore_calendar.triggered.connect(self._on_restore_calendar_triggered)

        self.act_fetch_calendar = QAction("从 GitHub 更新休市日历…", self.reference_menu)
        self.act_fetch_calendar.triggered.connect(self._on_fetch_calendar_triggered)

        self.act_market_detail = QAction("市场开闭市详情…", self.reference_menu)
        self.act_market_detail.triggered.connect(self._on_market_detail_triggered)

        self.act_fetch_market_calendars = QAction(
            "检查全球市场日历更新", self.reference_menu
        )
        self.act_fetch_market_calendars.triggered.connect(
            self._on_fetch_market_calendars_triggered
        )

        self.act_auto_update_calendar = QAction(
            "启动时自动更新休市与市场日历", self.reference_menu
        )
        self.act_auto_update_calendar.setCheckable(True)
        self.act_auto_update_calendar.setToolTip(
            "启动后及每 24 小时检查上金所休市日历与全球市场日历；仅当远端更新且 RSA 验签通过时自动应用"
        )
        self.act_auto_update_calendar.triggered.connect(
            self._on_auto_update_calendar_toggled
        )

        self.history_menu = self.menu.addMenu("历史与导出")
        self._style_menu(self.history_menu)
        self.act_history = QAction("历史记录（多日行情 / 提醒）…", self.history_menu)
        self.act_history.triggered.connect(self._on_history_triggered)
        self.history_menu.addAction(self.act_history)
        self.act_export_price_history = QAction("导出多日行情 CSV…", self.history_menu)
        self.act_export_price_history.triggered.connect(self._on_export_price_history)
        self.history_menu.addAction(self.act_export_price_history)
        self.act_export_alert_history = QAction("导出提醒记录 CSV…", self.history_menu)
        self.act_export_alert_history.triggered.connect(self._on_export_alert_history)
        self.history_menu.addAction(self.act_export_alert_history)

        self.alert_menu = self.menu.addMenu("到价提醒")
        self._style_menu(self.alert_menu)

        self.act_set_alert = QAction("设置到价提醒…", self.alert_menu)
        self.act_set_alert.triggered.connect(self._on_set_alert_triggered)
        self.alert_menu.addAction(self.act_set_alert)

        self.act_clear_alert = QAction("清除到价提醒", self.alert_menu)
        self.act_clear_alert.triggered.connect(self._on_clear_alert_triggered)
        self.alert_menu.addAction(self.act_clear_alert)
        self.alert_menu.addSeparator()

        self.act_alert_repeat = QAction("重复提醒（需回落/反向重新布防）", self.alert_menu)
        self.act_alert_repeat.setCheckable(True)
        self.act_alert_repeat.triggered.connect(self._on_alert_repeat_toggled)
        self.alert_menu.addAction(self.act_alert_repeat)

        self.act_alert_muted = QAction("静音通知（仍记录历史）", self.alert_menu)
        self.act_alert_muted.setCheckable(True)
        self.act_alert_muted.triggered.connect(self._on_alert_muted_toggled)
        self.alert_menu.addAction(self.act_alert_muted)

        self.act_alert_paused = QAction("暂停提醒检查", self.alert_menu)
        self.act_alert_paused.setCheckable(True)
        self.act_alert_paused.triggered.connect(self._on_alert_paused_toggled)
        self.alert_menu.addAction(self.act_alert_paused)

        self.act_alert_snooze_1h = QAction("暂停提醒 1 小时", self.alert_menu)
        self.act_alert_snooze_1h.triggered.connect(self._on_alert_snooze_1h)
        self.alert_menu.addAction(self.act_alert_snooze_1h)

        self.act_alert_snooze_morning = QAction("暂停提醒至明早 9:00", self.alert_menu)
        self.act_alert_snooze_morning.triggered.connect(self._on_alert_snooze_morning)
        self.alert_menu.addAction(self.act_alert_snooze_morning)

        self.act_alert_snooze_clear = QAction("恢复提醒检查", self.alert_menu)
        self.act_alert_snooze_clear.triggered.connect(self._on_alert_snooze_clear)
        self.alert_menu.addAction(self.act_alert_snooze_clear)
        self.alert_menu.addSeparator()

        self.act_alert_history = QAction("最近触发记录…", self.alert_menu)
        self.act_alert_history.triggered.connect(self._on_alert_history_triggered)
        self.alert_menu.addAction(self.act_alert_history)

        self.act_clear_alert_history = QAction("清除提醒历史", self.alert_menu)
        self.act_clear_alert_history.triggered.connect(self._on_clear_alert_history_triggered)
        self.alert_menu.addAction(self.act_clear_alert_history)

        self.act_autostart = QAction("开机自启", self.menu)
        self.act_autostart.setCheckable(True)
        self.act_autostart.setVisible(autostart_supported())
        self.act_autostart.triggered.connect(self._on_autostart_triggered)
        self.menu.addAction(self.act_autostart)
        self.menu.addSeparator()

        self.interval_menu = self.menu.addMenu("刷新间隔")
        self._style_menu(self.interval_menu)
        self.interval_group = QActionGroup(self)
        self.interval_group.setExclusive(True)
        self.interval_actions: dict[int, QAction] = {}
        for seconds in ALLOWED_INTERVALS:
            label = f"{seconds} 秒" + ("（推荐）" if seconds == 10 else "")
            action = QAction(label, self.interval_menu)
            action.setCheckable(True)
            action.setData(seconds)
            self.interval_group.addAction(action)
            self.interval_menu.addAction(action)
            self.interval_actions[seconds] = action
        self.interval_group.triggered.connect(self._on_interval_triggered)

        self.display_menu = self.menu.addMenu("显示模式")
        self._style_menu(self.display_menu)
        self.display_group = QActionGroup(self)
        self.display_group.setExclusive(True)
        self.display_actions: dict[str, QAction] = {}
        for mode in ALLOWED_DISPLAY_MODES:
            action = QAction(DISPLAY_MODE_LABELS[mode], self.display_menu)
            action.setCheckable(True)
            action.setData(mode)
            self.display_group.addAction(action)
            self.display_menu.addAction(action)
            self.display_actions[mode] = action
        self.display_group.triggered.connect(self._on_display_mode_triggered)

        self.alpha_menu = self.menu.addMenu("背景不透明度")
        self._style_menu(self.alpha_menu)
        self.alpha_group = QActionGroup(self)
        self.alpha_group.setExclusive(True)
        self.alpha_actions: dict[float, QAction] = {}
        # 仅“完整卡片”模式显示：卡片背景不透明度。
        for alpha in ALLOWED_ALPHAS:
            action = QAction(ALPHA_LABELS[alpha], self.alpha_menu)
            action.setCheckable(True)
            action.setData(alpha)
            self.alpha_group.addAction(action)
            self.alpha_menu.addAction(action)
            self.alpha_actions[alpha] = action
        self.alpha_group.triggered.connect(self._on_alpha_triggered)

        self.minimal_alpha_menu = self.menu.addMenu("精简背景透明度")
        self._style_menu(self.minimal_alpha_menu)
        self.minimal_alpha_group = QActionGroup(self)
        self.minimal_alpha_group.setExclusive(True)
        self.minimal_alpha_actions: dict[float, QAction] = {}
        # 仅“仅保留数字和折线”模式显示：精简背景可选全透明或淡底/半透/沉稳。
        for alpha in MINIMAL_ALPHAS:
            action = QAction(MINIMAL_ALPHA_LABELS[alpha], self.minimal_alpha_menu)
            action.setCheckable(True)
            action.setData(alpha)
            self.minimal_alpha_group.addAction(action)
            self.minimal_alpha_menu.addAction(action)
            self.minimal_alpha_actions[alpha] = action
        self.minimal_alpha_group.triggered.connect(self._on_minimal_alpha_triggered)
        self.menu.addSeparator()

        self.update_menu = self.menu.addMenu("更新")
        self._style_menu(self.update_menu)

        self.act_check_update = QAction("检查更新…", self.update_menu)
        self.act_check_update.triggered.connect(self._on_check_update_triggered)
        self.update_menu.addAction(self.act_check_update)

        self.act_auto_check_updates = QAction("启动时检查更新", self.update_menu)
        self.act_auto_check_updates.setCheckable(True)
        self.act_auto_check_updates.triggered.connect(self._on_auto_check_updates_toggled)
        self.update_menu.addAction(self.act_auto_check_updates)

        self.act_open_releases = QAction("打开发布页", self.update_menu)
        self.act_open_releases.triggered.connect(self._on_open_releases_triggered)
        self.update_menu.addAction(self.act_open_releases)

        self.act_about = QAction("数据说明…", self.menu)
        self.act_about.triggered.connect(self._show_about)
        self.menu.addAction(self.act_about)

        self.act_copy_diagnostics = QAction("复制诊断信息", self.menu)
        self.act_copy_diagnostics.triggered.connect(self._on_copy_diagnostics)
        self.menu.addAction(self.act_copy_diagnostics)

        self.act_export_diagnostics = QAction("导出脱敏诊断包…", self.menu)
        self.act_export_diagnostics.triggered.connect(
            self._on_export_diagnostics_triggered
        )
        self.menu.addAction(self.act_export_diagnostics)

        self.act_open_log_dir = QAction("打开配置/日志目录", self.menu)
        self.act_open_log_dir.triggered.connect(self._open_log_dir)
        self.menu.addAction(self.act_open_log_dir)

        self.act_quit = QAction("退出", self.menu)
        self.act_quit.triggered.connect(self.quit)
        self.menu.addAction(self.act_quit)

        self.menu.aboutToShow.connect(self._sync_menu_checks)

    def _setup_tray(self) -> None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            log.info("系统托盘不可用，仅使用悬浮窗菜单")
            self.act_hide.setVisible(False)
            return
        tray = QSystemTrayIcon(make_app_icon(), self)
        tray.setToolTip("金脉 · AU9999")
        tray.setContextMenu(self.menu)
        tray.activated.connect(self._on_tray_activated)
        tray.messageClicked.connect(self._on_tray_message_clicked)
        tray.show()
        self.tray = tray

    def _setup_shortcuts(self) -> None:
        shortcut_refresh = QShortcut(QKeySequence("F5"), self.window)
        shortcut_refresh.setContext(Qt.ShortcutContext.WindowShortcut)
        shortcut_refresh.activated.connect(self.refresh_now)
        shortcut_refresh_ctrl = QShortcut(QKeySequence("Ctrl+R"), self.window)
        shortcut_refresh_ctrl.setContext(Qt.ShortcutContext.WindowShortcut)
        shortcut_refresh_ctrl.activated.connect(self.refresh_now)
        shortcut_quit = QShortcut(QKeySequence("Ctrl+Q"), self.window)
        shortcut_quit.setContext(Qt.ShortcutContext.WindowShortcut)
        shortcut_quit.activated.connect(self.quit)
        self._shortcuts = [shortcut_refresh, shortcut_refresh_ctrl, shortcut_quit]

    def _setup_global_hotkeys(self) -> None:
        if sys.platform != "win32" or self.app.platformName() == "offscreen":
            return
        manager = GlobalHotkeyManager(self.app)
        self._hotkey_manager = manager
        self._hotkeys_registered = manager.start(
            {
                HOTKEY_CLICK_THROUGH_ID: self._on_global_hotkey_click_through,
                HOTKEY_TOGGLE_WINDOW_ID: self._on_global_hotkey_toggle_window,
            }
        )
        if self._hotkeys_registered:
            log.info("全局热键状态: %s", manager.status_text())

    def _on_global_hotkey_click_through(self) -> None:
        self._on_click_through_triggered(not bool(self.settings.click_through))

    def _on_global_hotkey_toggle_window(self) -> None:
        self._toggle_window()

    def _sync_menu_checks(self) -> None:
        # 注意：不能逐个 block QAction 的信号，否则 QActionGroup 收不到成员
        # 的 changed 信号，互斥勾选会失效，出现“均衡始终选中/多项同时打勾”。
        # 这里只屏蔽 QActionGroup 的 triggered（避免触发业务处理），
        # 并把每个选项显式设为“选中/未选中”。
        self.interval_group.blockSignals(True)
        self.alpha_group.blockSignals(True)
        self.minimal_alpha_group.blockSignals(True)
        self.display_group.blockSignals(True)
        self.reference_product_group.blockSignals(True)
        try:
            if autostart_supported():
                self.settings.autostart = is_autostart_enabled()
            self.act_top.setChecked(self.settings.always_on_top)
            self.act_lock.setChecked(self.settings.locked)
            click_through = bool(
                self.settings.click_through and self.window._click_through
            )
            self.act_click_through.setChecked(click_through)
            self.act_click_through.setEnabled(self.tray is not None)
            if self.tray is None:
                self.act_click_through.setText("点击穿透（需要系统托盘）")
            elif click_through:
                self.act_click_through.setText("点击穿透（请从托盘关闭）")
            else:
                self.act_click_through.setText("点击穿透")
            self.act_autostart.setChecked(self.settings.autostart)
            self.act_offhours.setChecked(self.settings.offhours_reference)
            for seconds, action in self.interval_actions.items():
                action.setChecked(seconds == self.settings.refresh_seconds)
            for alpha, action in self.alpha_actions.items():
                action.setChecked(abs(alpha - self.settings.background_alpha) < 1e-9)
            for alpha, action in self.minimal_alpha_actions.items():
                action.setChecked(abs(alpha - self.settings.minimal_alpha) < 1e-9)
            for mode, action in self.display_actions.items():
                action.setChecked(mode == self.settings.display_mode)
            full_mode = self.settings.display_mode == DISPLAY_MODE_FULL
            self.alpha_menu.menuAction().setVisible(full_mode)
            self.minimal_alpha_menu.menuAction().setVisible(not full_mode)
            product_key = (
                self.settings.reference_product
                if self.settings.reference_product in self.reference_product_actions
                else DEFAULT_REFERENCE_PRODUCT
            )
            for key, action in self.reference_product_actions.items():
                action.setChecked(key == product_key)
            product = get_reference_product(
                product_key, self.settings.reference_params
            )
            self.act_reference_params.setText(
                f"参考参数（{product.label}{'·自定义' if product.custom else ''}）…"
            )
            self.act_reset_reference_params.setVisible(product.custom)
            self.act_recent_estimate.setChecked(bool(self.settings.long_holiday_recent))

            status = calendar_status()
            if status.get("expired"):
                self.act_import_calendar.setText("更新休市日历（已过期，需更新）…")
            elif status.get("error"):
                self.act_import_calendar.setText("修复休市日历（当前日历有误）…")
            else:
                self.act_import_calendar.setText("导入休市日历…")
            self.act_restore_calendar.setVisible(bool(status.get("user_override")))
            self.act_auto_update_calendar.setChecked(
                bool(self.settings.auto_update_calendar)
            )

            summary = self._alert_summary()
            if summary:
                self.act_set_alert.setText(f"修改到价提醒（{summary}）…")
            else:
                self.act_set_alert.setText("设置到价提醒…")
            self.act_clear_alert.setVisible(self._has_alert_targets())
            self.act_alert_repeat.setChecked(bool(self.settings.alert_repeat))
            self.act_alert_muted.setChecked(bool(self.settings.alert_muted))
            self.act_alert_paused.setChecked(bool(self.settings.alert_paused))
            snoozed = time.time() < float(self.settings.alert_snooze_until or 0.0)
            self.act_alert_snooze_clear.setEnabled(snoozed)
            if snoozed:
                until_text = time.strftime(
                    "%m-%d %H:%M",
                    time.localtime(float(self.settings.alert_snooze_until)),
                )
                self.act_alert_snooze_clear.setText(f"恢复提醒检查（暂停至 {until_text}）")
            else:
                self.act_alert_snooze_clear.setText("恢复提醒检查")
            history_count = len(self.settings.alert_history)
            self.act_alert_history.setText(
                f"最近触发记录（{history_count}）…" if history_count else "最近触发记录（暂无）…"
            )
            self.act_alert_history.setEnabled(bool(history_count))
            self.act_clear_alert_history.setVisible(bool(history_count))
            self.act_auto_check_updates.setChecked(bool(self.settings.auto_check_updates))
            if self._update_checking:
                self.act_check_update.setText("检查更新（正在检查…）…")
            elif self._update_available is not None:
                self.act_check_update.setText(
                    f"检查更新（发现 v{self._update_available.version}）…"
                )
            else:
                self.act_check_update.setText("检查更新…")
            self.act_check_update.setEnabled(
                not self._update_checking and not self._update_downloading
            )
            self.act_hide.setVisible(self.tray is not None)
        finally:
            self.interval_group.blockSignals(False)
            self.alpha_group.blockSignals(False)
            self.minimal_alpha_group.blockSignals(False)
            self.display_group.blockSignals(False)
            self.reference_product_group.blockSignals(False)

    def _show_menu_at(self, global_pos: QPoint) -> None:
        self._sync_menu_checks()
        self.menu.popup(global_pos)

    def _show_menu_from_button(self) -> None:
        button = self.window.card.menu_btn
        pos = button.mapToGlobal(QPoint(button.width() - 12, button.height() + 6))
        self._show_menu_at(pos)

    # ------------------------------------------------------------------
    # 菜单动作
    # ------------------------------------------------------------------
    def _on_top_triggered(self, checked: bool) -> None:
        self.settings.always_on_top = bool(checked)
        self.window.set_always_on_top(bool(checked))
        self._save_settings()

    def _on_lock_triggered(self, checked: bool) -> None:
        self.settings.locked = bool(checked)
        self.window.set_locked(bool(checked))
        self._save_settings()

    def _on_click_through_triggered(self, checked: bool) -> None:
        enabled = bool(checked)
        if enabled and self.tray is None:
            self.settings.click_through = False
            self.window.set_click_through(False)
            self._sync_menu_checks()
            self._notify(
                "无法开启点击穿透",
                "系统托盘不可用；开启后将没有入口再次关闭点击穿透。",
            )
            return
        if enabled and not self.settings.click_through_confirmed:
            answer = QMessageBox.question(
                self.window if self.window.isVisible() else None,
                "开启点击穿透",
                "开启后鼠标点击会直接落到悬浮窗下层，无法再点击悬浮窗本身。\n"
                "请通过系统托盘右键菜单关闭点击穿透。\n\n确认开启？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                self._sync_menu_checks()
                return
            self.settings.click_through_confirmed = True
        self.settings.click_through = enabled
        self.window.set_click_through(enabled)
        self._save_settings()
        self._sync_menu_checks()
        self._update_tray_tooltip()
        log.info("点击穿透: %s", "开启" if enabled else "关闭")

    def _on_reset_scale(self) -> None:
        self.window.set_ui_scale(1.0)
        self.settings.ui_scale = 1.0
        self._save_settings()

    def _on_offhours_toggled(self, checked: bool) -> None:
        enabled = bool(checked)
        self.settings.offhours_reference = enabled
        self.feed.set_reference_enabled(enabled)
        if not enabled:
            self._estimate_active = False
            self._estimate_reason_active = None
            self._reset_estimate_series()
            self._apply_normal_display()
        else:
            self._reconcile_mode(force_normal=False)
        self.feed.refresh_now()
        self._save_settings()
        self._sync_menu_checks()

    def _on_reference_product_triggered(self, action: QAction) -> None:
        key = str(action.data() or "")
        if key not in REFERENCE_PRODUCTS:
            return
        self.settings.reference_product = key
        self._save_settings()
        self._sync_menu_checks()
        if self._estimate_active:
            self._update_estimate_display()

    def _reference_product(self):
        return get_reference_product(
            self.settings.reference_product, self.settings.reference_params
        )

    def _displayed_price(self) -> float | None:
        """当前界面上展示的价格：参考估算模式用估算价，否则用 AU9999 最新价。"""

        if self._estimate_active and self._reference is not None:
            premium, _dispersion, _count = self._premium_tracker.stats()
            product = self._reference_product()
            return (
                self._reference.intl_cny_g
                + (0.0 if premium is None else premium)
                + product.bias
            )
        if self._snapshot is not None:
            return float(self._snapshot.price)
        return None

    def _alert_price_source(self) -> str:
        return "参考估算价" if self._estimate_active else "AU9999 现价"

    # ---- 参考参数 / 长假显示 / 日历导入 -----------------------------------
    def _on_reference_params_triggered(self) -> None:
        product = self._reference_product()
        dialog = ReferenceParamsDialog(self.window, product)
        if int(dialog.exec()) != 1:
            dialog.deleteLater()
            return
        values = dialog.values()
        dialog.deleteLater()
        preset = REFERENCE_PRODUCTS.get(product.key, REFERENCE_PRODUCTS["generic"])
        if all(abs(float(values[k]) - float(getattr(preset, k))) < 1e-9 for k in ("spread", "bias", "band")):
            self.settings.reference_params.pop(product.key, None)
        else:
            self.settings.reference_params[product.key] = values
        self._save_settings()
        self._sync_menu_checks()
        if self._estimate_active:
            self._update_estimate_display()
        log.info("参考参数已更新 product=%s values=%s", product.key, values)

    def _on_reset_reference_params_triggered(self) -> None:
        key = self.settings.reference_product
        if key not in REFERENCE_PRODUCTS:
            key = DEFAULT_REFERENCE_PRODUCT
        if self.settings.reference_params.pop(key, None) is not None:
            self._save_settings()
            self._sync_menu_checks()
            if self._estimate_active:
                self._update_estimate_display()
            log.info("已恢复参考预设参数 product=%s", key)

    def _on_recent_estimate_toggled(self, checked: bool) -> None:
        self.settings.long_holiday_recent = bool(checked)
        self._save_settings()
        self._sync_menu_checks()
        if self._estimate_active:
            self._update_estimate_display()

    def _on_import_calendar_triggered(self) -> None:
        path, _filter = QFileDialog.getOpenFileName(
            self.window,
            "导入休市日历",
            str(self.store.home),
            "休市日历 JSON (*.json);;所有文件 (*)",
        )
        if not path:
            return
        ok, message = self._import_calendar_file(Path(path))
        if ok:
            self._show_info("休市日历已导入", message)
        else:
            self._notify("休市日历导入失败", message)

    def _import_calendar_file(self, path: Path) -> tuple[bool, str]:
        try:
            text = Path(path).read_text(encoding="utf-8")
            parse_calendar_text(text)
        except Exception as exc:  # noqa: BLE001 - 给用户可读的校验错误
            return False, f"日历文件无效：{exc}"
        user_path = self.store.home / "holidays.json"
        try:
            _atomic_write_text(user_path, text)
        except OSError as exc:
            return False, f"无法保存日历文件：{exc}"
        status = reload_calendar(user_path=user_path)
        if status.get("error"):
            return False, str(status["error"])
        self._calendar_warned = False
        self._reconcile_mode(force_normal=False)
        self._sync_menu_checks()
        self._update_tray_tooltip()
        self._warn_calendar_if_needed()
        self.settings.calendar_etag = ""
        self.settings.calendar_last_error = ""
        self.settings.calendar_failure_count = 0
        self.settings.calendar_retry_at = 0.0
        self._save_settings()
        log.info(
            "休市日历已导入 %s ~ %s source=%s",
            status["earliest"],
            status["latest"],
            status["source"],
        )
        return True, f"当前日历覆盖 {status['earliest']} 至 {status['latest']}（{status['source']}）。"

    def _on_restore_calendar_triggered(self) -> None:
        ok, message = self._restore_bundled_calendar_file()
        if ok:
            self._show_info("已恢复内置休市日历", message)
        else:
            self._notify("恢复休市日历失败", message)

    def _restore_bundled_calendar_file(self) -> tuple[bool, str]:
        user_path = self.store.home / "holidays.json"
        try:
            user_path.unlink(missing_ok=True)
        except OSError as exc:
            return False, f"无法移除用户日历文件：{exc}"
        status = reload_calendar(user_path=user_path)
        if status.get("error"):
            return False, str(status["error"])
        self._calendar_warned = False
        self._reconcile_mode(force_normal=False)
        self._sync_menu_checks()
        self._update_tray_tooltip()
        self._warn_calendar_if_needed()
        self.settings.calendar_etag = ""
        self.settings.calendar_last_error = ""
        self.settings.calendar_failure_count = 0
        self.settings.calendar_retry_at = 0.0
        self._save_settings()
        log.info("已恢复内置休市日历 %s ~ %s", status["earliest"], status["latest"])
        return True, f"当前日历覆盖 {status['earliest']} 至 {status['latest']}。"

    def _warn_calendar_if_needed(self) -> None:
        status = calendar_status()
        expired = bool(status.get("expired"))
        error = status.get("error")
        latest = status.get("latest")
        days_left = (
            (latest - now_beijing().date()).days if latest is not None else None
        )
        near_expiry = (
            not expired
            and days_left is not None
            and 0 <= days_left <= 30
        )
        if not expired and not error and not near_expiry:
            return
        if self._calendar_warned:
            return
        self._calendar_warned = True
        if error:
            message = (
                f"{error}。当前使用 {status['earliest']}–{status['latest']} 日历；"
                "请在右键菜单 → 市场与日历 → 数据与更新 中导入有效日历。"
            )
        else:
            if expired:
                message = (
                    f"当前休市日历只覆盖到 {status['latest']}，今天的休市无法再由日历判断。"
                    "请在右键菜单 → 市场与日历 → 数据与更新 中检查更新，或确认自动更新已开启。"
                )
            else:
                message = (
                    f"当前休市日历只覆盖到 {status['latest']}（还剩 {days_left} 天）。"
                    "程序会继续自动检查已签名的新日历，也可在右键菜单 → 市场与日历 → 数据与更新中手动更新。"
                )
        log.warning("休市日历提示: %s", message)
        if self.tray is not None:
            try:
                self.tray.showMessage(
                    "金脉 · 休市日历需更新",
                    message,
                    QSystemTrayIcon.MessageIcon.Warning,
                    9000,
                )
            except Exception:  # pragma: no cover
                log.debug("托盘日历提示失败", exc_info=True)
                self._toast_fallback("金脉 · 休市日历需更新", message)
        else:
            self._toast_fallback("金脉 · 休市日历需更新", message)

    def _warn_global_calendar_if_needed(self, *, force: bool = False) -> None:
        if not self.settings.market_status_enabled:
            self._global_calendar_warning_day = None
            return
        today = now_beijing().date()
        self._global_calendar_warning_day = today
        warnings = market_coverage_warnings(
            today, self.settings.market_status_markets
        )
        signature = tuple(
            sorted(f"{item['id']}:{item['level']}" for item in warnings)
        )
        if not signature:
            self._global_calendar_warning_signature = ()
            return
        if not force and signature == self._global_calendar_warning_signature:
            return
        self._global_calendar_warning_signature = signature
        parts: list[str] = []
        for item in warnings:
            if item["level"] == "expired":
                parts.append(
                    f"{item['id']} 数据已过期（仅覆盖至 {item['coverage_end']}）"
                )
            else:
                parts.append(
                    f"{item['id']} 还剩 {item['days_left']} 天（覆盖至 {item['coverage_end']}）"
                )
        message = (
            "全球市场日历覆盖期不足："
            + "；".join(parts)
            + "。请在右键菜单 → 市场与日历 → 数据与更新 中检查更新，或开启自动更新。"
        )
        log.warning("全球市场日历覆盖提醒: %s", message)
        if self.tray is not None:
            try:
                self.tray.showMessage(
                    "金脉 · 全球市场日历需更新",
                    message,
                    QSystemTrayIcon.MessageIcon.Warning,
                    9000,
                )
            except Exception:  # pragma: no cover
                log.debug("托盘全球市场日历提示失败", exc_info=True)

    # ---- 到价提醒（多目标 + 历史 + 重复/静音/暂停） -----------------------
    def _has_alert_targets(self) -> bool:
        s = self.settings
        return (
            s.alert_upper is not None
            or s.alert_lower is not None
            or s.alert_percent is not None
        )

    def _has_armed_alerts(self) -> bool:
        return (
            self._has_alert_targets()
            and not self.settings.alert_paused
            and not self._alert_snoozed()
        )

    def _sync_feed_pause_state(self) -> None:
        should_pause = not self.window.isVisible() and not self._has_armed_alerts()
        self.feed.set_paused(should_pause)

    def _alert_snoozed(self) -> bool:
        return time.time() < float(self.settings.alert_snooze_until or 0.0)

    def _alert_summary(self) -> str:
        s = self.settings
        parts: list[str] = []
        if s.alert_upper is not None:
            parts.append(f"↑{s.alert_upper:.2f}")
        if s.alert_lower is not None:
            parts.append(f"↓{s.alert_lower:.2f}")
        if s.alert_percent is not None:
            parts.append(f"±{s.alert_percent:g}%")
        return " ".join(parts)

    def _on_set_alert_triggered(self) -> None:
        current = self._displayed_price()
        source = self._alert_price_source()
        dialog = AlertDialog(self.window, self.settings, current, source)
        if int(dialog.exec()) != 1:
            dialog.deleteLater()
            return
        values = dialog.values()
        dialog.deleteLater()
        upper = values.get("upper")
        lower = values.get("lower")
        percent = values.get("percent")
        if upper is not None and lower is not None and float(upper) <= float(lower):
            self._notify("到价提醒", "上限价必须高于下限价；请重新输入。")
            return
        if percent is not None and current is None:
            self._notify("到价提醒", "当前没有可用展示价，无法设置百分比提醒。")
            return
        s = self.settings
        s.alert_upper = None if upper is None else round(float(upper), 2)
        s.alert_lower = None if lower is None else round(float(lower), 2)
        s.alert_percent = None if percent is None else round(float(percent), 2)
        s.alert_percent_baseline = (
            round(float(current), 2)
            if s.alert_percent is not None and current is not None
            else None
        )
        s.alert_repeat = bool(values.get("repeat", s.alert_repeat))
        s.alert_muted = bool(values.get("muted", s.alert_muted))
        s.alert_paused = bool(values.get("paused", s.alert_paused))
        s.alert_upper_latched = False
        s.alert_lower_latched = False
        self._save_settings()
        self._apply_refresh_pacing(force=True)
        self._sync_feed_pause_state()
        self._sync_menu_checks()
        log.info(
            "到价提醒设置 upper=%s lower=%s percent=%s baseline=%s current=%s",
            s.alert_upper,
            s.alert_lower,
            s.alert_percent,
            s.alert_percent_baseline,
            current,
        )

    def _on_clear_alert_triggered(self) -> None:
        s = self.settings
        s.alert_upper = None
        s.alert_lower = None
        s.alert_percent = None
        s.alert_percent_baseline = None
        s.alert_upper_latched = False
        s.alert_lower_latched = False
        self._save_settings()
        self._apply_refresh_pacing(force=True)
        self._sync_feed_pause_state()
        self._sync_menu_checks()
        log.info("已清除到价提醒目标")

    def _on_alert_repeat_toggled(self, checked: bool) -> None:
        self.settings.alert_repeat = bool(checked)
        self.settings.alert_upper_latched = False
        self.settings.alert_lower_latched = False
        self._save_settings()
        self._sync_menu_checks()

    def _on_alert_muted_toggled(self, checked: bool) -> None:
        self.settings.alert_muted = bool(checked)
        self._save_settings()
        self._sync_menu_checks()

    def _on_alert_paused_toggled(self, checked: bool) -> None:
        self.settings.alert_paused = bool(checked)
        self._save_settings()
        self._apply_refresh_pacing(force=True)
        self._sync_menu_checks()
        self._sync_feed_pause_state()
        if not self.settings.alert_paused:
            self.feed.refresh_now()

    def _on_clear_alert_history_triggered(self) -> None:
        self.settings.alert_history = []
        self._save_settings()
        self._sync_menu_checks()

    def _on_alert_history_triggered(self) -> None:
        QMessageBox.information(
            self.window, "到价提醒历史", self.format_alert_history()
        )

    def format_alert_history(self) -> str:
        if not self.settings.alert_history:
            return "暂无触发记录。"
        labels = {
            "upper": "上限到价（上涨）",
            "lower": "下限到价（下跌）",
            "percent_up": "百分比上涨",
            "percent_down": "百分比下跌",
        }
        lines: list[str] = []
        for entry in reversed(self.settings.alert_history[-MAX_ALERT_HISTORY:]):
            kind = str(entry.get("kind", ""))
            label = labels.get(kind, kind or "到价")
            price = entry.get("price")
            target = entry.get("target")
            pct = entry.get("pct")
            price_text = f"¥{float(price):.2f}" if isinstance(price, (int, float)) else "¥--"
            source = entry.get("source") or "未知价格"
            detail = ""
            if isinstance(target, (int, float)):
                if kind in ("percent_up", "percent_down"):
                    detail = f"基准 ¥{float(target):.2f}"
                else:
                    detail = f"目标 ¥{float(target):.2f}"
            if isinstance(pct, (int, float)):
                detail += f" · {float(pct):g}%"
            muted = " · 静音" if entry.get("muted") else ""
            lines.append(
                f"[{entry.get('time', '')}] {source} {price_text} · {label}"
                + (f" · {detail}" if detail else "")
                + muted
            )
        return "\n".join(lines)

    def _record_alert(
        self,
        kind: str,
        price: float,
        target: float | None = None,
        *,
        pct: float | None = None,
        source: str = "AU9999 现价",
        muted: bool = False,
    ) -> None:
        entry: dict[str, object] = {
            "time": now_beijing().strftime("%Y-%m-%d %H:%M:%S"),
            "kind": kind,
            "price": round(float(price), 2),
            "source": source,
            "muted": bool(muted),
        }
        if target is not None:
            entry["target"] = round(float(target), 2)
        if pct is not None:
            entry["pct"] = round(float(pct), 4)
        self.settings.alert_history = (list(self.settings.alert_history) + [entry])[
            -MAX_ALERT_HISTORY:
        ]

    def _check_alert(self) -> None:
        """检查上限/下限/百分比提醒；一次性目标触发后清除，重复目标自动重新布防。"""

        s = self.settings
        if not self._has_alert_targets() or s.alert_paused or self._alert_snoozed():
            return
        price = self._displayed_price()
        if price is None:
            return
        source = self._alert_price_source()
        dirty = False
        triggers: list[tuple[str, float | None, float | None, str]] = []

        if s.alert_percent is not None and s.alert_percent_baseline is None:
            s.alert_percent_baseline = round(price, 2)
            dirty = True

        if s.alert_upper is not None:
            if s.alert_upper_latched:
                if price < s.alert_upper:
                    s.alert_upper_latched = False
                    dirty = True
            elif price >= s.alert_upper:
                target = s.alert_upper
                triggers.append(
                    (
                        "upper",
                        target,
                        None,
                        f"{source} ¥{price:.2f} 已到达上限 ¥{target:.2f}（上涨提醒）",
                    )
                )
                dirty = True
                if s.alert_repeat:
                    s.alert_upper_latched = True
                else:
                    s.alert_upper = None
                    s.alert_upper_latched = False

        if s.alert_lower is not None:
            if s.alert_lower_latched:
                if price > s.alert_lower:
                    s.alert_lower_latched = False
                    dirty = True
            elif price <= s.alert_lower:
                target = s.alert_lower
                triggers.append(
                    (
                        "lower",
                        target,
                        None,
                        f"{source} ¥{price:.2f} 已到达下限 ¥{target:.2f}（下跌提醒）",
                    )
                )
                dirty = True
                if s.alert_repeat:
                    s.alert_lower_latched = True
                else:
                    s.alert_lower = None
                    s.alert_lower_latched = False

        if s.alert_percent is not None and s.alert_percent_baseline is not None:
            pct = float(s.alert_percent)
            base = float(s.alert_percent_baseline)
            upper_trigger = base * (1.0 + pct / 100.0)
            lower_trigger = base * (1.0 - pct / 100.0)
            if price >= upper_trigger:
                triggers.append(
                    (
                        "percent_up",
                        base,
                        pct,
                        f"{source} ¥{price:.2f} 较基准 ¥{base:.2f} 上涨 {pct:g}%（百分比提醒）",
                    )
                )
                dirty = True
                if s.alert_repeat:
                    s.alert_percent_baseline = round(price, 2)
                else:
                    s.alert_percent = None
                    s.alert_percent_baseline = None
            elif price <= lower_trigger:
                triggers.append(
                    (
                        "percent_down",
                        base,
                        pct,
                        f"{source} ¥{price:.2f} 较基准 ¥{base:.2f} 下跌 {pct:g}%（百分比提醒）",
                    )
                )
                dirty = True
                if s.alert_repeat:
                    s.alert_percent_baseline = round(price, 2)
                else:
                    s.alert_percent = None
                    s.alert_percent_baseline = None

        if not triggers:
            if dirty:
                self._save_settings()
            return

        messages: list[str] = []
        for kind, target, pct, message in triggers:
            messages.append(message)
            self._record_alert(
                kind,
                price,
                target,
                pct=pct,
                source=source,
                muted=bool(s.alert_muted),
            )
        self._save_settings()
        self._sync_menu_checks()
        self._apply_refresh_pacing()
        self._last_alert_message = "；".join(messages)
        log.info("到价提醒触发: %s", self._last_alert_message)
        if s.alert_muted:
            return
        if self.tray is not None:
            try:
                self.tray.showMessage(
                    "金脉 · 到价提醒",
                    self._last_alert_message,
                    QSystemTrayIcon.MessageIcon.Information,
                    8000,
                )
            except Exception:  # pragma: no cover - 托盘通知失败不影响主流程
                log.debug("托盘到价通知失败", exc_info=True)
        try:
            self.app.alert(self.window, 4000)
        except Exception:  # pragma: no cover
            pass

    # ---- 全球市场开/休市提醒 ------------------------------------------------
    def _check_market_alerts(self) -> None:
        s = self.settings
        if not s.market_alerts_enabled or not s.market_status_markets:
            return
        if s.alert_paused or self._alert_snoozed():
            return
        event_keys = set(s.market_alert_events)
        if not event_keys:
            return
        now = datetime.now(timezone.utc)
        grace_seconds = 90
        window_start = now - timedelta(seconds=grace_seconds)
        lead = int(s.market_alert_lead_minutes or 0)
        window_end = now + timedelta(seconds=max(0, lead * 60) + 120)
        try:
            valid_market_ids = {
                str(item.get("id") or "") for item in list_markets()
            }
        except Exception:  # noqa: BLE001
            log.exception("读取全球市场列表失败")
            return
        sent = dict(s.market_alert_sent or {})
        changed = False
        for market_id in s.market_status_markets:
            if market_id not in valid_market_ids:
                continue
            try:
                events = market_events(market_id, window_start, window_end)
            except Exception:  # noqa: BLE001
                log.warning("读取市场事件失败: %s", market_id, exc_info=True)
                continue
            for event in events:
                triggers: list[tuple[str, datetime]] = []
                if event.event_type == "open":
                    if "open" in event_keys:
                        triggers.append(("open", event.time_utc))
                    if lead > 0 and "before_open" in event_keys:
                        triggers.append(
                            (
                                "before_open",
                                event.time_utc - timedelta(minutes=lead),
                            )
                        )
                elif event.event_type == "close":
                    if "close" in event_keys:
                        triggers.append(("close", event.time_utc))
                    if lead > 0 and "before_close" in event_keys:
                        triggers.append(
                            (
                                "before_close",
                                event.time_utc - timedelta(minutes=lead),
                            )
                        )
                for trigger_kind, trigger_time in triggers:
                    if not (window_start <= trigger_time <= now):
                        continue
                    key = (
                        f"{event.market_id}|{event.event_type}|"
                        f"{trigger_kind}|{event.time_utc.isoformat()}"
                    )
                    if key in sent:
                        continue
                    sent[key] = now.isoformat(timespec="seconds")
                    changed = True
                    self._send_market_alert(event, trigger_kind, lead)
        if not changed:
            return
        if len(sent) > 128:
            sent = dict(list(sent.items())[-128:])
        s.market_alert_sent = sent
        self._save_settings()

    def _send_market_alert(self, event, trigger_kind: str, lead: int) -> None:
        name = event.market_name
        session = event.session_label or "交易时段"
        bj_time = event.time_utc.astimezone(BEIJING_TZ).strftime("%H:%M")
        if trigger_kind == "before_open":
            title = "金脉 · 市场开市提醒"
            text = f"{name} 将在 {lead} 分钟后开市（{session}，北京时间 {bj_time}）"
        elif trigger_kind == "open":
            title = "金脉 · 市场开市提醒"
            text = f"{name} 已开市（{session}，北京时间 {bj_time}）"
        elif trigger_kind == "before_close":
            title = "金脉 · 市场休市提醒"
            text = f"{name} 将在 {lead} 分钟后休市（{session}，北京时间 {bj_time}）"
        else:
            title = "金脉 · 市场休市提醒"
            text = f"{name} 已休市（{session}，北京时间 {bj_time}）"
        log.info("市场提醒: %s %s", title, text)
        if self.settings.alert_muted:
            return
        if self.tray is not None:
            try:
                self.tray.showMessage(
                    title,
                    text,
                    QSystemTrayIcon.MessageIcon.Information,
                    8000,
                )
            except Exception:  # pragma: no cover
                log.debug("托盘市场提醒失败", exc_info=True)
        else:
            self._toast_fallback(title, text)

    # ---- OTA 更新（GitHub Release） ---------------------------------------
    def _apply_proxy_env(self) -> None:
        url = (self.settings.proxy_url or "").strip()
        names = ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")
        if url:
            for name in names:
                os.environ[name] = url
                self._proxy_env_vars.add(name)
        else:
            for name in list(self._proxy_env_vars):
                os.environ.pop(name, None)
                self._proxy_env_vars.discard(name)

    def _open_log_dir(self) -> None:
        try:
            self.store.home.mkdir(parents=True, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.store.home)))
        except OSError as exc:
            self._notify("无法打开日志目录", str(exc))

    def _on_settings_center_triggered(self) -> None:
        dialog = SettingsDialog(
            self.window, self.settings, tray_available=self.tray is not None
        )
        if int(dialog.exec()) != 1:
            dialog.deleteLater()
            return
        values = dialog.values()
        dialog.deleteLater()
        old_top = bool(self.settings.always_on_top)
        old_autostart = bool(self.settings.autostart)
        old_offhours = bool(self.settings.offhours_reference)
        old_click_through = bool(self.settings.click_through)
        self.settings.display_mode = str(values["display_mode"])
        self.settings.background_alpha = float(values["background_alpha"])
        self.settings.minimal_alpha = float(values["minimal_alpha"])
        self.settings.refresh_seconds = int(values["refresh_seconds"])
        self.settings.auto_check_updates = bool(values["auto_check_updates"])
        proxy_url = str(values["proxy_url"]).strip()
        if not is_valid_proxy_url(proxy_url):
            self._notify(
                "代理地址无效",
                "请填写以 http:// 或 https:// 开头的有效主机地址，留空表示使用系统代理。",
            )
            return
        self.settings.proxy_url = proxy_url
        self._apply_display_mode()
        self._apply_proxy_env()
        self._apply_refresh_pacing(force=True)
        if bool(values["always_on_top"]) != old_top:
            self._on_top_triggered(bool(values["always_on_top"]))
        if bool(values["autostart"]) != old_autostart and autostart_supported():
            self._on_autostart_triggered(bool(values["autostart"]))
        if bool(values["offhours_reference"]) != old_offhours:
            self._on_offhours_toggled(bool(values["offhours_reference"]))
        else:
            self.feed.set_reference_enabled(bool(values["offhours_reference"]))
        click_through = bool(values.get("click_through", old_click_through))
        if click_through != old_click_through:
            self._on_click_through_triggered(click_through)
        self._save_settings()
        self._sync_menu_checks()
        log.info(
            "设置中心已保存: mode=%s full=%.3f minimal=%.3f interval=%s",
            self.settings.display_mode,
            self.settings.background_alpha,
            self.settings.minimal_alpha,
            self.settings.refresh_seconds,
        )

    def _on_fetch_calendar_triggered(self) -> None:
        try:
            text = self._fetch_remote_calendar_text()
            signature_text = self._fetch_remote_calendar_signature_text()
            if not self._verify_remote_calendar_signature(text, signature_text):
                raise ValueError("远端日历 RSA 签名验证失败，已拒绝替换")
            data = parse_calendar_text(text)
            current = calendar_status()
            if calendar_order(
                data.get("updated_at"), data.get("latest")
            ) < calendar_order(current.get("updated_at"), current.get("latest")):
                raise ValueError("远端日历比当前日历更旧，已拒绝降级")
            status = self._apply_remote_calendar_text(text)
        except Exception as exc:  # noqa: BLE001
            self._notify("更新休市日历失败", f"无法从 GitHub 获取有效日历：{exc}")
            return
        self.settings.calendar_last_check = now_beijing().strftime("%Y-%m-%d %H:%M:%S")
        self.settings.calendar_last_error = ""
        self.settings.calendar_failure_count = 0
        self.settings.calendar_retry_at = 0.0
        self._save_settings()
        self._sync_menu_checks()
        log.info(
            "休市日历已从 GitHub 更新 %s ~ %s",
            status["earliest"],
            status["latest"],
        )
        self._show_info(
            "休市日历已更新",
            f"当前日历覆盖 {status['earliest']} 至 {status['latest']}（{status['source']}），"
            "已通过 RSA 发布签名校验。",
        )

    def _on_market_calendar_center_triggered(self) -> None:
        dialog = MarketCalendarDialog(
            self.window,
            self.settings,
            on_check=self._start_unified_calendar_check,
            is_checking=self._calendar_center_check_active,
        )
        if int(dialog.exec()) != 1:
            dialog.deleteLater()
            return
        values = dialog.values()
        restore_sge = bool(dialog.restore_sge_requested)
        import_sge = bool(dialog.import_sge_requested)
        check_requested = bool(dialog.check_requested)
        dialog.deleteLater()
        enabled = bool(
            values.get("market_status_enabled", self.settings.market_status_enabled)
        )
        valid_ids = {str(item.get("id") or "") for item in list_markets()}
        selected: list[str] = []
        raw_markets = values.get(
            "market_status_markets", self.settings.market_status_markets
        )
        if isinstance(raw_markets, (list, tuple)):
            for market_id in raw_markets:
                if (
                    isinstance(market_id, str)
                    and market_id in valid_ids
                    and market_id not in selected
                ):
                    selected.append(market_id)
        if enabled and not selected:
            self._notify("设置未保存", "请至少选择一个要显示的全球市场。")
            return
        old_auto_update = bool(self.settings.auto_update_calendar)
        self.settings.market_status_enabled = enabled
        if isinstance(raw_markets, (list, tuple)):
            self.settings.market_status_markets = selected
        self.settings.market_status_show_full = bool(
            values.get(
                "market_status_show_full", self.settings.market_status_show_full
            )
        )
        self.settings.market_status_show_minimal = bool(
            values.get(
                "market_status_show_minimal", self.settings.market_status_show_minimal
            )
        )
        self.settings.market_alerts_enabled = bool(
            values.get(
                "market_alerts_enabled", self.settings.market_alerts_enabled
            )
        )
        raw_lead = values.get(
            "market_alert_lead_minutes", self.settings.market_alert_lead_minutes
        )
        if isinstance(raw_lead, (int, float)) and not isinstance(raw_lead, bool):
            self.settings.market_alert_lead_minutes = min(
                ALLOWED_MARKET_ALERT_LEAD,
                key=lambda value: abs(value - float(raw_lead)),
            )
        raw_events = values.get(
            "market_alert_events", self.settings.market_alert_events
        )
        if isinstance(raw_events, (list, tuple)):
            self.settings.market_alert_events = [
                event_key
                for event_key in ALL_MARKET_ALERT_EVENTS
                if event_key in raw_events
            ]
        self.settings.auto_update_calendar = bool(
            values.get("auto_update_calendar", old_auto_update)
        )
        self._apply_market_status_settings()
        self._save_settings()
        self._sync_menu_checks()
        if self.settings.auto_update_calendar and not old_auto_update:
            self._calendar_next_check_at = 0.0
            self._market_calendar_next_check_at = 0.0
            self.settings.calendar_retry_at = 0.0
            self.settings.calendar_failure_count = 0
            self.settings.market_calendar_retry_at = 0.0
            self.settings.market_calendar_failure_count = 0
            self._save_settings()
            QTimer.singleShot(100, self._auto_check_calendar)
            QTimer.singleShot(150, self._auto_check_market_calendars)
        log.info(
            "市场与日历设置已保存: enabled=%s markets=%s alerts=%s auto_update=%s",
            self.settings.market_status_enabled,
            ",".join(self.settings.market_status_markets),
            self.settings.market_alerts_enabled,
            self.settings.auto_update_calendar,
        )
        if restore_sge:
            self._on_restore_calendar_triggered()
        elif import_sge:
            self._on_import_calendar_triggered()
        if check_requested:
            self._start_unified_calendar_check()

    def _fetch_remote_calendar_text(self, timeout: float = 8.0) -> str:
        text, _etag = fetch_remote_calendar(etag="", timeout=timeout)
        if text is None:
            raise ValueError("远端日历请求未返回内容")
        return text

    def _on_market_detail_triggered(self) -> None:
        dialog = MarketDetailDialog(self.window)
        dialog.exec()
        dialog.deleteLater()

    def _on_fetch_market_calendars_triggered(self) -> None:
        if getattr(self, "_market_calendar_checking", False):
            self._show_info("正在检查", "全球市场日历更新检查正在进行，请稍候。")
            return
        self._start_market_calendar_check(silent=False)

    def _calendar_center_snapshot(
        self,
    ) -> tuple[tuple[str, str], dict[str, tuple[str, str, str]]]:
        status = calendar_status()
        markets: dict[str, tuple[str, str, str]] = {}
        for info in list_markets():
            try:
                markets[str(info.get("id") or "")] = market_order(info)
            except Exception as exc:  # noqa: BLE001
                log.debug("无法生成市场排序键: %s", exc)
                markets[str(info.get("id") or "")] = ("", "", "")
        return (
            calendar_order(status.get("updated_at"), status.get("latest")),
            markets,
        )

    def _calendar_center_check_active(self) -> bool:
        return bool(
            getattr(self, "_calendar_center_checking", False)
            or getattr(self, "_calendar_center_pending_start", False)
        )

    def _start_unified_calendar_check(self) -> None:
        if self._calendar_center_check_active():
            self._show_info("正在检查", "日历更新检查正在进行，请稍候。")
            return
        self._calendar_center_before = self._calendar_center_snapshot()
        self._suppress_calendar_notifications = True
        if getattr(self, "_calendar_checking", False) or getattr(
            self, "_market_calendar_checking", False
        ):
            # 已有单项后台检查时，等它结束后再启动完整检查，避免按钮“点了没反应”。
            self._calendar_center_pending_start = True
            QTimer.singleShot(250, self._poll_pending_unified_calendar_check)
            return
        self._calendar_center_checking = True
        self._start_calendar_check(silent=False)
        self._start_market_calendar_check(silent=False)
        QTimer.singleShot(250, self._poll_calendar_center_check)

    def _poll_pending_unified_calendar_check(self) -> None:
        if not getattr(self, "_calendar_center_pending_start", False):
            return
        if getattr(self, "_calendar_checking", False) or getattr(
            self, "_market_calendar_checking", False
        ):
            QTimer.singleShot(250, self._poll_pending_unified_calendar_check)
            return
        self._calendar_center_pending_start = False
        self._calendar_center_checking = True
        self._start_calendar_check(silent=False)
        self._start_market_calendar_check(silent=False)
        QTimer.singleShot(250, self._poll_calendar_center_check)

    def _poll_calendar_center_check(self) -> None:
        if not getattr(self, "_calendar_center_checking", False):
            return
        if getattr(self, "_calendar_checking", False) or getattr(
            self, "_market_calendar_checking", False
        ):
            QTimer.singleShot(250, self._poll_calendar_center_check)
            return
        self._finish_unified_calendar_check()

    def _finish_unified_calendar_check(self) -> None:
        self._calendar_center_checking = False
        self._suppress_calendar_notifications = False
        before = self._calendar_center_before
        after = self._calendar_center_snapshot()
        updated_markets: list[str] = []
        if before is not None:
            updated_markets = [
                market_id
                for market_id, updated in after[1].items()
                if updated > before[1].get(market_id, ("", "", ""))
            ]
        updates_sge = before is not None and after[0] > before[0]
        sge_error = str(self.settings.calendar_last_error or "").strip()
        market_error = str(self.settings.market_calendar_last_error or "").strip()
        parts: list[str] = []
        if updates_sge:
            parts.append("上金所休市日历已更新")
        elif sge_error:
            parts.append(f"上金所日历检查失败：{sge_error}")
        else:
            parts.append("上金所休市日历已是最新")
        if updated_markets:
            parts.append("全球市场日历已更新：" + "、".join(updated_markets))
        if market_error:
            parts.append(f"全球市场日历有错误：{market_error}")
        if not updated_markets and not market_error:
            parts.append("全球市场日历已是最新")
        message = "；".join(parts)
        log.info("统一日历检查完成: %s", message)
        if sge_error or market_error:
            self._notify("日历更新检查完成（有错误）", message)
        else:
            self._show_info("日历更新检查完成", message)

    def _fetch_remote_calendar_signature_text(self, timeout: float = 8.0) -> str:
        return fetch_remote_calendar_signature(timeout=timeout)

    def _verify_remote_calendar_signature(self, text: str, signature_text: str) -> bool:
        return verify_remote_calendar_signature(text, signature_text)

    def _set_alert_snooze_until(self, until: float) -> None:
        self.settings.alert_snooze_until = max(0.0, float(until))
        self._snooze_resume_pending = self.settings.alert_snooze_until > time.time()
        self._save_settings()
        self._sync_menu_checks()
        self._apply_refresh_pacing(force=True)
        self._sync_feed_pause_state()

    def _on_alert_snooze_1h(self) -> None:
        until = time.time() + 3600.0
        self._set_alert_snooze_until(until)
        log.info(
            "到价提醒暂停至 %s",
            time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(until)),
        )

    def _on_alert_snooze_morning(self) -> None:
        now = now_beijing()
        target = now.replace(hour=9, minute=0, second=0, microsecond=0)
        if target <= now:
            target += timedelta(days=1)
        self._set_alert_snooze_until(target.timestamp())
        log.info("到价提醒暂停至 %s", target.strftime("%Y-%m-%d %H:%M:%S"))

    def _on_alert_snooze_clear(self) -> None:
        self._set_alert_snooze_until(0.0)
        log.info("到价提醒已恢复检查")

    def _on_autostart_triggered(self, checked: bool) -> None:
        try:
            set_autostart(bool(checked))
        except OSError as exc:
            log.warning("设置开机自启失败: %s", exc)
            self._notify("无法修改开机自启", f"写入当前用户启动项失败：{exc}")
        self.settings.autostart = is_autostart_enabled()
        self._save_settings()
        self._sync_menu_checks()

    def _on_interval_triggered(self, action: QAction) -> None:
        try:
            seconds = int(action.data())
        except (TypeError, ValueError):
            return
        if seconds not in ALLOWED_INTERVALS:
            return
        self.settings.refresh_seconds = seconds
        self._apply_refresh_pacing(force=True)
        self._save_settings()
        self._sync_menu_checks()

    def _on_alpha_triggered(self, action: QAction) -> None:
        try:
            alpha = min(ALLOWED_ALPHAS, key=lambda a: abs(a - float(action.data())))
        except (TypeError, ValueError):
            return
        self.settings.background_alpha = alpha
        if self.settings.display_mode == DISPLAY_MODE_FULL:
            self._apply_display_mode()
        self._save_settings()
        self._sync_menu_checks()

    def _on_display_mode_triggered(self, action: QAction) -> None:
        mode = str(action.data() or "")
        if mode not in ALLOWED_DISPLAY_MODES:
            return
        self.settings.display_mode = mode
        self._apply_display_mode()
        self._save_settings()
        self._sync_menu_checks()
        log.info(
            "显示模式切换: %s (完整背景=%.2f, 精简背景=%.2f)",
            mode,
            self.settings.background_alpha,
            self.settings.minimal_alpha,
        )

    def _on_minimal_alpha_triggered(self, action: QAction) -> None:
        try:
            alpha = min(MINIMAL_ALPHAS, key=lambda a: abs(a - float(action.data())))
        except (TypeError, ValueError):
            return
        self.settings.minimal_alpha = alpha
        if self.settings.display_mode == DISPLAY_MODE_MINIMAL:
            self._apply_display_mode()
        self._save_settings()
        self._sync_menu_checks()

    def _show_about(self) -> None:
        dialog = DataInfoDialog(
            self.window, ABOUT_HTML + self._diagnostics_html()
        )
        dialog.copy_requested.connect(self._on_copy_diagnostics)
        dialog.exec()
        dialog.deleteLater()

    def _on_copy_diagnostics(self) -> None:
        text = self._format_diagnostics()
        self._last_diagnostics = text
        copied = True
        try:
            QGuiApplication.clipboard().setText(text)
        except Exception:  # noqa: BLE001
            copied = False
            log.warning("复制诊断信息到剪贴板失败", exc_info=True)
        if not copied:
            self._notify("复制失败", "无法写入系统剪贴板，请导出诊断包或手动选择文本。")
            return
        log.info("诊断信息已复制")
        if not self.window.isVisible() and self.tray is not None:
            self.tray.showMessage(
                "金脉", "诊断信息已复制到剪贴板", QSystemTrayIcon.MessageIcon.Information, 4000
            )

    def _on_export_diagnostics_triggered(self) -> None:
        default = self.store.home / (
            f"GoldPulse-diagnostics-{time.strftime('%Y%m%d-%H%M%S')}.zip"
        )
        filename, _selected = QFileDialog.getSaveFileName(
            self.window,
            "导出脱敏诊断包",
            str(default),
            "ZIP 文件 (*.zip)",
        )
        if not filename:
            return
        try:
            target = export_diagnostics_bundle(
                Path(filename),
                self._format_diagnostics(),
                self.store.log_path,
                self.store.home,
            )
        except Exception as exc:  # noqa: BLE001
            self._notify("导出诊断包失败", str(exc))
            return
        self._show_info("导出诊断包", f"已导出脱敏诊断包到 {target}。")

    def _diagnostics_html(self) -> str:
        escaped = html.escape(self._format_diagnostics()).replace("\n", "<br>")
        return (
            "<hr><p><b>当前状态</b>（复制诊断信息可获得完整纯文本）<br>"
            f"{escaped}</p>"
        )

    def _format_diagnostics(self) -> str:
        now = now_beijing()
        status = calendar_status()
        product = self._reference_product()
        _premium, dispersion, sample_count = self._premium_tracker.stats(now.timestamp())
        lines = [
            "金脉 GoldPulse 诊断信息",
            f"时间：{now.strftime('%Y-%m-%d %H:%M:%S %z')}",
            f"版本：{__version__} · Python {sys.version.split()[0]}",
            f"界面：状态={self._state}；显示模式={DISPLAY_MODE_LABELS.get(self.settings.display_mode, self.settings.display_mode)}"
            f"；完整背景={self.settings.background_alpha:.2f}；精简背景={self.settings.minimal_alpha:.2f}"
            f"；精简布局={self.window._ghost}；尺寸={self.window.width()}x{self.window.height()}"
            f"；缩放={self.window._ui_scale:.2f}；位置=({self.window.x()},{self.window.y()})",
            f"窗口：可见={self.window.isVisible()}；置顶={bool(self.window.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)}；锁定={self.settings.locked}；点击穿透={self.window._click_through}（设置={self.settings.click_through}，托盘可用={self.tray is not None}）",
            f"全局热键：{self._hotkey_manager.status_text() if self._hotkey_manager is not None else '未注册（离屏测试/非 Windows 平台）'}",
            f"轮询：用户间隔={self.settings.refresh_seconds}s；当前有效={self._effective_interval}s；到价提醒={self._alert_summary() or '未设置'}（重复={self.settings.alert_repeat}，静音={self.settings.alert_muted}，暂停={self.settings.alert_paused}，暂停至={(time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(self.settings.alert_snooze_until)) if self.settings.alert_snooze_until else '无')}）",
            f"节假日历：覆盖={status['earliest']}~{status['latest']}；来源={status['source']}；更新={status['updated_at'] or '未记录'}；用户覆盖={status['user_override']}；覆盖今天={calendar_covers(now.date())}；已过期={status['expired']}；自动检查={self.settings.auto_update_calendar}；上次检查={self.settings.calendar_last_check or '未记录'}；自动检查错误={self.settings.calendar_last_error or '无'}；旧覆盖已忽略={status.get('stale_user_override', False)}；错误={status['error'] or '无'}",
            f"全球市场日历：自动检查={self.settings.auto_update_calendar}；上次检查={self.settings.market_calendar_last_check or '未记录'}；错误={self.settings.market_calendar_last_error or '无'}；ETag 缓存={len(self.settings.market_calendar_etags)}",
            f"市场开闭市状态条（主卡片内）：显示={self.settings.market_status_enabled}；完整卡片={self.settings.market_status_show_full}；精简模式={self.settings.market_status_show_minimal}；已选市场={', '.join(self.settings.market_status_markets) or '无'}；仅覆盖已接入市场；时间为北京时间",
            f"市场提醒：启用={self.settings.market_alerts_enabled}；提前={self.settings.market_alert_lead_minutes} 分钟；时点={','.join(self.settings.market_alert_events) or '无'}；已记录触发={len(self.settings.market_alert_sent)}",
            f"参考参数：品种={product.label}（{product.key}，{'自定义' if product.custom else '内置预设'}）；点差={product.spread:.2f} 元/克；溢价偏移={product.bias:+.2f}；区间带宽={product.band:.1f}",
            f"溢价样本：当前可用={sample_count}；中位数={('%.3f' % _premium) if _premium is not None else '待校准'}；稳健离散度={('%.3f' % dispersion) if dispersion is not None else '无'}",
            f"历史回补：状态={self._backfill_state}；来源={self._history_provider or '未记录'}；内存点={len(self._reference_points)}；缓存点={len(self._cached_history)}",
              f"行情：状态={self._state}；AU9999={('%.2f' % self._snapshot.price) if self._snapshot is not None else '无'}；行情时间={self._snapshot.quote_time if self._snapshot is not None else '无'}；是否备用源={(self._snapshot.source != PRIMARY_SOURCE) if self._snapshot is not None else '无'}；上次成功={self._last_snapshot_ok_at or '无'}；上次失败={'是' if self._offline else '否'}",
        ]
        try:
            for market_status_item in market_statuses():
                lines.append(
                    f"市场 {market_status_item.market_id}：{market_status_item.name}；类型={market_status_item.kind}；状态={market_status_item.status}；"
                    f"本地时间={market_status_item.local_datetime:%Y-%m-%d %H:%M}（{market_status_item.timezone_name}）；"
                    f"覆盖={market_status_item.coverage_start}~{market_status_item.coverage_end}；更新={market_status_item.updated_at or '未记录'}；"
                    f"下一变化={market_status_item.next_change.isoformat() if market_status_item.next_change else '无'}；"
                    f"节假日={market_status_item.holiday_name or '无'}"
                )
        except Exception as exc:  # noqa: BLE001
            lines.append(f"全球市场明细读取失败：{exc}")
        for warning in market_coverage_warnings(
            now.date(), self.settings.market_status_markets
        ):
            lines.append(
                f"市场覆盖提醒：{warning['id']} level={warning['level']} 剩余={warning['days_left']} 天 截止={warning['coverage_end']}"
            )
        if self._reference is not None:
            xau_age, fx_age = quote_ages(self._reference)
            warnings = "、".join(
                warning for warning in self._diagnostics_reference_warnings() if warning
            )
            lines.append(
                f"国际参考：数据源={self._reference.provider}；伦敦金={self._reference.xau_usd:.2f}（{self._reference.xau_time}，{format_quote_age(xau_age)}）；汇率={self._reference.usdcnh:.4f}（{self._reference.fx_time}，{format_quote_age(fx_age)}）；提示={warnings or '新鲜'}；上次成功={self._last_reference_ok_at or '无'}"
            )
        else:
            lines.append("国际参考：暂无缓存/快照")
        lines.append(
            f"到价提醒历史：{len(self.settings.alert_history)} 条"
        )
        available = (
            f"v{self._update_available.version}"
            if self._update_available is not None
            else "无"
        )
        lines.append(
            f"OTA 更新：仓库={GITHUB_REPO}；自动检查={self.settings.auto_check_updates}；"
            f"上次检查={self._last_update_check_at or self.settings.update_last_check or '无'}；"
            f"可用更新={available}；跳过版本={self.settings.update_skipped_version or '无'}；"
            f"失败退避={self.settings.update_retry_at or 0:.0f}；"
            f"错误={self._last_update_error or '无'}；下载中={self._update_downloading}；"
            f"签名公钥={UPDATE_KEY_ID or '缺失'}"
        )
        return "\n".join(lines)

    def _diagnostics_reference_warnings(self) -> tuple[str, ...]:
        if self._reference is None:
            return ()
        xau_age, fx_age = quote_ages(self._reference)
        from .reference import quote_warnings

        return quote_warnings(xau_age, fx_age)

    def _notify(self, title: str, text: str) -> None:
        if self.window.isVisible():
            QMessageBox.warning(self.window, title, text)
        elif self.tray is not None:
            self.tray.showMessage(title, text, QSystemTrayIcon.MessageIcon.Warning, 5000)
        else:
            self._toast_fallback(title, text)

    def _show_info(self, title: str, text: str) -> None:
        if self.window.isVisible():
            QMessageBox.information(self.window, title, text)
        elif self.tray is not None:
            self.tray.showMessage(title, text, QSystemTrayIcon.MessageIcon.Information, 6000)
        else:
            self._toast_fallback(title, text)

    def _toast_fallback(self, title: str, text: str) -> None:
        log.info("通知（%s）：%s", title, text)
        if not show_windows_toast(title, text):
            log.debug("Windows Toast 不可用或启动失败，仅记录日志")

    # ------------------------------------------------------------------
    # 显隐与退出
    # ------------------------------------------------------------------
    def _apply_market_status_settings(self) -> None:
        self.window.set_market_strip_mode_visibility(
            bool(
                self.settings.market_status_enabled
                and self.settings.market_status_show_full
            ),
            bool(
                self.settings.market_status_enabled
                and self.settings.market_status_show_minimal
            ),
        )
        self.window.card.market_strip.set_markets(
            self.settings.market_status_markets
        )
        self._global_calendar_warning_signature = ()
        self._warn_global_calendar_if_needed()

    def show_window(self) -> None:
        self.window.ensure_on_screen()
        self.window.show()
        self.feed.set_paused(False)
        self._apply_refresh_pacing(force=True)
        self.feed.refresh_now()
        self._reconcile_mode(force_normal=False)
        self._sync_pulse()
        self._sync_menu_checks()

    def hide_window(self) -> None:
        self._save_position()
        self.window.hide()
        # 没有启用中的到价提醒时暂停轮询省资源；有提醒时继续后台检测（并保持 10 秒刷新）。
        self.feed.set_paused(not self._has_armed_alerts())
        self._apply_refresh_pacing(force=True)
        self._sync_pulse()

    def _toggle_window(self) -> None:
        if self.window.isVisible():
            self.hide_window()
        else:
            self.show_window()

    def _on_tray_activated(self, reason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self._toggle_window()
        elif reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self.show_window()
        elif reason == QSystemTrayIcon.ActivationReason.MiddleClick:
            self.refresh_now()

    def _on_tray_message_clicked(self) -> None:
        self.show_window()
        try:
            self.window.raise_()
            self.window.activateWindow()
        except Exception:  # pragma: no cover
            pass

    def _on_close_requested(self) -> None:
        if self.tray is not None and not self._quitting:
            self.hide_window()
        else:
            self.quit()

    def quit(self) -> None:
        if self._quitting:
            return
        self._quitting = True
        self._shutdown()
        self.app.quit()

    def _on_about_to_quit(self) -> None:
        self._shutdown()

    def _shutdown(self) -> None:
        if self._shutdown_done:
            return
        self._shutdown_done = True
        self._quitting = True
        try:
            self._download_cancel.set()
            self._close_progress_dialog()
            if hasattr(self, "_tick_timer"):
                self._tick_timer.stop()
            if getattr(self, "_calendar_auto_timer", None) is not None:
                self._calendar_auto_timer.stop()
            if getattr(self, "_market_calendar_auto_timer", None) is not None:
                self._market_calendar_auto_timer.stop()
            if self._hotkey_manager is not None:
                self._hotkey_manager.stop()
                self._hotkey_manager = None
            self.feed.stop()
            self._save_position()
            self._save_settings()
            if self._snapshot is not None:
                self.store.save_cache(self._snapshot)
            self._save_reference_state(force=True)
            self._save_price_history(force=True)
            if self.tray is not None:
                self.tray.hide()
            self.window.prepare_quit()
            self.window.close()
        except Exception:  # pragma: no cover - 退出路径不应再抛异常
            log.exception("退出清理时发生异常")

    # ------------------------------------------------------------------
    # 行情回调
    # ------------------------------------------------------------------
    def refresh_now(self) -> None:
        self.window.card.refresh_btn.set_spinning(True)
        self.feed.refresh_now()

    def _on_fetch_started(self) -> None:
        if self._fetching:
            return
        self._fetching = True
        self.window.card.refresh_btn.set_spinning(True)
        if self._snapshot is None and self._state != "loading":
            self._sync_state(force=True)

    def _on_snapshot(self, snapshot: Snapshot) -> None:
        self._fetching = False
        self.window.card.refresh_btn.set_spinning(False)
        previous = self._snapshot
        tick_dir: str | None = None
        if previous is not None and abs(snapshot.price - previous.price) > 0.0005:
            tick_dir = "up" if snapshot.price > previous.price else "down"
        self._snapshot = snapshot
        self._ready = True
        self._offline = False
        self._last_synced_at = now_beijing().strftime("%H:%M:%S")
        self._last_snapshot_ok_at = now_beijing().strftime("%Y-%m-%d %H:%M:%S")
        self._reconcile_mode(tick_dir=tick_dir, force_normal=True)
        self._maybe_save_cache(snapshot)
        self._record_price_history(snapshot)
        log.info(
            "行情更新 price=%.2f high=%.2f low=%.2f prev=%.2f points=%d time=%s state=%s sync=%s source=%s",
            snapshot.price,
            snapshot.high,
            snapshot.low,
            snapshot.prev_close,
            len(snapshot.points),
            snapshot.quote_time,
            self._state,
            self._last_synced_at,
            snapshot.source,
        )

    def _on_fetch_failed(self, message: str) -> None:
        self._fetching = False
        self.window.card.refresh_btn.set_spinning(False)
        self._offline = True
        self._reconcile_mode(force_normal=True)
        log.warning("行情刷新失败: %s", message)

    def _on_reference(self, reference: IntlReference) -> None:
        """收到伦敦金 + 离岸人民币快照：开市时累计国内溢价，休市时切到参考估算。"""

        self._reference = reference
        self._reference_failed_logged = False
        self._last_reference_ok_at = now_beijing().strftime("%Y-%m-%d %H:%M:%S")
        snapshot = self._snapshot
        now = now_beijing()
        if (
            snapshot is not None
            and self._ready
            and abs(reference.fetched_at - snapshot.fetched_at) <= 30.0
            and classify_market_state(snapshot.quote_time, now) == "trading"
        ):
            premium = snapshot.price - reference.intl_cny_g
            if self._premium_tracker.add(premium, reference.fetched_at):
                self._save_reference_state()
        else:
            self._save_reference_state()
        self._reconcile_mode(force_normal=False)

    def _on_reference_failed(self, message: str) -> None:
        if not self._reference_failed_logged:
            log.info("国际金参考不可用: %s", message)
            self._reference_failed_logged = True
        if self._reference is None and self._estimate_active:
            self._estimate_active = False
            self._estimate_reason_active = None
            self._reset_estimate_series()
            self._apply_normal_display()

    def _load_reference_state(self) -> None:
        state = self.store.load_reference_state()
        samples = state.get("premium_samples")
        if isinstance(samples, list):
            self._premium_tracker = PremiumTracker(samples)
        raw = state.get("last_reference")
        if isinstance(raw, dict):
            try:
                self._reference = IntlReference.from_dict(raw)
            except (KeyError, TypeError, ValueError) as exc:
                log.info("忽略无效的休市参考缓存: %s", exc)
        history = state.get("history")
        if isinstance(history, dict):
            points = history.get("points")
            saved_at = history.get("saved_at")
            cleaned: list[tuple[str, float]] = []
            if isinstance(points, list):
                for item in points[-900:]:
                    try:
                        ts, value = str(item[0]), float(item[1])
                    except (TypeError, ValueError, IndexError):
                        continue
                    if ts and 0.0 < value < 1e9:
                        cleaned.append((ts, value))
            if (
                cleaned
                and isinstance(saved_at, (int, float))
                and not isinstance(saved_at, bool)
                and time.time() - float(saved_at) <= HISTORY_CACHE_TTL_SECONDS
            ):
                self._cached_history = cleaned
                self._cached_history_saved_at = float(saved_at)
                self._cached_history_provider = str(history.get("provider") or "cache")
                log.info("已加载历史回补缓存 points=%d", len(cleaned))

    def _save_reference_state(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._last_ref_save < 30.0:
            return
        state = {
            "premium_samples": self._premium_tracker.to_list(),
            "last_reference": self._reference.to_dict() if self._reference is not None else None,
        }
        if self._cached_history:
            state["history"] = {
                "points": [[ts, value] for ts, value in self._cached_history[-900:]],
                "saved_at": self._cached_history_saved_at,
                "provider": self._cached_history_provider or "cache",
            }
        if self.store.save_reference_state(state):
            self._last_ref_save = now

    def _preload_cached_history(self, now: datetime) -> None:
        """进入休市参考时先铺上最近缓存（短时有效），随后仍会后台刷新。"""

        if not self._cached_history:
            return
        if time.time() - self._cached_history_saved_at > HISTORY_CACHE_TTL_SECONDS:
            self._cached_history = []
            return
        start = self._reference_history_start()
        end = now + timedelta(minutes=1)
        points: list[tuple[str, float]] = []
        for ts, value in self._cached_history:
            dt = self._parse_minute(ts)
            if dt is not None and start <= dt <= end:
                points.append((ts, value))
        if not points:
            return
        self._reference_points = sorted(points)[-900:]
        self._history_from_cache = True
        self._history_provider = "cache"
        self._backfill_loaded = True
        self._backfill_state = "cached"
        log.info("休市参考使用缓存历史 points=%d", len(self._reference_points))

    def _reference_history_start(self) -> datetime:
        """休市参考历史从 AU9999 最后一个有效分钟之后开始回补。"""

        now = now_beijing()
        anchor: datetime | None = None
        if self._snapshot is not None:
            try:
                quote = datetime.strptime(self._snapshot.quote_time[:16], "%Y-%m-%d %H:%M")
                anchor = quote.replace(tzinfo=BEIJING_TZ) + timedelta(minutes=1)
            except (TypeError, ValueError):
                anchor = None
        if anchor is None:
            anchor = now - timedelta(hours=4)
        # 新浪伦敦金分时约覆盖一个交易时段、离岸人民币约 1000 分钟，最多回补 20 小时。
        return max(anchor, now - timedelta(hours=20))

    def _request_reference_history(self, force: bool = False) -> None:
        if not self.settings.offhours_reference or self._reference is None:
            return
        if self._history_thread is not None and self._history_thread.is_alive():
            return
        now_mono = time.monotonic()
        if not force and now_mono - self._last_history_request < 120.0:
            return
        self._last_history_request = now_mono
        start = self._reference_history_start()
        end = now_beijing() + timedelta(minutes=1)
        premium = self._premium_tracker.median()
        spot_xau = self._reference.xau_usd
        bridge = self.bridge

        def worker() -> None:
            try:
                points, provider = fetch_reference_history_provider(
                    start,
                    end,
                    premium,
                    timeout=10.0,
                    spot_xau_usd=spot_xau,
                )
            except Exception as exc:  # noqa: BLE001 - 历史分时失败不影响实时估算
                log.info("休市参考历史分时不可用: %s", exc)
                try:
                    bridge.history_failed.emit(str(exc) or "休市参考历史分时不可用")
                except RuntimeError:
                    pass
            else:
                try:
                    bridge.history_ready.emit((points, provider))
                except RuntimeError:
                    pass

        self._history_thread = threading.Thread(
            target=worker, name="goldpulse-reference-history", daemon=True
        )
        self._history_thread.start()

    def _on_reference_history(self, points: object) -> None:
        if not self._estimate_active or not self.settings.offhours_reference:
            return
        provider = ""
        if (
            isinstance(points, tuple)
            and len(points) == 2
            and isinstance(points[0], list)
        ):
            points, provider = points[0], str(points[1] or "")
        if not isinstance(points, list) or not points:
            self._on_reference_history_failed("历史回补没有返回有效分钟点")
            return
        merged: dict[str, float] = {}
        for item in points:
            try:
                ts, value = str(item[0]), float(item[1])
            except (TypeError, ValueError, IndexError):
                continue
            if ts and 0.0 < value < 1e9:
                merged[ts] = value
        if not merged:
            self._on_reference_history_failed("历史回补没有有效点")
            return
        # 实时抓取的最新分钟优先于历史回补（同一分钟以实时值为准）。
        merged.update(dict(self._reference_points))
        self._reference_points = sorted(merged.items())[-900:]
        self._backfill_loaded = True
        self._backfill_state = "done"
        self._history_from_cache = False
        self._history_provider = provider or "sina"
        self._cached_history = list(self._reference_points)
        self._cached_history_saved_at = time.time()
        self._cached_history_provider = self._history_provider
        self._save_reference_state(force=True)
        self._update_estimate_display()

    def _on_reference_history_failed(self, message: str) -> None:
        log.info("休市参考历史分时不可用: %s", message)
        if self._history_from_cache and self._reference_points:
            self._backfill_loaded = True
            self._backfill_state = "cached"
        else:
            self._backfill_loaded = False
            self._backfill_state = "failed"
        if (
            self._estimate_active
            and self.settings.offhours_reference
            and self._reference is not None
        ):
            self._update_estimate_display()

    def _estimate_reason(self) -> str | None:
        """返回估算原因：closed（休市）/ delayed（交易时段但 AU9999 行情未更新）。"""

        now = now_beijing()
        if not market_session_open(now):
            return "closed"
        if self._snapshot is None:
            return None
        if classify_market_state(self._snapshot.quote_time, now) != "trading":
            return "delayed"
        return None

    def _reset_estimate_series(self) -> None:
        self._reference_points.clear()
        self._backfill_loaded = False
        self._backfill_state = "loading"
        self._history_from_cache = False
        self._history_provider = ""
        self._estimate_gap = None
        self._estimate_gap_key = None

    def _normal_state(self) -> str:
        if self._offline:
            return "offline"
        if not self._ready or self._snapshot is None:
            return "loading"
        return classify_market_state(self._snapshot.quote_time)

    def _apply_normal_display(self, tick_dir: str | None = None) -> None:
        if self._snapshot is None:
            state = "offline" if self._offline else "loading"
            self._state = state
            self.window.card.set_empty(state)
        else:
            state = self._normal_state()
            self._state = state
            self.window.card.apply_snapshot(
                self._snapshot,
                state,
                tick_dir,
                self._last_synced_at,
            )
        self._sync_pulse()
        self._apply_refresh_pacing()
        self._update_tray_tooltip()
        self._check_alert()

    def _append_reference_point(self, minute_ts: str, price: float) -> None:
        points = dict(self._reference_points)
        points[minute_ts] = price
        self._reference_points = sorted(points.items())[-900:]

    def _estimate_gap_info(self) -> tuple[str, datetime, datetime] | None:
        """返回当前休市参考所在的统一轴休市带：("morning"/"evening", 起点, 终点)。"""

        now = now_beijing()
        snapshot = self._snapshot
        anchor: datetime | None = None
        key = "fallback"
        if snapshot is not None:
            try:
                anchor = datetime.strptime(snapshot.quote_time[:16], "%Y-%m-%d %H:%M").replace(
                    tzinfo=BEIJING_TZ
                ) + timedelta(minutes=1)
                key = snapshot.quote_time
            except (TypeError, ValueError):
                anchor = None
        if anchor is None:
            anchor = now - timedelta(hours=4)
        if self._estimate_gap is not None and self._estimate_gap_key == key:
            band, start, end = self._estimate_gap
            if now > end:
                end = now
                self._estimate_gap = (band, start, end)
            return self._estimate_gap

        # 从最后有效行情之后开始寻找下一段开市时间（跨周末、春节等长假自动跳过）。
        probe = anchor.replace(second=0, microsecond=0) + timedelta(minutes=1)
        next_open: datetime | None = None
        for _ in range(21 * 24 * 60):
            if market_session_open(probe):
                next_open = probe
                break
            probe += timedelta(minutes=1)
        if next_open is None or next_open <= anchor:
            next_open = anchor + timedelta(hours=6)
        minutes = anchor.hour * 60 + anchor.minute
        if 150 < minutes < 540:
            band = "morning"
        elif 930 < minutes < 1200:
            band = "evening"
        else:
            # 异常快照时间（例如节假日数据停更）：按下一开市时段归入对应休市带。
            band = "morning" if (next_open.hour == 9 and next_open.minute == 0) else "evening"
        end = max(next_open, now)
        self._estimate_gap = (band, anchor, end)
        self._estimate_gap_key = key
        return self._estimate_gap

    @staticmethod
    def _estimate_band_x(ts: str, gap: tuple[str, datetime, datetime]) -> float | None:
        band, start, end = gap
        try:
            dt = datetime.strptime(ts[:16], "%Y-%m-%d %H:%M").replace(tzinfo=BEIJING_TZ)
        except (TypeError, ValueError):
            return None
        total = (end - start).total_seconds()
        fraction = 0.0 if total <= 0 else max(0.0, min(1.0, (dt - start).total_seconds() / total))
        if band == "morning":
            return NIGHT_BAND_END + fraction * (MORNING_GAP_END - NIGHT_BAND_END)
        return DAY_BAND_END + fraction * (1.0 - DAY_BAND_END)

    def _update_estimate_display(self) -> None:
        reference = self._reference
        if reference is None:
            return
        now = now_beijing()
        reason = self._estimate_reason() or self._estimate_reason_active or "closed"
        self._estimate_reason_active = reason
        premium, dispersion, _count = self._premium_tracker.stats()
        product = self._reference_product()
        try:
            minute_ts = datetime.strptime(reference.ref_time[:16], "%Y-%m-%d %H:%M").strftime("%Y-%m-%d %H:%M")
        except (TypeError, ValueError):
            minute_ts = now.strftime("%Y-%m-%d %H:%M")
        base_price = reference.intl_cny_g + (0.0 if premium is None else premium) + product.bias
        self._append_reference_point(minute_ts, base_price)
        if not self._backfill_loaded or self._backfill_state == "cached":
            # 第一次进入休市模式、或历史回补失败后，再尝试补全最近一段参考走势。
            self._request_reference_history(force=False)

        # 长假期间（默认 >72 小时休市间隔）可选近期估算独立视图，避免全部点被压进一条窄带。
        recent_view = False
        view_points = self._reference_points
        gap: tuple[str, datetime, datetime] | None = None
        if reason == "closed":
            gap = self._estimate_gap_info()
            if (
                gap is not None
                and self.settings.long_holiday_recent
                and (gap[2] - gap[1]) > timedelta(hours=LONG_HOLIDAY_GAP_HOURS)
            ):
                cutoff = now - timedelta(hours=RECENT_ESTIMATE_HOURS)
                recent_points: list[tuple[str, float]] = []
                for ts, value in self._reference_points:
                    dt = self._parse_minute(ts)
                    if dt is not None and cutoff <= dt <= now + timedelta(minutes=1):
                        recent_points.append((ts, value))
                if len(recent_points) >= 2:
                    recent_view = True
                    view_points = recent_points

        indexed = [(i, value, ts) for i, (ts, value) in enumerate(view_points)]
        chart_data: UnifiedChartData | None = None
        estimate_x_points: list[tuple[float, float, str]] = []
        if recent_view:
            chart_data = None
        elif reason == "delayed":
            # 交易时段内 AU9999 行情未更新：估算段按真实时间落在当前交易时段，
            # 而不是塞进休市带。
            session_start, session_end = self._current_session_window(now)
            for ts, value in self._reference_points:
                dt = self._parse_minute(ts)
                if dt is None or not (session_start <= dt <= session_end):
                    continue
                slot = session_slot(ts)
                if slot is None:
                    continue
                estimate_x_points.append((unified_slot_x(slot), value, ts))
        else:
            if gap is None:
                gap = self._estimate_gap_info()
            for ts, value in self._reference_points:
                x = self._estimate_band_x(ts, gap) if gap is not None else None
                if x is not None:
                    estimate_x_points.append((x, value, ts))
        if estimate_x_points and not recent_view:
            snapshot = self._snapshot
            chart_data = UnifiedChartData(
                session_points=list(snapshot.points) if snapshot is not None else [],
                session_high=snapshot.high if snapshot is not None else None,
                session_low=snapshot.low if snapshot is not None else None,
                prev_close=snapshot.prev_close if snapshot is not None else 0.0,
                estimate_x_points=estimate_x_points,
            )
        xau_age, fx_age = quote_ages(reference, now=now.timestamp())
        connect_estimate = self._backfill_state in ("done", "cached")
        estimate = build_reference_estimate(
            reference,
            premium,
            indexed,
            product.band,
            chart=chart_data,
            reason=reason,
            product=product.key,
            dispersion=dispersion,
            backfill=self._backfill_state,
            xau_age_seconds=xau_age,
            fx_age_seconds=fx_age,
            spread=product.spread,
            bias=product.bias,
            history_provider=self._history_provider,
            recent_view=recent_view,
            connect_estimate=connect_estimate,
            product_custom=product.custom,
        )
        self._estimate_active = True
        self._state = "estimate"
        self.window.card.apply_estimate(estimate)
        self._apply_refresh_pacing()
        self._sync_pulse()
        self._update_tray_tooltip()
        self._check_alert()

    @staticmethod
    def _parse_minute(ts: str) -> datetime | None:
        try:
            return datetime.strptime(str(ts)[:16], "%Y-%m-%d %H:%M").replace(tzinfo=BEIJING_TZ)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _current_session_window(now: datetime) -> tuple[datetime, datetime]:
        """返回 now 所在交易时段的起点与当前时间。"""

        minutes = now.hour * 60 + now.minute
        if 9 * 60 <= minutes <= 15 * 60 + 30:
            return now.replace(hour=9, minute=0, second=0, microsecond=0), now
        if minutes >= 20 * 60:
            return now.replace(hour=20, minute=0, second=0, microsecond=0), now
        start = (now - timedelta(days=1)).replace(
            hour=20, minute=0, second=0, microsecond=0
        )
        return start, now

    def _reconcile_mode(self, tick_dir: str | None = None, force_normal: bool = False) -> None:
        """决定当前显示 AU9999 实盘还是参考估算（休市 / 行情延迟）。"""

        reason: str | None = None
        if self.settings.offhours_reference and self._reference is not None:
            reason = self._estimate_reason()
        if reason is not None:
            if not self._estimate_active or reason != self._estimate_reason_active:
                self._estimate_active = True
                self._estimate_reason_active = reason
                self._reset_estimate_series()
                self._preload_cached_history(now_beijing())
                self._last_history_request = 0.0
                self._request_reference_history(force=True)
            self._update_estimate_display()
            return
        was_estimate = self._estimate_active
        self._estimate_active = False
        self._estimate_reason_active = None
        if was_estimate:
            self._reset_estimate_series()
        if force_normal or was_estimate:
            self._apply_normal_display(tick_dir)
        else:
            self._sync_pulse()

    def _sync_state(self, force: bool = False) -> None:
        self._reconcile_mode(force_normal=force)

    def _sync_pulse(self) -> None:
        enabled = (
            self._state == "trading"
            and self._ready
            and not self._offline
            and self.window.isVisible()
        )
        self.window.set_animating(enabled)

    def _desired_feed_interval(self) -> int:
        """交易时用用户间隔；休市/周末放慢；启用中的到价提醒至少 10 秒。"""

        user = int(self.settings.refresh_seconds)
        if self._has_armed_alerts():
            return min(user, ALERT_REFRESH_SECONDS)
        now = now_beijing()
        if market_session_open(now):
            return user
        try:
            holiday = is_trading_holiday(now.date())
        except Exception:  # pragma: no cover - 日历异常不应影响轮询
            holiday = False
        slow = (
            WEEKEND_CLOSED_REFRESH_SECONDS
            if (now.weekday() >= 5 or holiday)
            else CLOSED_REFRESH_SECONDS
        )
        return max(user, slow)

    def _apply_refresh_pacing(self, force: bool = False) -> None:
        desired = self._desired_feed_interval()
        if force or desired != self._effective_interval:
            self._effective_interval = desired
            self.feed.set_interval(desired)
        if desired != self._displayed_refresh_seconds:
            self._displayed_refresh_seconds = desired
            self.window.card.set_refresh_seconds(desired)

    def _on_tick(self) -> None:
        # 1 秒节拍：跨入/跨出交易时段时即时恢复/放慢轮询；到价提醒独立于界面刷新间隔检查。
        if self._snooze_resume_pending and not self._alert_snoozed():
            self._snooze_resume_pending = False
            if (
                not self.window.isVisible()
                and self._has_alert_targets()
                and not self.settings.alert_paused
            ):
                self.feed.set_paused(False)
        self._apply_refresh_pacing()
        if self._has_armed_alerts():
            self._check_alert()
        now_mono = time.monotonic()
        if self.settings.market_alerts_enabled and now_mono >= self._market_alert_next_at:
            self._market_alert_next_at = now_mono + 15.0
            self._check_market_alerts()
        today = now_beijing().date()
        if self._global_calendar_warning_day != today:
            self._warn_global_calendar_if_needed()

    def _update_tray_tooltip(self) -> None:
        if self.tray is None:
            return
        state_label = STATE_LABELS.get(self._state, self._state)
        if self._state == "estimate" and self._reference is not None and self._estimate_active:
            premium, _dispersion, _count = self._premium_tracker.stats()
            product = self._reference_product()
            price = self._reference.intl_cny_g + (0.0 if premium is None else premium) + product.bias
            label = "延迟估算" if self._estimate_reason_active == "delayed" else (
                "近期估算" if self.window.card._estimate_recent else "参考估算"
            )
            text = f"金脉 · 积存金参考  ¥{price:.2f}  ·  {label}"
        elif self._snapshot is not None:
            change = self._snapshot.change
            arrow = "▲" if change > 1e-9 else ("▼" if change < -1e-9 else "•")
            text = (
                f"金脉 · AU9999  ¥{self._snapshot.price:.2f}  "
                f"{arrow}{abs(self._snapshot.change_pct):.2f}%  ·  {state_label}"
            )
        else:
            text = f"金脉 · AU9999 · {state_label}"
        if calendar_status().get("expired"):
            text += " · 日历需更新"
        elif calendar_status().get("error"):
            text += " · 日历有误"
        if self.settings.click_through:
            text += " · 点击穿透"
        self.tray.setToolTip(text[:127])

    # ------------------------------------------------------------------
    # 设置与缓存
    # ------------------------------------------------------------------
    def _save_settings(self) -> None:
        self.store.save(self.settings)

    def _save_position(self) -> None:
        self.settings.x = self.window.x()
        self.settings.y = self.window.y()

    def _on_position_changed(self, x: int, y: int) -> None:
        self.settings.x = int(x)
        self.settings.y = int(y)
        self._save_settings()

    def _on_scale_changed(self, scale: float) -> None:
        self.settings.ui_scale = round(float(scale), 2)
        self._save_settings()

    def _apply_initial_state(self) -> None:
        if self.settings.click_through and self.tray is None:
            self.settings.click_through = False
            self._save_settings()
            log.warning("系统托盘不可用，已禁用点击穿透设置，避免无法关闭")
        self.window.set_click_through(bool(self.settings.click_through))
        self._apply_display_mode()
        self.window.card.set_refresh_seconds(self.settings.refresh_seconds)

    def _apply_display_mode(self) -> None:
        """应用显示模式，并套用该模式自己的背景透明度。"""

        minimal = self.settings.display_mode == DISPLAY_MODE_MINIMAL
        self.window.set_ghost_mode(minimal)
        self.window.card.set_alpha(
            self.settings.minimal_alpha if minimal else self.settings.background_alpha
        )

    def _maybe_save_cache(self, snapshot: Snapshot) -> None:
        key = (snapshot.quote_time, round(snapshot.price, 2), len(snapshot.points))
        now = time.monotonic()
        if self._last_cache_key is None or (
            key != self._last_cache_key and now - self._last_cache_save >= 15.0
        ):
            if self.store.save_cache(snapshot):
                self._last_cache_key = key
                self._last_cache_save = now

    def _on_screens_changed(self, *_args) -> None:
        self.window.ensure_on_screen()


# ---------------------------------------------------------------------------
# 应用入口辅助
# ---------------------------------------------------------------------------

def configure_logging(store: SettingsStore, debug: bool = False) -> None:
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    if root.handlers:
        return
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        store.home.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            store.log_path, maxBytes=256 * 1024, backupCount=1, encoding="utf-8"
        )
        handler.setFormatter(formatter)
        root.addHandler(handler)
    except OSError:
        pass
    if debug and sys.stderr is not None:
        stream = logging.StreamHandler(sys.stderr)
        stream.setFormatter(formatter)
        root.addHandler(stream)
    if not root.handlers:
        root.addHandler(logging.NullHandler())


def _install_excepthook() -> None:
    def hook(exc_type, exc, tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc, tb)
            return
        log.critical("未捕获异常", exc_info=(exc_type, exc, tb))
        if sys.stderr is not None:
            try:
                sys.__excepthook__(exc_type, exc, tb)
            except Exception:
                pass

    sys.excepthook = hook


def reset_settings_file(store: SettingsStore) -> Path | None:
    """Reset settings.json to defaults, keeping a raw backup for recovery."""

    backup: Path | None = None
    try:
        store.home.mkdir(parents=True, exist_ok=True)
        if store.settings_path.is_file():
            stamp = time.strftime("%Y%m%d-%H%M%S")
            backup = store.home / f"settings-reset-backup-{stamp}.json"
            shutil.copy2(store.settings_path, backup)
    except OSError:
        log.warning("备份待重置设置失败", exc_info=True)
        backup = None
    store.save(Settings())
    return backup


def run(argv: list[str] | None = None) -> int:
    args = list(sys.argv if argv is None else argv)
    debug = "--debug" in args
    self_test = "--self-test" in args
    reset_settings = "--reset-settings" in args
    args = [
        arg
        for arg in args
        if arg not in ("--debug", "--self-test", "--reset-settings")
    ]
    if self_test:
        # 打包自检模式：不显示窗口、不联网、不写用户配置。
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

    if self_test:
        if os.environ.get("GOLDPULSE_HOME"):
            selftest_home = Path(os.environ["GOLDPULSE_HOME"]) / "selftest-home"
            shutil.rmtree(selftest_home, ignore_errors=True)
        else:
            selftest_home = Path(tempfile.mkdtemp(prefix="goldpulse-selftest-"))
        store = SettingsStore(selftest_home)
    else:
        store = SettingsStore()
    configure_logging(store, debug=debug)
    if reset_settings:
        backup = reset_settings_file(store)
        log.info(
            "已按 --reset-settings 恢复默认设置%s",
            f"，原设置备份: {backup}" if backup is not None else "",
        )
    _install_excepthook()

    app = QApplication(args)
    app.setApplicationName("GoldPulse")
    app.setOrganizationName("GoldPulse")
    app.setApplicationDisplayName(APP_DISPLAY_NAME)
    app.setApplicationVersion(__version__)
    app.setQuitOnLastWindowClosed(False)
    app.setWindowIcon(make_app_icon())
    theme.apply_app_theme(app)

    if self_test:
        return _run_self_test(app, store)

    lock: QLockFile | None = None
    try:
        store.home.mkdir(parents=True, exist_ok=True)
        candidate = QLockFile(str(store.home / "goldpulse.lock"))
        candidate.setStaleLockTime(30000)
        if not candidate.tryLock(150):
            QMessageBox.information(
                None,
                "金脉 GoldPulse",
                "金价悬浮窗已经在运行。\n请在桌面右上角或系统托盘查看。",
            )
            return 0
        lock = candidate
    except OSError:
        log.info("无法创建单实例锁，继续启动")

    controller = GoldPulseController(app, store=store)
    exit_code = app.exec()
    del controller
    if lock is not None:
        lock.unlock()
    return exit_code


def _self_test_snapshot() -> Snapshot:
    return Snapshot(
        price=779.0,
        prev_close=789.58,
        open=787.49,
        high=793.0,
        low=778.0,
        change=-10.58,
        change_pct=-1.34,
        quote_time="2026-12-22 12:53",
        fetched_at=time.time(),
        source=PRIMARY_SOURCE,
        points=[
            (0, 789.58, "2026-12-21 20:00"),
            (240, 788.20, "2026-12-22 00:00"),
            (390, 786.50, "2026-12-22 02:30"),
            (391, 786.10, "2026-12-22 09:01"),
            (570, 778.00, "2026-12-22 12:00"),
            (623, 779.00, "2026-12-22 12:53"),
        ],
    )


def _run_self_test(app: QApplication, store: SettingsStore) -> int:
    """对打包产物做无窗口冒烟自检（--self-test）。"""

    from .widgets import (
        CARD_H,
        CARD_W,
        GHOST_H,
        GHOST_STRIP_EXTRA,
        GHOST_W,
        WINDOW_H,
        WINDOW_W,
    )
    from .reference import ReferenceEstimate, UnifiedChartData
    from .trading_calendar import calendar_status
    from .global_markets import market_status, validate_market_calendars
    from .updater import (
        GITHUB_REPO,
        UPDATE_KEY_ID,
        UPDATE_PUBLIC_MODULUS,
        current_install_dir,
        is_frozen_app,
        parse_version,
        update_helper_path,
    )

    report_path = os.environ.get("GOLDPULSE_SELFTEST_LOG")
    controller: GoldPulseController | None = None
    report = ""
    ok = False
    try:
        controller = GoldPulseController(app, store=store, start_feed=False, show_window=True)
        app.processEvents()
        card = controller.window.card
        snap = _self_test_snapshot()
        controller._on_snapshot(snap)
        app.processEvents()
        assert card.price_display._price == snap.price, "最新价未更新"
        assert card.range_panel._high == snap.high and card.range_panel._low == snap.low, "最高/最低未更新"
        assert len(card.chart._points) == len(snap.points), "分时点数量不符"
        assert "同步" in card.time_label.text(), "缺少秒级同步时间"
        assert card.chart._sync_flash > 0.0, "端点同步光环未触发"
        calendar = calendar_status()
        assert calendar["loaded_from"] == "bundled", "未从内置 holidays.json 载入休市日历"
        assert calendar["holiday_count"] >= 60 and str(calendar["latest"]) == "2027-12-31", "休市日历覆盖异常"
        assert calendar["error"] is None, f"休市日历加载错误: {calendar['error']}"
        market_ids = validate_market_calendars()
        assert set(market_ids) == {
            "sge",
            "lbma",
            "comex",
            "ose",
            "mcx",
            "dgcx",
            "hkgx",
        }, "全球市场日历不完整"
        from datetime import timezone
        assert market_status(
            "comex", datetime(2026, 1, 5, 15, 0, tzinfo=timezone.utc)
        ).is_open, "全球市场日历状态计算失败"
        assert controller.act_reference_params and controller.act_alert_paused, "新设置菜单缺失"
        assert GITHUB_REPO == "likanchen/gold-pulse" and parse_version(__version__), "OTA 配置缺失"
        assert UPDATE_KEY_ID and UPDATE_PUBLIC_MODULUS.bit_length() >= 3072, "OTA 签名公钥缺失"
        if is_frozen_app():
            assert update_helper_path(current_install_dir()) is not None, "更新辅助程序缺失"
        assert controller.act_click_through and controller.act_history, "新增菜单缺失"
        assert controller.act_check_update.text().startswith("检查更新"), "更新菜单缺失"

        def checked_alphas() -> list[float]:
            return [value for value, action in controller.alpha_actions.items() if action.isChecked()]

        def checked_minimal_alphas() -> list[float]:
            return [
                value
                for value, action in controller.minimal_alpha_actions.items()
                if action.isChecked()
            ]

        def checked_display_modes() -> list[str]:
            return [
                value
                for value, action in controller.display_actions.items()
                if action.isChecked()
            ]

        assert checked_display_modes() == ["full"], f"初始显示模式异常: {checked_display_modes()}"
        assert checked_alphas() == [0.82], f"初始勾选异常: {checked_alphas()}"
        assert checked_minimal_alphas() == [0.0], "精简背景初始勾选异常"
        assert controller.alpha_menu.menuAction().isVisible(), "完整卡片背景菜单未显示"
        assert not controller.minimal_alpha_menu.menuAction().isVisible(), "完整卡片模式却显示精简背景菜单"
        for target in (0.70, 1.00, 0.92, 0.82):
            controller.alpha_actions[target].trigger()
            app.processEvents()
            assert checked_alphas() == [target], f"不透明度互斥失败 target={target} got={checked_alphas()}"

        controller.display_actions["minimal"].trigger()
        app.processEvents()
        assert checked_display_modes() == ["minimal"], "精简模式未唯一勾选"
        assert checked_alphas() == [0.82], "切换精简模式不应改动完整卡片透明度"
        assert checked_minimal_alphas() == [0.0], "精简模式默认应为全透明背景"
        assert controller.alpha_menu.menuAction().isVisible() is False, "精简模式仍显示完整卡片背景菜单"
        assert controller.minimal_alpha_menu.menuAction().isVisible(), "精简模式未显示精简背景菜单"
        assert card._ghost and controller.window._ghost, "未进入精简模式"
        assert card._alpha == 0.0, "精简模式默认背景应为全透明"
        assert (controller.window.width(), controller.window.height()) == (GHOST_W, GHOST_H), "精简模式尺寸不符"
        assert card.header_widget.isHidden() and card.footer_widget.isHidden(), "标题/页脚未隐藏"
        assert card.market_strip.isVisible(), "精简模式缺少市场状态条"
        assert card.chart.geometry().bottom() == (
            GHOST_H - 4 - GHOST_STRIP_EXTRA
        ), "精简折线布局不符"
        assert card.price_display._price == snap.price, "切换精简模式后价格丢失"
        assert not controller.window.grab().isNull(), "精简透明模式渲染失败"

        controller.minimal_alpha_actions[0.40].trigger()
        app.processEvents()
        assert controller.settings.minimal_alpha == 0.40 and card._alpha == 0.40, "精简背景透明度未应用"
        assert controller.settings.background_alpha == 0.82, "精简背景透明度不应影响完整卡片"
        assert (controller.window.width(), controller.window.height()) == (GHOST_W, GHOST_H), "精简带底尺寸不符"
        assert card.header_widget.isHidden() and card.footer_widget.isHidden(), "精简带底不应恢复标题/页脚"
        assert not controller.window.grab().isNull(), "精简带底模式渲染失败"

        controller.display_actions["full"].trigger()
        app.processEvents()
        assert checked_display_modes() == ["full"], "切回完整卡片模式失败"
        assert checked_alphas() == [0.82], "切回卡片勾选异常"
        assert checked_minimal_alphas() == [0.40], "精简背景勾选未保留"
        assert card._alpha == 0.82, "完整卡片背景透明度未恢复"
        assert not card._ghost, "未退出精简模式"
        assert (controller.window.width(), controller.window.height()) == (WINDOW_W, WINDOW_H), "卡片尺寸不符"
        assert card.price_display._price == snap.price, "切回卡片后价格丢失"
        assert not controller.window.grab().isNull(), "卡片模式渲染失败"
        card.chart._hover_index = 2
        assert not card.chart.grab().isNull(), "悬停提示渲染失败"

        # 缩放：程序化设置 1.25 与恢复默认 1.0。
        assert controller.window.grip.isVisible(), "缩放手柄未显示"
        controller.window.set_ui_scale(1.25)
        app.processEvents()
        assert controller.window._ui_scale == 1.25, "缩放比例未应用"
        assert card.width() == round(CARD_W * 1.25) and card.height() == round(CARD_H * 1.25), "缩放后卡片尺寸不符"
        assert card.price_display.height() == round(64 * 1.25), "缩放后价格行高度不符"
        assert not controller.window.grab().isNull(), "缩放后渲染失败"
        controller.act_reset_scale.trigger()
        app.processEvents()
        assert controller.window._ui_scale == 1.0, "恢复默认大小失败"
        assert (controller.window.width(), controller.window.height()) == (WINDOW_W, WINDOW_H), "恢复默认尺寸不符"

        # 休市估算视图：完整卡片与精简模式都能渲染，且不会破坏后续实盘视图。
        estimate = ReferenceEstimate(
            price=778.0,
            low=774.0,
            high=782.0,
            premium=2.5,
            calibrated=True,
            points=[
                (0, 777.6, "2026-12-22 15:31"),
                (1, 778.0, "2026-12-22 15:32"),
            ],
            ref_time="2026-12-22 15:32:10",
            xau_usd=3594.0,
            usdcnh=6.714,
            chart=UnifiedChartData(
                session_points=list(snap.points),
                session_high=snap.high,
                session_low=snap.low,
                prev_close=snap.prev_close,
                estimate_x_points=[
                    (0.92, 777.6, "2026-12-22 15:31"),
                    (0.93, 778.0, "2026-12-22 15:32"),
                ],
            ),
        )
        card.apply_estimate(estimate)
        app.processEvents()
        assert card._estimate_mode and card.title_label.text() == "积存金参考", "估算视图未启用"
        assert card.chart._view_mode == "estimate" and card.chart._axis_mode == "unified", "估算视图未接入统一交易轴"
        assert card.chart._estimate_start_index == len(snap.points), "估算视图未保留 AU9999 实盘段"
        assert not controller.window.grab().isNull(), "估算视图渲染失败"
        controller.window.set_ghost_mode(True)
        app.processEvents()
        assert card._estimate_mode and card.chart._view_mode == "estimate", "全透明估算视图异常"
        assert not controller.window.grab().isNull(), "全透明估算视图渲染失败"
        controller.window.set_ghost_mode(False)
        app.processEvents()

        ok = True
        report = (
            "SELFTEST OK\n"
            f"price={snap.price:.2f} high={snap.high:.2f} low={snap.low:.2f} points={len(snap.points)}\n"
            f"display_checks=exclusive; ghost={GHOST_W}x{GHOST_H}; card={WINDOW_W}x{WINDOW_H}\n"
            f"calendar={calendar['earliest']}~{calendar['latest']} ({calendar['holiday_count']} holidays)\n"
        )
    except Exception:  # noqa: BLE001
        report = "SELFTEST FAILED\n" + traceback.format_exc()
        log.exception("打包自检失败")
    finally:
        if controller is not None:
            controller._shutdown()
    if report_path:
        try:
            Path(report_path).write_text(report, encoding="utf-8")
        except OSError:
            pass
    return 0 if ok else 1
