from __future__ import annotations

import os
import json
import sys
import tempfile
import time
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QPoint, QRect, Qt  # noqa: E402
from PySide6.QtGui import QGuiApplication  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from goldpulse import MAX_UI_SCALE, MIN_UI_SCALE, __version__  # noqa: E402
from goldpulse import theme  # noqa: E402
from goldpulse.app import GoldPulseController, reset_settings_file  # noqa: E402
from goldpulse.global_markets import (  # noqa: E402
    clear_market_cache,
    market_info,
    parse_market_calendar_text,
)
from goldpulse.market import (  # noqa: E402
    BEIJING_TZ,
    KLINE_SOURCE,
    PRIMARY_SOURCE,
    Snapshot,
    build_snapshot,
    unified_slot_x,
)
from goldpulse.reference import (  # noqa: E402
    BACKUP_PROVIDER_EASTMONEY,
    DEFAULT_BAND_YUAN,
    get_reference_product,
    parse_sina_reference,
)
from goldpulse.settings import Settings, SettingsStore  # noqa: E402
from goldpulse.trading_calendar import (  # noqa: E402
    calendar_status,
    load_bundled_calendar,
    parse_calendar_text,
)
from goldpulse.widgets import (  # noqa: E402
    CARD_H,
    CARD_W,
    GHOST_H,
    GHOST_STRIP_EXTRA,
    GHOST_W,
    MARKET_STRIP_EXTRA,
    WINDOW_H,
    WINDOW_W,
)
from goldpulse.window import (  # noqa: E402
    EDGE_SNAP_PX,
    click_through_exstyle,
    snap_position_to_edges,
)
from goldpulse.updater import (  # noqa: E402
    UpdateInfo,
    mark_update_ready,
    write_pending_update,
)


def mock_snapshot(price: float = 779.0, source: str | None = None) -> Snapshot:
    quote = {
        "data": {
            "f43": int(price * 100),
            "f44": 79300,
            "f45": 77800,
            "f46": 78749,
            "f57": "AU9999",
            "f58": "黄金9999",
            "f60": 78958,
        }
    }
    trends = {
        "data": {
            "trends": [
                "2026-12-21 20:00,789.58",
                "2026-12-22 02:30,788.00",
                "2026-12-22 09:01,785.00",
                "2026-12-22 12:00,778.00",
                "2026-12-22 12:53,779.00",
            ]
        }
    }
    snap = build_snapshot(quote, trends, fetched_at=1.0)
    snap.source = source or PRIMARY_SOURCE
    return snap


SINA_REF_TEXT = (
    'var hq_str_hf_XAU="3594.26,3618.680,3594.26,3594.61,3629.84,3588.97,'
    '15:53:00,3618.68,3620.14,0,0,0,2026-12-22,伦敦金（现货黄金）";\n'
    'var hq_str_fx_susdcnh="15:53:20,6.714000,6.714300,6.709000,88,6.709000,'
    '6.715900,6.707100,6.714000,离岸人民币（香港）,0.070000,0.005000,0.001312,,'
    '6.995700,6.642700,,2026-12-22";'
)


def newer_calendar_text() -> str:
    payload = json.loads(
        (ROOT / "goldpulse" / "holidays.json").read_text(encoding="utf-8")
    )
    payload["source"] = "测试远端休市日历"
    payload["updated_at"] = "2027-01-01"
    payload["coverage"] = ["2026-01-01", "2028-12-31"]
    payload["holidays"]["2028-01-01"] = "2028 元旦"
    return json.dumps(payload, ensure_ascii=False)


def newer_market_text(market_id: str = "comex") -> str:
    payload = json.loads(
        (ROOT / "goldpulse" / "market_calendars" / f"{market_id}.json").read_text(
            encoding="utf-8"
        )
    )
    payload["updated_at"] = "2027-02-01"
    return json.dumps(payload, ensure_ascii=False)


class FakeAlertDialog:
    def __init__(self, values: dict, accepted: bool = True) -> None:
        self._values = values
        self._accepted = accepted
        self.init_args = None

    def exec(self) -> int:
        return 1 if self._accepted else 0

    def values(self) -> dict:
        return dict(self._values)

    def deleteLater(self) -> None:  # noqa: N802
        pass


class FakeParamsDialog:
    values_to_return: dict = {}

    def __init__(self, parent, product) -> None:
        self.product = product

    def exec(self) -> int:
        return 1

    def values(self) -> dict:
        return dict(self.values_to_return)

    def deleteLater(self) -> None:  # noqa: N802
        pass


class FakeUpdateDialog:
    choice_to_return = "later"

    def __init__(self, parent, update, current_version, can_install) -> None:
        self.update = update
        self.current_version = current_version
        self.can_install = can_install
        self.choice = "later"

    def exec(self) -> int:
        self.choice = self.choice_to_return
        return 1

    def deleteLater(self) -> None:  # noqa: N802
        pass


class FakeSettingsDialog:
    values_to_return: dict = {}

    def __init__(self, parent, settings, *, tray_available: bool = True) -> None:
        self.parent = parent
        self.settings = settings
        self.tray_available = tray_available

    def exec(self) -> int:
        return 1

    def values(self) -> dict:
        return dict(self.values_to_return)

    def deleteLater(self) -> None:  # noqa: N802
        pass


class FakeMarketCalendarDialog:
    values_to_return: dict = {}
    check_requested = False
    import_sge_requested = False
    restore_sge_requested = False

    def __init__(self, parent, settings, **kwargs) -> None:
        self.parent = parent
        self.settings = settings

    def exec(self) -> int:
        return 1

    def values(self) -> dict:
        return dict(self.values_to_return)

    def deleteLater(self) -> None:  # noqa: N802
        pass


SAMPLE_UPDATE = UpdateInfo(
    tag="v2.0.0",
    version="2.0.0",
    name="GoldPulse 2.0.0",
    notes="- OTA 测试更新\n- 第二行说明",
    html_url="https://github.com/likanchen/gold-pulse/releases/tag/v2.0.0",
    published_at="2026-12-23T08:00:00Z",
    asset_name="GoldPulse-portable-v2.0.0.zip",
    download_url=(
        "https://github.com/likanchen/gold-pulse/releases/download/v2.0.0/"
        "GoldPulse-portable-v2.0.0.zip"
    ),
    size=1234567,
    sha256="a" * 64,
)


def set_alert_via_dialog(
    ctrl,
    *,
    upper=None,
    lower=None,
    percent=None,
    repeat=False,
    muted=False,
    paused=False,
    accepted=True,
):
    fake = FakeAlertDialog(
        {
            "upper": upper,
            "lower": lower,
            "percent": percent,
            "repeat": repeat,
            "muted": muted,
            "paused": paused,
        },
        accepted=accepted,
    )
    with patch("goldpulse.app.AlertDialog", return_value=fake):
        ctrl.act_set_alert.trigger()
    return fake


class UiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["goldpulse-tests"])
        theme.apply_app_theme(cls.app)

    def setUp(self):
        # 旧测试用固定历史时间戳；先用“新鲜报价”模拟，陈旧报价由专门测试覆盖。
        self._age_patch = patch("goldpulse.app.quote_ages", return_value=(0.0, 0.0))
        self._age_patch.start()
        self.addCleanup(self._age_patch.stop)
        # 固定交易时段内的“当前时间”，避免测试在收盘后/周末受轮询节流和时段影响。
        self._now_patch = patch(
            "goldpulse.app.now_beijing",
            return_value=datetime(2026, 12, 23, 10, 0, tzinfo=BEIJING_TZ),
        )
        self._now_patch.start()
        self.addCleanup(self._now_patch.stop)
        self._tmp = tempfile.TemporaryDirectory()
        self.store = SettingsStore(Path(self._tmp.name))
        self.controller = GoldPulseController(
            self.app, store=self.store, start_feed=False, show_window=True
        )
        self.app.processEvents()

    def tearDown(self):
        try:
            self.controller._shutdown()
        finally:
            self.app.processEvents()
            self._tmp.cleanup()

    def _enter_closed_estimate(self, ctrl, *, ref_text=SINA_REF_TEXT, price=779.0):
        ref = parse_sina_reference(ref_text, fetched_at=time.time())
        snap = mock_snapshot(price)
        snap.fetched_at = ref.fetched_at
        with patch.object(ctrl, "_request_reference_history", return_value=None):
            with patch("goldpulse.app.market_session_open", return_value=True), \
                    patch("goldpulse.app.classify_market_state", return_value="trading"):
                ctrl._on_snapshot(snap)
                ctrl._on_reference(ref)
            with patch("goldpulse.app.market_session_open", return_value=False), \
                    patch("goldpulse.app.classify_market_state", return_value="closed"):
                ctrl._on_reference(
                    parse_sina_reference(ref_text, fetched_at=ref.fetched_at + 10.0)
                )
        return ref

    def test_layout_geometry_is_consistent(self):
        self.assertEqual(self.controller.window.size().width(), WINDOW_W)
        self.assertEqual(self.controller.window.size().height(), WINDOW_H)
        card = self.controller.window.card
        self.assertEqual(card.width(), CARD_W)
        self.assertEqual(card.height(), CARD_H)
        self.assertTrue(card.chart.geometry().bottom() < card.footer_widget.geometry().top())
        self.assertTrue(card.chart.geometry().bottom() < card.market_strip.geometry().top())
        self.assertTrue(
            card.market_strip.geometry().bottom() < card.footer_widget.geometry().top()
        )
        self.assertTrue(card.price_display.geometry().bottom() < card.range_panel.geometry().top())
        self.assertTrue(card.range_panel.geometry().bottom() < card.chart.geometry().top())

    def test_snapshot_update_changes_price_high_low_and_chart(self):
        ctrl = self.controller
        snap = mock_snapshot(779.0)
        with patch("goldpulse.app.classify_market_state", return_value="trading"):
            ctrl._on_snapshot(snap)
        self.app.processEvents()
        card = ctrl.window.card
        self.assertEqual(card.price_display._price, 779.0)
        self.assertEqual(card.price_display._prev_close, 789.58)
        self.assertAlmostEqual(card.range_panel._high, 793.0)
        self.assertAlmostEqual(card.range_panel._low, 778.0)
        self.assertEqual(len(card.chart._points), 5)
        self.assertEqual(card.chart._slots[0], 0.0)
        self.assertAlmostEqual(card.chart._slots[-1], unified_slot_x(570 + 53))
        self.assertEqual(card.chart._view_mode, "live")
        self.assertEqual(card.chart._axis_mode, "unified")
        self.assertEqual(card.chart._estimate_start_index, len(snap.points))
        self.assertEqual(card.status_pill._label, "交易中")
        self.assertRegex(card.time_label.text(), r"^行情 12:53 · 同步 \d{2}:\d{2}:\d{2}$")
        self.assertEqual(card.fresh_label.text(), "每 10 秒刷新")
        self.assertTrue(ctrl._state == "trading")
        self.assertTrue(card.chart._state == "trading")
        self.assertTrue(ctrl.window._pulse_timer.isActive())

    def test_tick_direction_flash_on_price_move(self):
        ctrl = self.controller
        snap = mock_snapshot(779.0)
        with patch("goldpulse.app.classify_market_state", return_value="trading"):
            ctrl._on_snapshot(snap)
            ctrl._on_snapshot(mock_snapshot(780.0))
        # 与上一笔相比上涨：国内配色为红，并触发闪烁动画。
        self.assertEqual(ctrl.window.card.price_display._tick_color, theme.UP)
        self.assertGreater(ctrl.window.card.price_display._flash, 0.0)

    def test_failure_keeps_last_data_and_goes_offline_then_recovers(self):
        ctrl = self.controller
        snap = mock_snapshot(779.0)
        with patch("goldpulse.app.classify_market_state", return_value="trading"):
            ctrl._on_snapshot(snap)
            ctrl._on_fetch_failed("boom")
        self.assertEqual(ctrl._state, "offline")
        self.assertEqual(ctrl.window.card.status_pill._label, "连接中断")
        self.assertIn("连接中断", ctrl.window.card.fresh_label.text())
        self.assertEqual(ctrl.window.card.price_display._price, 779.0)
        self.assertEqual(len(ctrl.window.card.chart._points), 5)
        self.assertFalse(ctrl.window._pulse_timer.isActive())
        with patch("goldpulse.app.classify_market_state", return_value="trading"):
            ctrl._on_snapshot(mock_snapshot(779.5))
        self.assertEqual(ctrl._state, "trading")
        self.assertEqual(ctrl.window.card.status_pill._label, "交易中")
        self.assertTrue(ctrl.window._pulse_timer.isActive())

    def test_offline_with_no_previous_data_stays_empty(self):
        ctrl = self.controller
        ctrl._on_fetch_failed("boom")
        card = ctrl.window.card
        self.assertEqual(ctrl._state, "offline")
        self.assertIsNone(card.price_display._price)
        self.assertEqual(card.time_label.text(), "连接中断")
        self.assertEqual(card.chart._state, "offline")
        self.assertEqual(card.chart._points, [])

    def test_menu_interval_and_alpha_actions_update_state_and_disk(self):
        ctrl = self.controller
        with patch("goldpulse.app.classify_market_state", return_value="trading"):
            ctrl._on_snapshot(mock_snapshot(779.0))
        ctrl._on_interval_triggered(ctrl.interval_actions[15])
        self.assertEqual(ctrl.settings.refresh_seconds, 15)
        self.assertEqual(ctrl.window.card.fresh_label.text(), "每 15 秒刷新")
        self.assertEqual(self.store.load().refresh_seconds, 15)
        ctrl._on_alpha_triggered(ctrl.alpha_actions[0.92])
        self.assertEqual(ctrl.settings.background_alpha, 0.92)
        self.assertAlmostEqual(ctrl.window.card._alpha, 0.92)
        self.assertAlmostEqual(self.store.load().background_alpha, 0.92)
        self.assertEqual(
            [value for value, action in ctrl.alpha_actions.items() if action.isChecked()],
            [0.92],
        )
        self.assertEqual(
            [value for value, action in ctrl.interval_actions.items() if action.isChecked()],
            [15],
        )

    def test_fallback_source_is_marked_in_footer(self):
        ctrl = self.controller
        with patch("goldpulse.app.classify_market_state", return_value="trading"):
            ctrl._on_snapshot(mock_snapshot(779.0, source=KLINE_SOURCE))
        self.assertIn("备用源", ctrl.window.card.fresh_label.text())
        self.assertEqual(ctrl.window.card.fresh_label.text(), "备用源 · 每 10 秒刷新")
        self.assertEqual(ctrl.window.card.status_pill._label, "交易中")
        with patch("goldpulse.app.classify_market_state", return_value="trading"):
            ctrl._on_snapshot(mock_snapshot(779.0))
        self.assertEqual(ctrl.window.card.fresh_label.text(), "每 10 秒刷新")

    def test_each_sync_updates_seconds_clock_and_pulses_endpoint(self):
        ctrl = self.controller
        card = ctrl.window.card
        with patch("goldpulse.app.classify_market_state", return_value="trading"):
            ctrl._on_snapshot(mock_snapshot(779.0))
        self.assertRegex(card.time_label.text(), r"同步 \d{2}:\d{2}:\d{2}$")
        # 即使价格与行情分钟都没变，每次成功同步也会更新秒级时间并触发端点光环。
        card.apply_snapshot(mock_snapshot(779.0), "trading", None, "14:02:35")
        self.assertEqual(card.time_label.text(), "行情 12:53 · 同步 14:02:35")
        self.assertGreater(card.chart._sync_flash, 0.0)
        card.apply_snapshot(mock_snapshot(779.0), "trading", None, "14:02:45")
        self.assertEqual(card.time_label.text(), "行情 12:53 · 同步 14:02:45")

    def test_closed_market_switches_to_estimate_and_back(self):
        ctrl = self.controller
        card = ctrl.window.card
        ref = parse_sina_reference(SINA_REF_TEXT, fetched_at=time.time())
        snap = mock_snapshot(779.0)
        snap.fetched_at = ref.fetched_at
        with patch("goldpulse.app.market_session_open", return_value=True), \
                patch("goldpulse.app.classify_market_state", return_value="trading"):
            ctrl._on_snapshot(snap)
            ctrl._on_reference(ref)
        self.assertFalse(ctrl._estimate_active)
        self.assertFalse(card._estimate_mode)
        self.assertEqual(card.title_label.text(), "AU9999")
        self.assertEqual(card.chart._view_mode, "live")
        self.assertEqual(len(ctrl._premium_tracker), 1)
        premium = ctrl._premium_tracker.median()
        self.assertAlmostEqual(premium, 779.0 - ref.intl_cny_g, places=9)

        ref_closed = parse_sina_reference(SINA_REF_TEXT, fetched_at=ref.fetched_at + 10.0)
        with patch.object(ctrl, "_request_reference_history", return_value=None):
            with patch("goldpulse.app.market_session_open", return_value=False), \
                    patch("goldpulse.app.classify_market_state", return_value="closed"):
                ctrl._on_reference(ref_closed)
                ctrl._on_reference(ref_closed)
        self.assertTrue(ctrl._estimate_active)
        self.assertEqual(len(ctrl._premium_tracker), 1)  # 休市时不累计溢价样本
        expected = ref_closed.intl_cny_g + premium
        self.assertAlmostEqual(card.price_display._price, expected, places=9)
        self.assertAlmostEqual(card.range_panel._high, expected + DEFAULT_BAND_YUAN, places=9)
        self.assertAlmostEqual(card.range_panel._low, expected - DEFAULT_BAND_YUAN, places=9)
        self.assertTrue(card._estimate_mode)
        self.assertEqual(card.title_label.text(), "积存金参考")
        self.assertEqual(card.subtitle_label.text(), "国际金折算 · 休市参考")
        self.assertEqual(card.status_pill._label, "参考估算")
        self.assertEqual(card.chart._view_mode, "estimate")
        self.assertEqual(card.chart._estimate_start_index, len(snap.points))
        self.assertEqual(card.range_panel._label_high, "参考上限")
        self.assertEqual(card.range_panel._label_low, "参考下限")
        self.assertIn("估算", card.time_label.text())
        self.assertIn("溢价", card.time_label.text())
        self.assertIn("休市参考", card.fresh_label.text())
        self.assertEqual(ctrl._state, "estimate")
        self.assertEqual(len(card.chart._points), len(snap.points) + 1)
        self.assertFalse(ctrl.window._pulse_timer.isActive())
        self.assertIn("积存金参考", ctrl.tray.toolTip() if ctrl.tray is not None else "积存金参考")

        # AU9999 恢复报价后立即切回实盘，并恢复交易日最高/最低标签。
        snap2 = mock_snapshot(779.5)
        with patch("goldpulse.app.market_session_open", return_value=True), \
                patch("goldpulse.app.classify_market_state", return_value="trading"):
            ctrl._on_snapshot(snap2)
        self.assertFalse(ctrl._estimate_active)
        self.assertFalse(card._estimate_mode)
        self.assertEqual(card.title_label.text(), "AU9999")
        self.assertEqual(card.subtitle_label.text(), "黄金9999 · 上金所现货")
        self.assertEqual(card.chart._view_mode, "live")
        self.assertEqual(card.status_pill._label, "交易中")
        self.assertEqual(card.range_panel._label_high, "交易日最高")
        self.assertEqual(card.range_panel._label_low, "交易日最低")
        self.assertAlmostEqual(card.price_display._price, 779.5)

    def test_offhours_reference_toggle(self):
        ctrl = self.controller
        card = ctrl.window.card
        ref = parse_sina_reference(SINA_REF_TEXT, fetched_at=time.time())
        snap = mock_snapshot(779.0)
        snap.fetched_at = ref.fetched_at
        with patch("goldpulse.app.market_session_open", return_value=True), \
                patch("goldpulse.app.classify_market_state", return_value="trading"):
            ctrl._on_snapshot(snap)
            ctrl._on_reference(ref)
        with patch.object(ctrl, "_request_reference_history", return_value=None):
            with patch("goldpulse.app.market_session_open", return_value=False), \
                    patch("goldpulse.app.classify_market_state", return_value="closed"):
                ctrl._on_reference(parse_sina_reference(SINA_REF_TEXT, fetched_at=ref.fetched_at + 10.0))
                self.assertTrue(ctrl._estimate_active)
                self.assertTrue(ctrl.act_offhours.isChecked())

                ctrl.act_offhours.trigger()  # 关闭休市跟踪
                self.app.processEvents()
                self.assertFalse(ctrl.settings.offhours_reference)
                self.assertFalse(ctrl._estimate_active)
                self.assertFalse(card._estimate_mode)
                self.assertEqual(card.status_pill._label, "休市")
                self.assertEqual(card.chart._view_mode, "live")
                self.assertFalse(self.store.load().offhours_reference)
                self.assertFalse(ctrl.feed._reference_enabled)

                ctrl.act_offhours.trigger()  # 重新开启
                self.app.processEvents()
                self.assertTrue(ctrl.settings.offhours_reference)
                self.assertTrue(ctrl._estimate_active)
                self.assertTrue(card._estimate_mode)
                self.assertTrue(ctrl.feed._reference_enabled)
                self.assertTrue(self.store.load().offhours_reference)

    def test_reference_history_backfill_merges_and_extends_chart(self):
        ctrl = self.controller
        card = ctrl.window.card
        ref = parse_sina_reference(SINA_REF_TEXT, fetched_at=time.time())
        snap = mock_snapshot(779.0)
        snap.fetched_at = ref.fetched_at
        with patch.object(ctrl, "_request_reference_history", return_value=None):
            with patch("goldpulse.app.market_session_open", return_value=True), \
                    patch("goldpulse.app.classify_market_state", return_value="trading"):
                ctrl._on_snapshot(snap)
                ctrl._on_reference(ref)
            with patch("goldpulse.app.market_session_open", return_value=False), \
                    patch("goldpulse.app.classify_market_state", return_value="closed"):
                ctrl._on_reference(parse_sina_reference(SINA_REF_TEXT, fetched_at=ref.fetched_at + 10.0))
                live_price = card.price_display._price
                history = [
                    ("2026-12-22 15:30", 777.0),
                    ("2026-12-22 15:31", 777.4),
                    ("2026-12-22 15:32", 777.2),
                    # 与实时参考点同一分钟：历史值不应覆盖实时值。
                    ("2026-12-22 15:53", 999.0),
                ]
                ctrl._on_reference_history(history)
        self.assertTrue(ctrl._backfill_loaded)
        timestamps = [ts for ts, _ in ctrl._reference_points]
        self.assertEqual(
            timestamps,
            ["2026-12-22 15:30", "2026-12-22 15:31", "2026-12-22 15:32", "2026-12-22 15:53"],
        )
        session_count = len(snap.points)
        self.assertEqual(len(card.chart._points), session_count + 4)
        self.assertEqual(card.chart._estimate_start_index, session_count)
        self.assertAlmostEqual(card.chart._points[session_count][1], 777.0)
        self.assertAlmostEqual(card.chart._points[-1][1], live_price)
        self.assertEqual(card.chart._points[session_count][2], "2026-12-22 15:30")
        self.assertEqual(card.chart._view_mode, "estimate")
        self.assertGreaterEqual(card.chart._points[session_count][0], 0.90)
        self.assertLessEqual(card.chart._points[-1][0], 1.0)
        self.assertEqual(len(card.chart._points), session_count + 4)

        # 回到 AU9999 实盘后，历史缓存清空，迟到的历史结果也不会污染图表。
        snap2 = mock_snapshot(779.5)
        with patch("goldpulse.app.market_session_open", return_value=True), \
                patch("goldpulse.app.classify_market_state", return_value="trading"):
            ctrl._on_snapshot(snap2)
        self.assertEqual(ctrl._reference_points, [])
        self.assertFalse(ctrl._backfill_loaded)
        ctrl._on_reference_history(history)
        self.assertEqual(ctrl._reference_points, [])
        self.assertEqual(card.chart._view_mode, "live")

    def test_estimate_gap_maps_to_evening_morning_and_weekend_bands(self):
        ctrl = self.controller
        snap = mock_snapshot(779.0)
        ctrl._snapshot = snap

        # 日盘收盘后：15:30–20:00 晚间休市带。
        snap.quote_time = "2026-12-22 15:29"
        ctrl._estimate_gap, ctrl._estimate_gap_key = None, None
        with patch(
            "goldpulse.app.now_beijing",
            return_value=datetime(2026, 12, 22, 16, 30, tzinfo=BEIJING_TZ),
        ):
            gap = ctrl._estimate_gap_info()
        self.assertEqual(gap[0], "evening")
        self.assertEqual(gap[1], datetime(2026, 12, 22, 15, 30, tzinfo=BEIJING_TZ))
        self.assertEqual(gap[2], datetime(2026, 12, 22, 20, 0, tzinfo=BEIJING_TZ))

        # 夜盘收盘后：02:30–09:00 早间休市带。
        snap.quote_time = "2026-12-22 02:29"
        ctrl._estimate_gap, ctrl._estimate_gap_key = None, None
        with patch(
            "goldpulse.app.now_beijing",
            return_value=datetime(2026, 12, 22, 3, 0, tzinfo=BEIJING_TZ),
        ):
            gap = ctrl._estimate_gap_info()
        self.assertEqual(gap[0], "morning")
        self.assertEqual(gap[1], datetime(2026, 12, 22, 2, 30, tzinfo=BEIJING_TZ))
        self.assertEqual(gap[2], datetime(2026, 12, 22, 9, 0, tzinfo=BEIJING_TZ))

        # 周五夜盘收盘后的周末：早间休市带一直延伸到周一 09:00。
        snap.quote_time = "2026-12-26 02:29"
        ctrl._estimate_gap, ctrl._estimate_gap_key = None, None
        with patch(
            "goldpulse.app.now_beijing",
            return_value=datetime(2026, 12, 26, 3, 0, tzinfo=BEIJING_TZ),
        ):
            gap = ctrl._estimate_gap_info()
        self.assertEqual(gap[0], "morning")
        self.assertEqual(gap[1], datetime(2026, 12, 26, 2, 30, tzinfo=BEIJING_TZ))
        self.assertEqual(gap[2], datetime(2026, 12, 28, 9, 0, tzinfo=BEIJING_TZ))

        # 春节 9 天长假：从节前收盘扫描到节后首个交易日 09:00 开市。
        snap.quote_time = "2026-02-13 15:30"
        ctrl._estimate_gap, ctrl._estimate_gap_key = None, None
        with patch(
            "goldpulse.app.now_beijing",
            return_value=datetime(2026, 2, 17, 10, 0, tzinfo=BEIJING_TZ),
        ):
            gap = ctrl._estimate_gap_info()
        self.assertEqual(gap[0], "evening")
        self.assertEqual(gap[1], datetime(2026, 2, 13, 15, 31, tzinfo=BEIJING_TZ))
        self.assertEqual(gap[2], datetime(2026, 2, 24, 9, 0, tzinfo=BEIJING_TZ))

    def test_delayed_quote_uses_delayed_estimate_and_session_position(self):
        ctrl = self.controller
        card = ctrl.window.card
        now_dt = datetime(2026, 12, 22, 15, 20, tzinfo=BEIJING_TZ)
        ref_text = SINA_REF_TEXT.replace("15:53:00", "15:18:00").replace(
            "15:53:20", "15:19:20"
        )
        ref = parse_sina_reference(ref_text, fetched_at=now_dt.timestamp())
        snap = mock_snapshot(779.0)
        snap.fetched_at = ref.fetched_at
        with patch("goldpulse.app.now_beijing", return_value=now_dt), \
                patch.object(ctrl, "_request_reference_history", return_value=None), \
                patch("goldpulse.app.market_session_open", return_value=True), \
                patch("goldpulse.app.classify_market_state", return_value="closed"):
            ctrl._on_snapshot(snap)
            ctrl._on_reference(ref)

        self.assertTrue(ctrl._estimate_active)
        self.assertEqual(ctrl._estimate_reason_active, "delayed")
        self.assertEqual(ctrl._state, "estimate")
        self.assertEqual(card.title_label.text(), "积存金参考")
        self.assertEqual(card.subtitle_label.text(), "国际金折算 · 行情延迟参考")
        self.assertEqual(card.status_pill._label, "延迟估算")
        self.assertTrue(card._estimate_mode)
        self.assertEqual(card.chart._view_mode, "estimate")
        self.assertIn("延迟参考", card.fresh_label.text())
        self.assertIn("行情延迟", card.status_pill.toolTip())
        self.assertIn("31.1034768", card.price_display.toolTip())
        self.assertIn("延迟估算", ctrl.tray.toolTip() if ctrl.tray is not None else "延迟估算")
        # 交易时段内的估算点按真实时间落在日盘带 0.50–0.90，而不是休市带。
        estimate_points = card.chart._points[card.chart._estimate_start_index :]
        self.assertTrue(estimate_points)
        for x, _value, _ts in estimate_points:
            self.assertGreaterEqual(x, 0.50)
            self.assertLessEqual(x, 0.90)

    def test_reference_product_switch_changes_subtitle_band_and_tooltip(self):
        ctrl = self.controller
        card = ctrl.window.card
        ref = parse_sina_reference(SINA_REF_TEXT, fetched_at=time.time())
        snap = mock_snapshot(779.0)
        snap.fetched_at = ref.fetched_at
        with patch("goldpulse.app.market_session_open", return_value=True), \
                patch("goldpulse.app.classify_market_state", return_value="trading"):
            ctrl._on_snapshot(snap)
            ctrl._on_reference(ref)
        premium = ctrl._premium_tracker.median()
        ref_closed = parse_sina_reference(SINA_REF_TEXT, fetched_at=ref.fetched_at + 10.0)
        with patch("goldpulse.app.market_session_open", return_value=False), \
                patch("goldpulse.app.classify_market_state", return_value="closed"), \
                patch.object(ctrl, "_request_reference_history", return_value=None):
            ctrl._on_reference(ref_closed)
            self.assertEqual(card.subtitle_label.text(), "国际金折算 · 休市参考")
            self.assertAlmostEqual(
                card.range_panel._high - card.price_display._price,
                DEFAULT_BAND_YUAN,
                places=9,
            )
            self.assertIn("通用积存金", card.price_display.toolTip())

            ctrl.reference_product_actions["icbc"].trigger()
            self.app.processEvents()
            self.assertEqual(ctrl.settings.reference_product, "icbc")
            self.assertEqual(self.store.load().reference_product, "icbc")
            self.assertTrue(ctrl.reference_product_actions["icbc"].isChecked())
            self.assertFalse(ctrl.reference_product_actions["generic"].isChecked())
            self.assertEqual(card.subtitle_label.text(), "工行积存金 · 休市估算")
            self.assertAlmostEqual(
                card.price_display._price,
                ref_closed.intl_cny_g + premium,
                places=9,
            )
            self.assertAlmostEqual(
                card.range_panel._high - card.price_display._price, 5.0, places=9
            )
            self.assertIn("工行积存金", card.price_display.toolTip())
            self.assertIn("31.1034768", card.price_display.toolTip())

            ctrl.reference_product_actions["czb"].trigger()
            self.app.processEvents()
            self.assertEqual(card.subtitle_label.text(), "浙商积存金 · 休市估算")
            self.assertAlmostEqual(
                card.range_panel._high - card.price_display._price, 5.0, places=9
            )

            ctrl.reference_product_actions["generic"].trigger()
            self.app.processEvents()
            self.assertEqual(card.subtitle_label.text(), "国际金折算 · 休市参考")
            self.assertAlmostEqual(
                card.range_panel._high - card.price_display._price,
                DEFAULT_BAND_YUAN,
                places=9,
            )

    def test_estimate_band_widens_when_premium_is_unstable(self):
        ctrl = self.controller
        card = ctrl.window.card
        base_now = time.time()
        for offset, value in enumerate((2.0, 4.0, 2.0, 4.0)):
            ctrl._premium_tracker.add(value, base_now - 30 + offset)
        ref = parse_sina_reference(SINA_REF_TEXT, fetched_at=base_now)
        snap = mock_snapshot(779.0)
        snap.fetched_at = ref.fetched_at
        with patch("goldpulse.app.market_session_open", return_value=False), \
                patch("goldpulse.app.classify_market_state", return_value="closed"), \
                patch.object(ctrl, "_request_reference_history", return_value=None):
            ctrl._on_snapshot(snap)
            ctrl._on_reference(ref)
        # 中位数 3.0，MAD=1.0 → 稳健离散度 1.4826 → 区间加宽 2.2 → 4.0+2.2=6.2
        self.assertAlmostEqual(card.price_display._price, ref.intl_cny_g + 3.0, places=9)
        self.assertAlmostEqual(
            card.range_panel._high - card.price_display._price, 6.2, places=9
        )
        self.assertAlmostEqual(
            card.price_display._price - card.range_panel._low, 6.2, places=9
        )

    def test_backfill_status_footer_states(self):
        ctrl = self.controller
        card = ctrl.window.card
        ref = parse_sina_reference(SINA_REF_TEXT, fetched_at=time.time())
        snap = mock_snapshot(779.0)
        snap.fetched_at = ref.fetched_at
        with patch.object(ctrl, "_request_reference_history", return_value=None):
            with patch("goldpulse.app.market_session_open", return_value=True), \
                    patch("goldpulse.app.classify_market_state", return_value="trading"):
                ctrl._on_snapshot(snap)
                ctrl._on_reference(ref)
            with patch("goldpulse.app.market_session_open", return_value=False), \
                    patch("goldpulse.app.classify_market_state", return_value="closed"):
                ctrl._on_reference(
                    parse_sina_reference(SINA_REF_TEXT, fetched_at=ref.fetched_at + 10.0)
                )
                self.assertEqual(ctrl._backfill_state, "loading")
                self.assertIn("回补中", card.fresh_label.text())

                ctrl._on_reference_history_failed("timeout")
                self.assertEqual(ctrl._backfill_state, "failed")
                self.assertIn("仅实时估算", card.fresh_label.text())
                self.assertFalse(card.chart._estimate_connected)

                ctrl._on_reference_history([("2026-12-22 15:30", 777.0)])
                self.assertEqual(ctrl._backfill_state, "done")
                self.assertTrue(ctrl._backfill_loaded)
                self.assertIn("每 30 秒刷新", card.fresh_label.text())
                self.assertTrue(card.chart._estimate_connected)

                ctrl._on_reference_history([])
                self.assertEqual(ctrl._backfill_state, "failed")
                self.assertIn("仅实时估算", card.fresh_label.text())
                self.assertFalse(card.chart._estimate_connected)

    def test_holiday_calendar_marks_estimate_reason_closed(self):
        ctrl = self.controller
        ctrl._snapshot = mock_snapshot(779.0)
        with patch(
            "goldpulse.app.now_beijing",
            return_value=datetime(2026, 2, 17, 10, 0, tzinfo=BEIJING_TZ),
        ):
            self.assertEqual(ctrl._estimate_reason(), "closed")
        # 节前无夜市：15:30 后即按休市处理，而不是行情延迟。
        with patch(
            "goldpulse.app.now_beijing",
            return_value=datetime(2026, 12, 31, 20, 30, tzinfo=BEIJING_TZ),
        ):
            self.assertEqual(ctrl._estimate_reason(), "closed")

    def test_backup_reference_shows_backup_badge(self):
        ctrl = self.controller
        card = ctrl.window.card
        ref = parse_sina_reference(SINA_REF_TEXT, fetched_at=time.time())
        ref.provider = BACKUP_PROVIDER_EASTMONEY
        snap = mock_snapshot(779.0)
        snap.fetched_at = ref.fetched_at
        with patch.object(ctrl, "_request_reference_history", return_value=None), \
                patch("goldpulse.app.market_session_open", return_value=False), \
                patch("goldpulse.app.classify_market_state", return_value="closed"):
            ctrl._on_snapshot(snap)
            ctrl._on_reference(ref)
        self.assertTrue(card._estimate_mode)
        self.assertTrue(card.price_display._estimate_backup)
        self.assertIn("备用源", card.price_display.toolTip())
        self.assertNotIn("备用源", card.title_label.text())

    def test_small_scale_hides_secondary_axis_labels(self):
        ctrl = self.controller
        chart = ctrl.window.card.chart
        self.assertTrue(chart._show_secondary_time_labels())
        ctrl.window.set_ui_scale(0.75)
        self.app.processEvents()
        self.assertEqual(chart._scale, 0.75)
        self.assertFalse(chart._show_secondary_time_labels())
        ctrl.window.set_ui_scale(1.0)
        self.app.processEvents()
        self.assertTrue(chart._show_secondary_time_labels())
        ctrl.window.set_ghost_mode(True)
        self.app.processEvents()
        self.assertFalse(chart._show_secondary_time_labels())
        ctrl.window.set_ghost_mode(False)
        self.app.processEvents()
        self.assertTrue(chart._show_secondary_time_labels())

    def test_price_alert_dual_targets_repeat_mute_and_history(self):
        ctrl = self.controller
        with patch("goldpulse.app.classify_market_state", return_value="trading"):
            ctrl._on_snapshot(mock_snapshot(780.0))
        set_alert_via_dialog(
            ctrl, upper=781.0, lower=778.0, repeat=True, muted=True
        )
        self.assertEqual(ctrl.settings.alert_upper, 781.0)
        self.assertEqual(ctrl.settings.alert_lower, 778.0)
        self.assertTrue(ctrl.settings.alert_repeat)
        self.assertTrue(ctrl.settings.alert_muted)
        loaded = self.store.load()
        self.assertEqual((loaded.alert_upper, loaded.alert_lower), (781.0, 778.0))
        self.assertIn("↑781.00", ctrl.act_set_alert.text())
        self.assertIn("↓778.00", ctrl.act_set_alert.text())
        self.assertTrue(ctrl.act_clear_alert.isVisible())

        with patch("goldpulse.app.classify_market_state", return_value="trading"):
            ctrl._on_snapshot(mock_snapshot(782.0))
        self.assertEqual(ctrl.settings.alert_upper, 781.0)
        self.assertTrue(ctrl.settings.alert_upper_latched)
        self.assertEqual(len(ctrl.settings.alert_history), 1)
        entry = ctrl.settings.alert_history[-1]
        self.assertEqual(entry["kind"], "upper")
        self.assertEqual(entry["source"], "AU9999 现价")
        self.assertEqual(entry["price"], 782.0)
        self.assertEqual(entry["target"], 781.0)
        self.assertTrue(entry["muted"])
        self.assertIn("AU9999 现价 ¥782.00 已到达上限 ¥781.00", ctrl._last_alert_message)
        self.assertIn("上涨提醒", ctrl._last_alert_message)

        # 重复提醒：仍在上限上方不重复触发；回落到上限下方后重新布防。
        with patch("goldpulse.app.classify_market_state", return_value="trading"):
            ctrl._on_snapshot(mock_snapshot(783.0))
        self.assertEqual(len(ctrl.settings.alert_history), 1)
        with patch("goldpulse.app.classify_market_state", return_value="trading"):
            ctrl._on_snapshot(mock_snapshot(780.5))
        self.assertFalse(ctrl.settings.alert_upper_latched)
        with patch("goldpulse.app.classify_market_state", return_value="trading"):
            ctrl._on_snapshot(mock_snapshot(781.5))
        self.assertEqual(len(ctrl.settings.alert_history), 2)
        self.assertEqual(ctrl.settings.alert_history[-1]["kind"], "upper")

        with patch("goldpulse.app.classify_market_state", return_value="trading"):
            ctrl._on_snapshot(mock_snapshot(777.5))
        self.assertEqual(ctrl.settings.alert_history[-1]["kind"], "lower")
        self.assertTrue(ctrl.settings.alert_lower_latched)
        self.assertIn("已到达下限 ¥778.00", ctrl._last_alert_message)
        self.assertIn("下跌提醒", ctrl._last_alert_message)

        self.assertIn("上限到价（上涨）", ctrl.format_alert_history())
        self.assertIn("下限到价（下跌）", ctrl.format_alert_history())
        self.assertIn("静音", ctrl.format_alert_history())
        self.assertIn("最近触发记录（3）", ctrl.act_alert_history.text())

        ctrl.act_clear_alert.trigger()
        self.assertIsNone(ctrl.settings.alert_upper)
        self.assertIsNone(ctrl.settings.alert_lower)
        self.assertIsNone(ctrl.settings.alert_percent)
        self.assertFalse(ctrl.settings.alert_upper_latched)
        self.assertEqual(ctrl.act_set_alert.text(), "设置到价提醒…")
        self.assertFalse(ctrl.act_clear_alert.isVisible())
        self.assertEqual(len(self.store.load().alert_history), 3)

    def test_price_alert_percent_reminder_pause_and_tick(self):
        ctrl = self.controller
        with patch("goldpulse.app.classify_market_state", return_value="trading"):
            ctrl._on_snapshot(mock_snapshot(780.0))
        set_alert_via_dialog(ctrl, percent=1.0, repeat=False)
        self.assertEqual(ctrl.settings.alert_percent, 1.0)
        self.assertEqual(ctrl.settings.alert_percent_baseline, 780.0)
        with patch("goldpulse.app.classify_market_state", return_value="trading"):
            ctrl._on_snapshot(mock_snapshot(787.7))
        self.assertEqual(ctrl.settings.alert_percent, 1.0)
        self.assertEqual(len(ctrl.settings.alert_history), 0)
        with patch("goldpulse.app.classify_market_state", return_value="trading"):
            ctrl._on_snapshot(mock_snapshot(788.0))
        self.assertIsNone(ctrl.settings.alert_percent)
        self.assertIsNone(ctrl.settings.alert_percent_baseline)
        self.assertEqual(ctrl.settings.alert_history[-1]["kind"], "percent_up")
        self.assertIn("较基准 ¥780.00 上涨 1%", ctrl._last_alert_message)
        self.assertIn("AU9999 现价", ctrl._last_alert_message)

        # 重复百分比：触发后以触发价为新基准，仍需再走满一个百分比。
        with patch("goldpulse.app.classify_market_state", return_value="trading"):
            ctrl._on_snapshot(mock_snapshot(780.0))
        set_alert_via_dialog(ctrl, percent=1.0, repeat=True)
        with patch("goldpulse.app.classify_market_state", return_value="trading"):
            ctrl._on_snapshot(mock_snapshot(788.0))
        self.assertEqual(ctrl.settings.alert_percent, 1.0)
        self.assertEqual(ctrl.settings.alert_percent_baseline, 788.0)
        count = len(ctrl.settings.alert_history)
        with patch("goldpulse.app.classify_market_state", return_value="trading"):
            ctrl._on_snapshot(mock_snapshot(795.0))
        self.assertEqual(len(ctrl.settings.alert_history), count)
        with patch("goldpulse.app.classify_market_state", return_value="trading"):
            ctrl._on_snapshot(mock_snapshot(796.0))
        self.assertEqual(len(ctrl.settings.alert_history), count + 1)
        self.assertEqual(ctrl.settings.alert_percent_baseline, 796.0)

        # 暂停时不检查，取消暂停后独立 1 秒节拍立即检查。
        ctrl.settings.alert_paused = True
        ctrl.settings.alert_percent_baseline = 796.0
        ctrl._sync_menu_checks()
        before = len(ctrl.settings.alert_history)
        with patch("goldpulse.app.classify_market_state", return_value="trading"):
            ctrl._on_snapshot(mock_snapshot(810.0))
        self.assertEqual(len(ctrl.settings.alert_history), before)
        ctrl.act_alert_paused.trigger()
        self.assertFalse(ctrl.settings.alert_paused)
        ctrl._on_tick()
        self.assertEqual(len(ctrl.settings.alert_history), before + 1)
        self.assertEqual(ctrl.settings.alert_history[-1]["kind"], "percent_up")

        ctrl.act_clear_alert_history.trigger()
        self.assertEqual(ctrl.settings.alert_history, [])
        self.assertFalse(ctrl.act_alert_history.isEnabled())
        self.assertFalse(ctrl.act_clear_alert_history.isVisible())

    def test_price_alert_rejects_inverted_bounds(self):
        ctrl = self.controller
        with patch("goldpulse.app.classify_market_state", return_value="trading"):
            ctrl._on_snapshot(mock_snapshot(780.0))
        with patch.object(ctrl, "_notify") as notify:
            set_alert_via_dialog(ctrl, upper=778.0, lower=780.0)
        self.assertIsNone(ctrl.settings.alert_upper)
        self.assertIsNone(ctrl.settings.alert_lower)
        notify.assert_called_once()

    def test_price_alert_triggers_on_estimate_price(self):
        ctrl = self.controller
        card = ctrl.window.card
        ref = parse_sina_reference(SINA_REF_TEXT, fetched_at=time.time())
        snap = mock_snapshot(779.0)
        snap.fetched_at = ref.fetched_at
        with patch.object(ctrl, "_request_reference_history", return_value=None):
            with patch("goldpulse.app.market_session_open", return_value=True), \
                    patch("goldpulse.app.classify_market_state", return_value="trading"):
                ctrl._on_snapshot(snap)
                ctrl._on_reference(ref)
            with patch("goldpulse.app.market_session_open", return_value=False), \
                    patch("goldpulse.app.classify_market_state", return_value="closed"):
                ctrl._on_reference(
                    parse_sina_reference(SINA_REF_TEXT, fetched_at=ref.fetched_at + 10.0)
                )
                price = card.price_display._price
                ctrl.settings.alert_upper = int(price * 100) / 100.0
                ctrl.settings.alert_lower = None
                ctrl.settings.alert_percent = None
                ctrl.settings.alert_upper_latched = False
                ctrl._save_settings()
                ctrl._sync_menu_checks()
                ctrl._update_estimate_display()
        self.assertIsNone(ctrl.settings.alert_upper)
        self.assertIn("参考估算价", ctrl._last_alert_message)
        self.assertIn("已到达上限", ctrl._last_alert_message)
        self.assertIn("上涨提醒", ctrl._last_alert_message)
        self.assertEqual(ctrl.settings.alert_history[-1]["source"], "参考估算价")

    def test_alert_dialog_values_restore_and_restart(self):
        from goldpulse.dialogs import AlertDialog

        settings = Settings(
            alert_upper=781.5,
            alert_lower=778.0,
            alert_percent=1.2,
            alert_repeat=True,
            alert_muted=True,
            alert_paused=True,
        )
        dialog = AlertDialog(None, settings, 780.0, "AU9999 现价")
        self.assertEqual(dialog.upper_spin.value(), 781.5)
        self.assertEqual(dialog.lower_spin.value(), 778.0)
        self.assertEqual(dialog.percent_spin.value(), 1.2)
        self.assertTrue(dialog.repeat_check.isChecked())
        self.assertTrue(dialog.muted_check.isChecked())
        self.assertTrue(dialog.paused_check.isChecked())
        self.assertEqual(
            dialog.values(),
            {
                "upper": 781.5,
                "lower": 778.0,
                "percent": 1.2,
                "repeat": True,
                "muted": True,
                "paused": True,
            },
        )
        dialog.restore_defaults()
        self.assertEqual(
            dialog.values(),
            {
                "upper": None,
                "lower": None,
                "percent": None,
                "repeat": False,
                "muted": False,
                "paused": False,
            },
        )
        # 提醒设置跨重启保留。
        ctrl = self.controller
        ctrl.settings.alert_upper = 781.5
        ctrl.settings.alert_lower = 778.0
        ctrl.settings.alert_percent = 1.2
        ctrl.settings.alert_percent_baseline = 780.0
        ctrl.settings.alert_repeat = True
        ctrl.settings.alert_muted = True
        ctrl._save_settings()
        ctrl._shutdown()
        second = GoldPulseController(self.app, store=self.store, start_feed=False, show_window=False)
        try:
            self.assertEqual(second.settings.alert_upper, 781.5)
            self.assertEqual(second.settings.alert_lower, 778.0)
            self.assertEqual(second.settings.alert_percent, 1.2)
            self.assertEqual(second.settings.alert_percent_baseline, 780.0)
            self.assertTrue(second.settings.alert_repeat)
            self.assertTrue(second.settings.alert_muted)
        finally:
            second._shutdown()

    def test_alert_message_click_shows_window(self):
        ctrl = self.controller
        self.assertTrue(ctrl.window.isVisible())
        ctrl.hide_window()
        self.assertFalse(ctrl.window.isVisible())
        self.assertTrue(ctrl.feed._paused)
        ctrl._on_tray_message_clicked()
        self.assertTrue(ctrl.window.isVisible())
        self.assertFalse(ctrl.feed._paused)

    def test_reference_params_custom_buy_sell_band_and_reset(self):
        ctrl = self.controller
        self._enter_closed_estimate(ctrl)
        card = ctrl.window.card
        base_price = card.price_display._price
        FakeParamsDialog.values_to_return = {"spread": 10.0, "bias": 2.0, "band": 6.0}
        with patch.object(ctrl, "_request_reference_history", return_value=None), \
                patch("goldpulse.app.ReferenceParamsDialog", FakeParamsDialog):
            ctrl.act_reference_params.trigger()
        self.assertEqual(
            ctrl.settings.reference_params,
            {"generic": {"spread": 10.0, "bias": 2.0, "band": 6.0}},
        )
        product = ctrl._reference_product()
        self.assertTrue(product.custom)
        self.assertEqual((product.spread, product.bias, product.band), (10.0, 2.0, 6.0))
        self.assertEqual(self.store.load().reference_params, ctrl.settings.reference_params)
        self.assertAlmostEqual(card.price_display._price, base_price + 2.0, places=6)
        self.assertAlmostEqual(
            card.price_display._buy_price, card.price_display._price + 5.0, places=6
        )
        self.assertAlmostEqual(
            card.price_display._sell_price, card.price_display._price - 5.0, places=6
        )
        self.assertAlmostEqual(
            card.range_panel._high - card.price_display._price, 6.0, places=4
        )
        self.assertIn("参考买入", card.price_display.toolTip())
        self.assertIn("点差 10.00 元/克", card.price_display.toolTip())
        self.assertIn("自定义", card.price_display.toolTip())
        self.assertIn("自定义", ctrl.act_reference_params.text())
        self.assertTrue(ctrl.act_reset_reference_params.isVisible())

        with patch.object(ctrl, "_request_reference_history", return_value=None):
            ctrl.act_reset_reference_params.trigger()
        self.assertEqual(ctrl.settings.reference_params, {})
        self.assertFalse(ctrl._reference_product().custom)
        self.assertAlmostEqual(card.price_display._price, base_price, places=6)
        self.assertAlmostEqual(
            card.price_display._buy_price, base_price + 2.0, places=6
        )
        self.assertAlmostEqual(
            card.range_panel._high - card.price_display._price,
            DEFAULT_BAND_YUAN,
            places=4,
        )
        self.assertIn("内置预设", card.price_display.toolTip())
        self.assertFalse(ctrl.act_reset_reference_params.isVisible())

    def test_reference_params_dialog_restore_defaults(self):
        from goldpulse.dialogs import ReferenceParamsDialog

        product = get_reference_product("icbc", {"icbc": {"spread": 9.0, "bias": -1.0, "band": 6.0}})
        dialog = ReferenceParamsDialog(None, product)
        self.assertIn("自定义", dialog.layout().itemAt(0).widget().text())
        self.assertEqual(
            dialog.values(), {"spread": 9.0, "bias": -1.0, "band": 6.0}
        )
        dialog.restore_defaults()
        self.assertEqual(
            dialog.values(), {"spread": 5.0, "bias": 0.0, "band": 5.0}
        )

    def test_stale_quote_footer_warning_and_stale_band(self):
        ctrl = self.controller
        with patch("goldpulse.app.quote_ages", return_value=(60.0, 2000.0)):
            self._enter_closed_estimate(ctrl)
        card = ctrl.window.card
        self.assertEqual(card._estimate_warnings, ("汇率延迟",))
        self.assertTrue(card.price_display._estimate_warn)
        self.assertIn("汇率延迟", card.fresh_label.text())
        self.assertIn("回补中", card.fresh_label.text())
        self.assertIn("报价状态：汇率延迟", card.price_display.toolTip())
        self.assertIn("33 分钟前", card.price_display.toolTip())
        self.assertGreaterEqual(
            card.range_panel._high - card.price_display._price, 5.99
        )

    def test_history_cache_persists_and_restores_as_cached(self):
        ctrl = self.controller
        self._enter_closed_estimate(ctrl)
        with patch.object(ctrl, "_request_reference_history", return_value=None):
            ctrl._on_reference_history(
                (
                    [
                        ("2026-12-25 15:31", 777.0),
                        ("2026-12-25 15:32", 777.3),
                    ],
                    "eastmoney",
                )
            )
        self.assertEqual(ctrl._backfill_state, "done")
        self.assertEqual(ctrl._history_provider, "eastmoney")
        self.assertEqual(len(ctrl._cached_history), 3)
        self.assertIn("东方财富分时（备用）", ctrl.window.card.price_display.toolTip())
        state = self.store.load_reference_state()
        self.assertIn("history", state)
        self.assertEqual(state["history"]["provider"], "eastmoney")
        self.assertEqual(len(state["history"]["points"]), 3)
        self.assertGreater(state["history"]["saved_at"], time.time() - 60)
        ctrl._shutdown()

        with patch(
            "goldpulse.app.now_beijing",
            return_value=datetime(2026, 12, 26, 10, 0, tzinfo=BEIJING_TZ),
        ), patch(
            "goldpulse.app.GoldPulseController._request_reference_history",
            return_value=None,
        ):
            second = GoldPulseController(
                self.app, store=self.store, start_feed=False, show_window=False
            )
        try:
            self.assertEqual(second._backfill_state, "cached")
            self.assertTrue(second._history_from_cache)
            self.assertTrue(second._cached_history)
            self.assertIn("缓存历史", second.window.card.fresh_label.text())
            self.assertTrue(second.window.card.chart._estimate_connected)
            with patch.object(second, "_request_reference_history", return_value=None):
                second._on_reference_history_failed("timeout")
            self.assertEqual(second._backfill_state, "cached")
            self.assertIn("缓存历史", second.window.card.fresh_label.text())
            with patch.object(second, "_request_reference_history", return_value=None):
                second._on_reference_history(([], "sina"))
            self.assertEqual(second._backfill_state, "cached")
            with patch(
                "goldpulse.app.now_beijing",
                return_value=datetime(2026, 12, 26, 10, 0, tzinfo=BEIJING_TZ),
            ), patch.object(second, "_request_reference_history", return_value=None):
                second._on_reference_history(
                    ([("2026-12-25 15:33", 777.6)], "eastmoney")
                )
            self.assertEqual(second._backfill_state, "done")
            self.assertEqual(second._history_provider, "eastmoney")
            self.assertFalse(second._history_from_cache)
            self.assertEqual(second._reference_points[-1], ("2026-12-25 15:33", 777.6))
            self.assertIn("每 60 秒刷新", second.window.card.fresh_label.text())
        finally:
            second._shutdown()

    def test_long_holiday_recent_estimate_view_toggle(self):
        ctrl = self.controller
        card = ctrl.window.card
        ref_text = (
            SINA_REF_TEXT.replace("2026-12-22", "2026-02-17")
            .replace("15:53:00", "10:00:00")
            .replace("15:53:20", "10:00:20")
        )
        ref = parse_sina_reference(ref_text, fetched_at=time.time())
        snap = mock_snapshot(779.0)
        snap.fetched_at = ref.fetched_at
        snap.quote_time = "2026-02-13 15:30"
        holiday_now = datetime(2026, 2, 17, 10, 0, tzinfo=BEIJING_TZ)
        points = [
            ("2026-02-16 20:00", 776.0),
            ("2026-02-17 04:00", 776.5),
            ("2026-02-17 06:00", 777.0),
            ("2026-02-17 08:00", 777.2),
            ("2026-02-17 10:00", 777.4),
        ]
        with patch("goldpulse.app.now_beijing", return_value=holiday_now), \
                patch.object(ctrl, "_request_reference_history", return_value=None):
            with patch("goldpulse.app.market_session_open", return_value=True), \
                    patch("goldpulse.app.classify_market_state", return_value="trading"):
                ctrl._on_snapshot(snap)
                ctrl._on_reference(ref)
            with patch("goldpulse.app.market_session_open", return_value=False), \
                    patch("goldpulse.app.classify_market_state", return_value="closed"):
                ctrl._on_reference(
                    parse_sina_reference(ref_text, fetched_at=ref.fetched_at + 10.0)
                )
                ctrl._on_reference_history((points, "sina"))
            self.assertTrue(card._estimate_recent)
            self.assertEqual(card._estimate_reason, "closed")
            self.assertEqual(card.chart._axis_mode, "recent")
            self.assertEqual(card.chart._view_mode, "estimate")
            self.assertIn("近期估算", card.subtitle_label.text())
            self.assertIn("近期估算", card.fresh_label.text())
            self.assertIn("每 60 秒刷新", card.fresh_label.text())
            self.assertEqual(card.chart._points[0][2], "2026-02-17 04:00")
            self.assertEqual(card.chart._points[-1][2], "2026-02-17 10:00")
            self.assertGreaterEqual(len(card.chart._points), 2)

            ctrl.act_recent_estimate.trigger()  # 关闭近期估算 → 回到统一交易日轴
            self.assertFalse(ctrl.settings.long_holiday_recent)
            self.assertFalse(card._estimate_recent)
            self.assertEqual(card.chart._axis_mode, "unified")
            self.assertNotIn("近期估算", card.fresh_label.text())
            self.assertIn("休市参考", card.fresh_label.text())
            self.assertTrue(card.chart._estimate_connected)

            ctrl.act_recent_estimate.trigger()
            self.assertTrue(ctrl.settings.long_holiday_recent)
            self.assertTrue(card._estimate_recent)
            self.assertEqual(card.chart._axis_mode, "recent")

    def test_calendar_import_expired_warning_and_restore(self):
        ctrl = self.controller
        payload = {
            "schema": 1,
            "source": "测试日历",
            "updated_at": "2026-01-01",
            "coverage": ["2026-01-01", "2026-01-02"],
            "holidays": {"2026-01-01": "测试元旦"},
            "no_night_session": [],
        }
        path = Path(self._tmp.name) / "calendar.json"
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        ok, message = ctrl._import_calendar_file(path)
        self.assertTrue(ok, message)
        status = calendar_status()
        self.assertTrue(status["user_override"])
        self.assertEqual(status["earliest"], datetime(2026, 1, 1).date())
        self.assertEqual(status["latest"], datetime(2026, 1, 2).date())
        self.assertTrue(status["expired"])
        self.assertEqual(status["holiday_count"], 1)
        self.assertTrue((self.store.home / "holidays.json").is_file())
        ctrl._sync_menu_checks()
        self.assertIn("已过期，需更新", ctrl.act_import_calendar.text())
        self.assertTrue(ctrl.act_restore_calendar.isVisible())
        from goldpulse.trading_calendar import is_trading_holiday
        self.assertTrue(is_trading_holiday(datetime(2026, 1, 1).date()))
        self.assertFalse(is_trading_holiday(datetime(2026, 2, 17).date()))

        bad = Path(self._tmp.name) / "bad-calendar.json"
        bad.write_text("{not json", encoding="utf-8")
        ok, message = ctrl._import_calendar_file(bad)
        self.assertFalse(ok)
        self.assertIn("日历文件无效", message)
        self.assertTrue(calendar_status()["user_override"])

        ok, message = ctrl._restore_bundled_calendar_file()
        self.assertTrue(ok, message)
        status = calendar_status()
        self.assertFalse(status["user_override"])
        self.assertFalse(status["expired"])
        self.assertEqual(status["latest"], datetime(2027, 12, 31).date())
        self.assertTrue(is_trading_holiday(datetime(2026, 2, 17).date()))
        self.assertFalse((self.store.home / "holidays.json").exists())
        ctrl._sync_menu_checks()
        self.assertNotIn("已过期", ctrl.act_import_calendar.text())
        self.assertFalse(ctrl.act_restore_calendar.isVisible())

    def test_diagnostics_and_clipboard_copy(self):
        ctrl = self.controller
        with patch("goldpulse.app.classify_market_state", return_value="trading"):
            ctrl._on_snapshot(mock_snapshot(779.0))
        ctrl._on_copy_diagnostics()
        text = ctrl._last_diagnostics
        self.assertIn("金脉 GoldPulse 诊断信息", text)
        self.assertIn("版本：", text)
        self.assertIn("AU9999=779.00", text)
        self.assertIn("上次成功=", text)
        self.assertIn("节假日历：覆盖=2026-01-01~2027-12-31", text)
        self.assertIn("轮询：用户间隔=10s", text)
        self.assertIn("参考参数：", text)
        self.assertIn("当前状态", ctrl._diagnostics_html())
        try:
            self.assertIn("金脉 GoldPulse 诊断信息", QGuiApplication.clipboard().text())
        except Exception:
            pass

    def test_data_info_dialog_is_scrollable_and_closable(self):
        from goldpulse.dialogs import DataInfoDialog

        dialog = DataInfoDialog(None, "<p>" + ("很长的数据说明 " * 20000) + "</p>")
        self.addCleanup(dialog.deleteLater)
        dialog.show()
        self.app.processEvents()
        self.assertIsNotNone(dialog.close_button)
        self.assertTrue(dialog.close_button.isVisible())
        self.assertGreater(dialog.browser.verticalScrollBar().maximum(), 0)
        dialog.close_button.click()
        self.app.processEvents()
        self.assertFalse(dialog.isVisible())

    def test_copy_diagnostics_reports_clipboard_failure(self):
        ctrl = self.controller
        with patch("goldpulse.app.QGuiApplication.clipboard") as clipboard, \
                patch.object(ctrl, "_notify") as notify:
            clipboard.return_value.setText.side_effect = RuntimeError("no clipboard")
            ctrl._on_copy_diagnostics()
        notify.assert_called_once()
        self.assertEqual(notify.call_args.args[0], "复制失败")

    def test_show_about_uses_scrollable_data_dialog(self):
        ctrl = self.controller
        with patch("goldpulse.app.DataInfoDialog") as dialog_cls:
            ctrl._show_about()
        dialog_cls.assert_called_once()
        args = dialog_cls.call_args.args
        self.assertIs(args[0], ctrl.window)
        self.assertIn("当前状态", args[1])
        dialog_cls.return_value.copy_requested.connect.assert_called_once_with(
            ctrl._on_copy_diagnostics
        )
        dialog_cls.return_value.exec.assert_called_once()

    def test_export_diagnostics_bundle_handler(self):
        ctrl = self.controller
        target = Path(self._tmp.name) / "diagnostics.zip"
        with patch(
            "goldpulse.app.QFileDialog.getSaveFileName",
            return_value=(str(target), ""),
        ), patch.object(ctrl, "_show_info") as show_info:
            ctrl._on_export_diagnostics_triggered()
        self.assertTrue(target.is_file())
        show_info.assert_called_once()
        with zipfile.ZipFile(target) as archive:
            self.assertIn("diagnostics.txt", archive.namelist())
            self.assertIn("README.txt", archive.namelist())

    def test_closed_refresh_pacing_and_alert_speedup(self):
        ctrl = self.controller
        ctrl.settings.refresh_seconds = 10
        with patch(
            "goldpulse.app.now_beijing",
            return_value=datetime(2026, 12, 26, 10, 0, tzinfo=BEIJING_TZ),
        ):
            ctrl._apply_refresh_pacing(force=True)
            self.assertEqual(ctrl._effective_interval, 60)
            self.assertEqual(ctrl.feed._interval, 60)
            self.assertIn("每 60 秒刷新", ctrl.window.card.fresh_label.text())
        with patch(
            "goldpulse.app.now_beijing",
            return_value=datetime(2026, 12, 25, 18, 0, tzinfo=BEIJING_TZ),
        ):
            ctrl._apply_refresh_pacing()
            self.assertEqual(ctrl._effective_interval, 30)
            self.assertEqual(ctrl.feed._interval, 30)
        with patch(
            "goldpulse.app.now_beijing",
            return_value=datetime(2026, 12, 23, 10, 0, tzinfo=BEIJING_TZ),
        ):
            ctrl._apply_refresh_pacing()
            self.assertEqual(ctrl._effective_interval, 10)
            self.assertEqual(ctrl.feed._interval, 10)

        ctrl.settings.refresh_seconds = 60
        ctrl.settings.alert_upper = 790.0
        ctrl.settings.alert_paused = False
        ctrl._apply_refresh_pacing(force=True)
        self.assertEqual(ctrl._effective_interval, 10)
        ctrl.hide_window()
        self.assertFalse(ctrl.feed._paused)
        ctrl.act_clear_alert.trigger()
        self.assertEqual(ctrl._effective_interval, 60)
        ctrl.hide_window()
        self.assertTrue(ctrl.feed._paused)

    def test_edge_anchors_and_drag_snap(self):
        ctrl = self.controller
        window = ctrl.window
        avail = self.app.primaryScreen().availableGeometry()
        window.set_ghost_mode(True)
        self.app.processEvents()
        window.move(avail.right() - GHOST_W + 1, avail.bottom() - GHOST_H + 1)
        window.set_ghost_mode(False)
        self.app.processEvents()
        self.assertEqual(
            (window.x(), window.y()),
            (avail.right() - window.width() + 1, avail.bottom() - window.height() + 1),
        )
        window.set_ui_scale(1.25)
        self.app.processEvents()
        self.assertEqual(window.x() + window.width() - 1, avail.right())
        self.assertEqual(window.y() + window.height() - 1, avail.bottom())
        window.set_ui_scale(1.0)
        self.app.processEvents()
        self.assertEqual(window.x() + window.width() - 1, avail.right())
        self.assertEqual(window.y() + window.height() - 1, avail.bottom())
        window.set_ghost_mode(True)
        self.app.processEvents()
        self.assertEqual((window.width(), window.height()), (GHOST_W, GHOST_H))
        self.assertEqual(window.x() + window.width() - 1, avail.right())
        self.assertEqual(window.y() + window.height() - 1, avail.bottom())

        window.move(avail.left() + 100, avail.center().y())
        target_x = avail.right() - window.width() + 1 - (EDGE_SNAP_PX - 1)
        window._move_to_clamped(QPoint(target_x, avail.center().y()), avail.center())
        self.assertEqual(window.x(), avail.right() - window.width() + 1)
        window.move(avail.center().x(), avail.top() + 100)
        target_y = avail.bottom() - window.height() + 1 - EDGE_SNAP_PX
        window._move_to_clamped(QPoint(avail.center().x(), target_y), avail.center())
        self.assertEqual(window.y(), avail.bottom() - window.height() + 1)
        window.move(avail.center().x(), avail.center().y())
        no_snap_x = avail.right() - window.width() + 1 - (EDGE_SNAP_PX + 1)
        window._move_to_clamped(QPoint(no_snap_x, avail.center().y()), avail.center())
        self.assertEqual(window.x(), no_snap_x)

    def test_snap_position_helper_for_multiple_screen_geometries(self):
        first = QRect(0, 0, 1920, 1040)
        second = QRect(1920, 0, 2560, 1400)
        right1 = first.right() - 300 + 1
        self.assertEqual(
            snap_position_to_edges(right1 - 8, 300, 300, 126, first),
            (right1, 300),
        )
        self.assertEqual(
            snap_position_to_edges(right1 - 9, 300, 300, 126, first)[0], right1 - 9
        )
        self.assertEqual(
            snap_position_to_edges(first.right(), 910, 300, 126, first),
            (right1, first.bottom() - 126 + 1),
        )
        right2 = second.right() - 300 + 1
        self.assertEqual(
            snap_position_to_edges(right2 - 6, second.top() + 5, 300, 126, second),
            (right2, second.top()),
        )

    def test_update_menu_auto_check_and_threaded_check_result(self):
        ctrl = self.controller
        self.assertTrue(ctrl.settings.auto_check_updates)
        self.assertTrue(ctrl.act_auto_check_updates.isChecked())
        self.assertTrue(ctrl.act_check_update.text().startswith("检查更新"))
        ctrl.act_auto_check_updates.trigger()
        self.assertFalse(ctrl.settings.auto_check_updates)
        self.assertFalse(self.store.load().auto_check_updates)
        ctrl.act_auto_check_updates.trigger()
        self.assertTrue(ctrl.settings.auto_check_updates)
        self.assertTrue(ctrl.act_auto_check_updates.isChecked())

        with patch("goldpulse.update_ui.fetch_latest_update", return_value=None) as fetch, \
                patch.object(ctrl, "_show_info") as show_info:
            ctrl.act_check_update.trigger()
            self.assertTrue(ctrl._update_checking)
            deadline = time.time() + 3.0
            while ctrl._update_checking and time.time() < deadline:
                self.app.processEvents()
                time.sleep(0.005)
        self.assertFalse(ctrl._update_checking)
        fetch.assert_called_once()
        self.assertEqual(fetch.call_args.args[0], __version__)
        show_info.assert_called_once()
        self.assertIn("已是最新版本", show_info.call_args.args[1])
        self.assertTrue(ctrl._last_update_check_at)
        self.assertEqual(ctrl._last_update_error, "")
        self.assertTrue(ctrl.act_check_update.isEnabled())
        self.assertEqual(ctrl.act_check_update.text(), "检查更新…")

        with patch.object(ctrl, "_notify") as notify, \
                patch("goldpulse.update_ui.fetch_latest_update", side_effect=RuntimeError("boom")):
            ctrl._start_update_check(silent=False)
            deadline = time.time() + 3.0
            while ctrl._update_checking and time.time() < deadline:
                self.app.processEvents()
                time.sleep(0.005)
            self.assertFalse(ctrl._update_checking)
            self.assertEqual(ctrl._last_update_error, "boom")
            notify.assert_called_once()
            self.assertIn("检查更新失败", notify.call_args.args[0])

            ctrl._start_update_check(silent=True)
            deadline = time.time() + 3.0
            while ctrl._update_checking and time.time() < deadline:
                self.app.processEvents()
                time.sleep(0.005)
            self.assertFalse(ctrl._update_checking)
            self.assertEqual(notify.call_count, 1)

    def test_update_dialog_choices_and_diagnostics(self):
        ctrl = self.controller
        ctrl._update_check_silent = False
        with patch.object(ctrl, "_start_update_download") as download, \
                patch("goldpulse.update_ui.can_self_update", return_value=True), \
                patch("goldpulse.update_ui.UpdateDialog", FakeUpdateDialog):
            FakeUpdateDialog.choice_to_return = "install"
            ctrl._update_check_silent = True
            ctrl._on_update_checked(SAMPLE_UPDATE)
            self.assertIs(ctrl._update_available, SAMPLE_UPDATE)
            self.assertIn("发现 v2.0.0", ctrl.act_check_update.text())
            self.assertIn("OTA 更新", ctrl._format_diagnostics())
            self.assertIn("可用更新=v2.0.0", ctrl._format_diagnostics())
            ctrl._update_check_silent = False
            ctrl._show_update_dialog()
            download.assert_called_once_with(SAMPLE_UPDATE)

        with patch("goldpulse.update_ui.UpdateDialog", FakeUpdateDialog), \
                patch("goldpulse.update_ui.QDesktopServices.openUrl") as open_url:
            FakeUpdateDialog.choice_to_return = "open"
            ctrl._show_update_dialog()
            open_url.assert_called_once()
            self.assertEqual(str(open_url.call_args.args[0].toString()), SAMPLE_UPDATE.html_url)

        with patch("goldpulse.update_ui.UpdateDialog", FakeUpdateDialog), \
                patch.object(ctrl, "_start_update_download") as download:
            FakeUpdateDialog.choice_to_return = "later"
            ctrl._show_update_dialog()
            download.assert_not_called()

        with patch("goldpulse.update_ui.QDesktopServices.openUrl") as open_url:
            ctrl._on_open_releases_triggered()
            self.assertIn("github.com/likanchen/gold-pulse", open_url.call_args.args[0].toString())

        with patch.object(ctrl, "_show_info") as show_info:
            ctrl._update_check_silent = False
            ctrl._on_update_checked(None)
            show_info.assert_called_once()
        self.assertIsNone(ctrl._update_available)
        self.assertEqual(ctrl.act_check_update.text(), "检查更新…")
        self.assertIn("可用更新=无", ctrl._format_diagnostics())

    def test_update_dialog_widget_choices(self):
        from goldpulse.dialogs import UpdateDialog
        from PySide6.QtWidgets import QPlainTextEdit

        dialog = UpdateDialog(None, SAMPLE_UPDATE, "1.9.0", True)
        self.assertTrue(dialog.install_button.isEnabled())
        self.assertIn(
            "OTA 测试更新",
            dialog.findChildren(QPlainTextEdit)[0].toPlainText(),
        )
        dialog.open_button.click()
        self.assertEqual(dialog.choice, "open")
        dialog2 = UpdateDialog(None, SAMPLE_UPDATE, "1.9.0", True)
        dialog2.later_button.click()
        self.assertEqual(dialog2.choice, "later")
        dialog3 = UpdateDialog(None, SAMPLE_UPDATE, "1.9.0", False)
        self.assertFalse(dialog3.install_button.isEnabled())
        self.assertIn("无法自动替换", dialog3.hint_label.text())
        self.assertNotEqual(dialog3.choice, "install")

    def test_update_download_callbacks_cancel_and_install_flow(self):
        ctrl = self.controller
        fake_path = Path(self._tmp.name) / SAMPLE_UPDATE.asset_name

        def fake_download(update, dest, timeout, progress, cancel_check):
            progress(1024 * 1024, 2 * 1024 * 1024)
            return fake_path

        with patch("goldpulse.update_ui.download_update", side_effect=fake_download), \
                patch(
                    "goldpulse.update_ui.QMessageBox.question",
                    return_value=QMessageBox.StandardButton.No,
                ):
            ctrl._start_update_download(SAMPLE_UPDATE)
            self.assertTrue(ctrl._update_downloading)
            deadline = time.time() + 3.0
            while ctrl._update_downloading and time.time() < deadline:
                self.app.processEvents()
                time.sleep(0.005)
        self.assertFalse(ctrl._update_downloading)
        self.assertIsNone(ctrl._progress_dialog)
        self.assertEqual(ctrl._last_update_download_path, fake_path)
        self.assertTrue(ctrl.act_check_update.isEnabled())

        with patch(
            "goldpulse.update_ui.QMessageBox.question",
            return_value=QMessageBox.StandardButton.Yes,
        ), patch.object(ctrl, "_install_update", return_value=(True, "script")) as install, \
                patch.object(ctrl, "quit") as quit_app:
            ctrl._on_update_downloaded(SAMPLE_UPDATE, fake_path)
            install.assert_called_once_with(SAMPLE_UPDATE, fake_path)
            quit_app.assert_called_once()

        ok, message = ctrl._install_update(SAMPLE_UPDATE, fake_path)
        self.assertFalse(ok)
        self.assertIn("源码", message)

        with patch.object(ctrl, "_notify") as notify:
            ctrl._update_downloading = True
            ctrl._on_update_download_failed("__cancelled__")
            self.assertFalse(ctrl._update_downloading)
            notify.assert_not_called()
            ctrl._update_downloading = True
            ctrl._on_update_download_failed("SHA-256 校验失败")
            self.assertEqual(ctrl._last_update_error, "SHA-256 校验失败")
            notify.assert_called_once()

        fake_dialog = MagicMock()
        ctrl._progress_dialog = fake_dialog
        ctrl._on_update_progress(5 * 1024 * 1024, 10 * 1024 * 1024)
        fake_dialog.setMaximum.assert_called_with(10 * 1024 * 1024)
        fake_dialog.setValue.assert_called_with(5 * 1024 * 1024)
        self.assertIn("5.0 / 10.0 MB", fake_dialog.setLabelText.call_args.args[0])
        ctrl._on_update_progress(1024, 0)
        fake_dialog.setMaximum.assert_called_with(0)
        ctrl._download_cancel.clear()
        ctrl._on_cancel_update_download()
        self.assertTrue(ctrl._download_cancel.is_set())
        fake_dialog.setLabelText.assert_called_with("正在取消下载…")
        ctrl._progress_dialog = None

    def test_startup_update_notice_success_and_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = SettingsStore(Path(tmp))
            write_pending_update(store.home, "1.0.0", __version__, "GoldPulse-portable-x.zip")
            mark_update_ready(store.home, __version__)
            controller = GoldPulseController(
                self.app, store=store, start_feed=False, show_window=True
            )
            try:
                notice = controller._startup_update_notice
                self.assertIsNotNone(notice)
                self.assertEqual(notice.kind, "success")
                with patch.object(controller, "_show_info") as show_info:
                    controller._display_update_notice()
                show_info.assert_called_once()
                self.assertIn(__version__, show_info.call_args.args[1])
            finally:
                controller._shutdown()

        with tempfile.TemporaryDirectory() as tmp:
            store = SettingsStore(Path(tmp))
            updates = store.home / "updates"
            updates.mkdir(parents=True)
            write_pending_update(store.home, "1.0.0", "99.99.99", "GoldPulse-portable-x.zip")
            (updates / "update_result.json").write_text(
                json.dumps({"status": "failed", "message": "installer failed"}),
                encoding="utf-8",
            )
            controller = GoldPulseController(
                self.app, store=store, start_feed=False, show_window=True
            )
            try:
                notice = controller._startup_update_notice
                self.assertIsNotNone(notice)
                self.assertEqual(notice.kind, "failed")
                self.assertIn("installer failed", notice.message)
                with patch("goldpulse.update_ui.QMessageBox.warning") as warning:
                    controller._display_update_notice()
                warning.assert_called_once()
                self.assertIn("更新", warning.call_args.args[1])
            finally:
                controller._shutdown()

    def test_ota_backoff_etag_skip_and_skip_dialog(self):
        ctrl = self.controller
        ctrl._update_check_etag = "etag-1"
        ctrl._on_update_checked(None)
        self.assertEqual(ctrl.settings.update_etag, "etag-1")
        self.assertEqual(self.store.load().update_etag, "etag-1")
        self.assertTrue(ctrl.settings.update_last_check)

        ctrl.settings.update_failure_count = 0
        ctrl._on_update_check_failed("boom")
        self.assertEqual(ctrl.settings.update_failure_count, 1)
        self.assertGreater(ctrl.settings.update_retry_at, time.time())
        with patch.object(ctrl, "_start_update_check") as start:
            ctrl._auto_check_updates()
            start.assert_not_called()
            ctrl.settings.update_retry_at = 0.0
            ctrl._auto_check_updates()
            start.assert_called_once_with(silent=True)

        ctrl.tray = MagicMock()
        ctrl.settings.update_skipped_version = "2.0.0"
        ctrl._update_check_silent = True
        ctrl._update_checking = True
        ctrl._on_update_checked(SAMPLE_UPDATE)
        ctrl.tray.showMessage.assert_not_called()
        ctrl.settings.update_skipped_version = ""
        ctrl._update_checking = True
        ctrl._on_update_checked(SAMPLE_UPDATE)
        ctrl.tray.showMessage.assert_called_once()

        with patch("goldpulse.update_ui.UpdateDialog", FakeUpdateDialog), \
                patch.object(ctrl, "_start_update_download") as download:
            FakeUpdateDialog.choice_to_return = "skip"
            ctrl._show_update_dialog()
            download.assert_not_called()
        self.assertEqual(ctrl.settings.update_skipped_version, "2.0.0")
        self.assertEqual(self.store.load().update_skipped_version, "2.0.0")

    def test_update_304_preserves_discovered_update_and_manual_check_bypasses_etag(self):
        ctrl = self.controller
        ctrl._update_available = SAMPLE_UPDATE
        ctrl.settings.update_etag = "etag-known"
        ctrl._update_check_etag = "etag-known"
        ctrl._update_check_not_modified = True
        ctrl._update_check_silent = True
        ctrl._on_update_checked(None)
        self.assertIs(ctrl._update_available, SAMPLE_UPDATE)
        self.assertEqual(ctrl.settings.update_etag, "etag-known")

        with patch("goldpulse.update_ui.fetch_latest_update", return_value=None) as fetch, \
                patch.object(ctrl, "_show_info"):
            ctrl._start_update_check(silent=False)
            deadline = time.time() + 3.0
            while ctrl._update_checking and time.time() < deadline:
                self.app.processEvents()
                time.sleep(0.005)
        self.assertEqual(fetch.call_args.kwargs.get("etag"), "")
        self.assertIsNone(ctrl._update_available)

        with patch.object(ctrl, "_start_update_check") as start, \
                patch("goldpulse.update_ui.QTimer.singleShot") as single_shot:
            ctrl.settings.update_retry_at = time.time() + 60.0
            ctrl._auto_check_updates()
        start.assert_not_called()
        single_shot.assert_called_once()

    def test_settings_center_applies_values_and_proxy(self):
        ctrl = self.controller
        env_names = ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")
        saved = {name: os.environ.get(name) for name in env_names}
        values = {
            "display_mode": "minimal",
            "background_alpha": 0.87,
            "minimal_alpha": 0.35,
            "refresh_seconds": 30,
            "always_on_top": False,
            "autostart": ctrl.settings.autostart,
            "offhours_reference": ctrl.settings.offhours_reference,
            "auto_check_updates": False,
            "proxy_url": "http://127.0.0.1:7890",
        }
        FakeSettingsDialog.values_to_return = values
        try:
            with patch("goldpulse.app.SettingsDialog", FakeSettingsDialog):
                ctrl._on_settings_center_triggered()
            self.assertEqual(ctrl.settings.display_mode, "minimal")
            self.assertAlmostEqual(ctrl.settings.background_alpha, 0.87)
            self.assertAlmostEqual(ctrl.settings.minimal_alpha, 0.35)
            self.assertEqual(ctrl.settings.refresh_seconds, 30)
            self.assertFalse(ctrl.settings.always_on_top)
            self.assertFalse(ctrl.settings.auto_check_updates)
            self.assertEqual(ctrl.settings.proxy_url, "http://127.0.0.1:7890")
            self.assertTrue(ctrl.window._ghost)
            self.assertAlmostEqual(ctrl.window.card._alpha, 0.35)
            self.assertFalse(
                bool(ctrl.window.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
            )
            loaded = self.store.load()
            self.assertEqual(loaded.display_mode, "minimal")
            self.assertEqual(loaded.refresh_seconds, 30)
            for name in env_names:
                self.assertEqual(os.environ.get(name), "http://127.0.0.1:7890")
            ctrl.settings.proxy_url = ""
            ctrl._apply_proxy_env()
            for name in env_names:
                self.assertEqual(os.environ.get(name), saved[name])
            FakeSettingsDialog.values_to_return = {
                **values,
                "proxy_url": "socks5://127.0.0.1:7890",
            }
            with patch("goldpulse.app.SettingsDialog", FakeSettingsDialog), \
                    patch.object(ctrl, "_notify") as notify:
                ctrl._on_settings_center_triggered()
            notify.assert_called_once()
            self.assertIn("代理地址无效", notify.call_args.args[0])
            self.assertEqual(ctrl.settings.proxy_url, "")
        finally:
            for name, value in saved.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value

    def test_settings_dialog_widget_roundtrip(self):
        from goldpulse.dialogs import SettingsDialog as RealSettingsDialog

        dialog = RealSettingsDialog(
            None,
            Settings(
                display_mode="minimal",
                background_alpha=0.9,
                minimal_alpha=0.4,
                refresh_seconds=15,
                auto_check_updates=False,
                proxy_url="https://proxy.example:8443",
            ),
        )
        self.assertEqual(dialog.mode_combo.currentData(), "minimal")
        self.assertEqual(dialog.full_slider.value(), 90)
        self.assertEqual(dialog.minimal_slider.value(), 40)
        self.assertEqual(dialog.interval_combo.currentData(), 15)
        dialog.full_slider.setValue(93)
        dialog.minimal_slider.setValue(25)
        values = dialog.values()
        self.assertEqual(values["background_alpha"], 0.93)
        self.assertEqual(values["minimal_alpha"], 0.25)
        self.assertFalse(values["auto_check_updates"])
        self.assertEqual(values["proxy_url"], "https://proxy.example:8443")
        self.assertFalse(values["click_through"])
        with_tray = RealSettingsDialog(
            None,
            Settings(click_through=True),
            tray_available=True,
        )
        self.assertTrue(with_tray.click_through_check.isEnabled())
        self.assertTrue(with_tray.click_through_check.isChecked())
        self.assertTrue(with_tray.values()["click_through"])
        without_tray = RealSettingsDialog(
            None,
            Settings(click_through=True),
            tray_available=False,
        )
        self.assertFalse(without_tray.click_through_check.isEnabled())
        self.assertFalse(without_tray.click_through_check.isChecked())
        self.assertFalse(without_tray.values()["click_through"])

        dialog.proxy_edit.setText("http://127.0.0.1:7890")
        with patch(
            "goldpulse.dialogs.probe_proxy",
            return_value=(True, "测试成功"),
        ):
            dialog._on_proxy_test_clicked()
            deadline = time.time() + 2.0
            while dialog.proxy_test_result is None and time.time() < deadline:
                self.app.processEvents()
                time.sleep(0.005)
        self.assertEqual(dialog.proxy_test_result, (True, "测试成功"))
        self.assertEqual(dialog.values()["proxy_url"], "http://127.0.0.1:7890")
        self.assertTrue(dialog.proxy_test_btn.isEnabled())

    def test_market_status_strip_selection_and_coverage_label(self):
        from goldpulse.global_markets import market_status

        sge = market_status(
            "sge", datetime(2026, 1, 5, 10, 0, tzinfo=BEIJING_TZ)
        )
        comex = market_status(
            "comex", datetime(2026, 1, 3, 15, 0, tzinfo=BEIJING_TZ)
        )
        self.assertEqual(sge.status, "open")
        self.assertEqual(comex.status, "closed")
        strip = self.controller.window.card.market_strip
        with patch(
            "goldpulse.market_status_ui.market_statuses",
            return_value=[sge, comex],
        ):
            strip.set_markets(["comex", "sge"])
            self.assertEqual(strip.selected_markets(), ["comex", "sge"])
            self.assertEqual(strip.title_label.text(), "全球市场")
            self.assertIn("仅覆盖已接入市场", strip.caption_label.text())
            self.assertEqual(strip.chips["sge"].text(), "SGE 开")
            self.assertEqual(strip.chips["comex"].text(), "COMEX 休")
            self.assertFalse(strip.chips["sge"].isHidden())
            self.assertTrue(strip.chips["ose"].isHidden())
            self.assertIn("开市", strip.chips["sge"].toolTip())
            self.assertIn("北京时间", strip.chips["sge"].toolTip())
            self.assertIn("休市", strip.chips["comex"].toolTip())
            strip.set_markets([])
            self.assertTrue(strip.chips["sge"].isHidden())
            self.assertFalse(strip.placeholder_label.isHidden())
            self.assertEqual(strip.placeholder_label.text(), "未选择市场")
        strip.set_markets(["sge", "comex", "ose", "mcx"])

    def test_settings_dialog_market_status_controls(self):
        from goldpulse.market_calendar_dialog import (
            MarketCalendarDialog as RealMarketDialog,
        )

        def market_item(dialog, market_id):
            for index in range(dialog.market_list.count()):
                item = dialog.market_list.item(index)
                if item.data(Qt.ItemDataRole.UserRole) == market_id:
                    return item
            raise AssertionError(f"missing market item {market_id}")

        dialog = RealMarketDialog(
            None, Settings(market_status_enabled=True, market_status_markets=["comex", "ose"])
        )
        self.assertTrue(dialog.market_status_check.isChecked())
        self.assertEqual(
            market_item(dialog, "comex").checkState(), Qt.CheckState.Checked
        )
        self.assertEqual(
            market_item(dialog, "ose").checkState(), Qt.CheckState.Checked
        )
        self.assertEqual(
            market_item(dialog, "sge").checkState(), Qt.CheckState.Unchecked
        )
        market_item(dialog, "mcx").setCheckState(Qt.CheckState.Checked)
        market_item(dialog, "comex").setCheckState(Qt.CheckState.Unchecked)
        mcx_row = next(
            index
            for index in range(dialog.market_list.count())
            if dialog.market_list.item(index).data(Qt.ItemDataRole.UserRole) == "mcx"
        )
        dialog.market_list.insertItem(0, dialog.market_list.takeItem(mcx_row))
        dialog.market_alert_check.setChecked(True)
        self.assertTrue(dialog.market_alert_lead_combo.isEnabled())
        self.assertTrue(dialog.market_alert_event_checks["open"].isEnabled())
        dialog.market_alert_lead_combo.setCurrentIndex(
            dialog.market_alert_lead_combo.findData(10)
        )
        dialog.market_alert_event_checks["before_close"].setChecked(False)
        values = dialog.values()
        self.assertTrue(values["market_status_enabled"])
        self.assertEqual(values["market_status_markets"], ["mcx", "ose"])
        self.assertTrue(values["market_status_show_full"])
        self.assertTrue(values["market_status_show_minimal"])
        self.assertEqual(dialog.market_list.count(), 7)
        self.assertIn("已接入 7 个市场", dialog.market_coverage_label.text())
        self.assertIn("2027-12-31", dialog.market_coverage_label.text())
        self.assertIn("2026-12-31", dialog.market_coverage_label.text())
        self.assertIn("数据最近更新", dialog.market_coverage_label.text())
        self.assertTrue(values["auto_update_calendar"])
        self.assertTrue(values["market_alerts_enabled"])
        self.assertEqual(values["market_alert_lead_minutes"], 10)
        self.assertEqual(
            values["market_alert_events"],
            ["before_open", "open", "close"],
        )
        dialog.market_status_check.setChecked(False)
        self.assertFalse(dialog.market_list.isEnabled())
        self.assertFalse(dialog.market_full_check.isEnabled())
        self.assertFalse(dialog.market_minimal_check.isEnabled())
        self.assertFalse(dialog.values()["market_status_enabled"])

    def test_settings_center_applies_market_status_selection(self):
        ctrl = self.controller
        card = ctrl.window.card
        strip = card.market_strip
        self.assertTrue(strip.isVisible())
        self.assertEqual(card.height(), CARD_H)
        self.assertEqual(ctrl.window.height(), WINDOW_H)
        values = {
            "market_status_enabled": False,
            "market_status_markets": ["sge", "ose", "bogus", "sge"],
            "market_status_show_full": True,
            "market_status_show_minimal": False,
            "market_alerts_enabled": True,
            "market_alert_lead_minutes": 10,
            "market_alert_events": ["before_open", "open"],
            "auto_update_calendar": ctrl.settings.auto_update_calendar,
        }
        FakeMarketCalendarDialog.values_to_return = values
        FakeMarketCalendarDialog.check_requested = False
        FakeMarketCalendarDialog.import_sge_requested = False
        FakeMarketCalendarDialog.restore_sge_requested = False
        with patch("goldpulse.app.MarketCalendarDialog", FakeMarketCalendarDialog):
            ctrl._on_market_calendar_center_triggered()
        self.assertFalse(ctrl.settings.market_status_enabled)
        self.assertEqual(ctrl.settings.market_status_markets, ["sge", "ose"])
        self.assertTrue(ctrl.settings.market_alerts_enabled)
        self.assertEqual(ctrl.settings.market_alert_lead_minutes, 10)
        self.assertEqual(
            ctrl.settings.market_alert_events, ["before_open", "open"]
        )
        self.assertFalse(ctrl.settings.market_status_show_minimal)
        self.assertFalse(strip.isVisible())
        self.assertEqual(card.height(), CARD_H - MARKET_STRIP_EXTRA)
        self.assertEqual(ctrl.window.height(), WINDOW_H - MARKET_STRIP_EXTRA)
        values["market_status_enabled"] = True
        with patch("goldpulse.app.MarketCalendarDialog", FakeMarketCalendarDialog):
            ctrl._on_market_calendar_center_triggered()
        self.assertTrue(ctrl.settings.market_status_enabled)
        self.assertTrue(strip.isVisible())
        self.assertEqual(strip.selected_markets(), ["sge", "ose"])
        self.assertEqual(card.height(), CARD_H)
        self.assertEqual(ctrl.window.height(), WINDOW_H)
        ctrl.window.set_ghost_mode(True)
        self.assertFalse(strip.isVisible())
        self.assertEqual(
            card.height(), GHOST_H - GHOST_STRIP_EXTRA
        )

    def test_market_calendar_dialog_check_keeps_dialog_open(self):
        from goldpulse.market_calendar_dialog import MarketCalendarDialog

        state = {"checking": False}
        calls: list[int] = []

        def on_check() -> None:
            calls.append(1)
            state["checking"] = True

        dialog = MarketCalendarDialog(
            None,
            Settings(),
            on_check=on_check,
            is_checking=lambda: state["checking"],
        )
        self.addCleanup(dialog.deleteLater)
        dialog.show()
        self.app.processEvents()
        dialog.check_now_button.click()
        self.app.processEvents()
        self.assertTrue(dialog.isVisible())
        self.assertEqual(calls, [1])
        self.assertIn("正在检查", dialog.check_status_label.text())
        state["checking"] = False
        deadline = time.time() + 2.0
        while "检查完成" not in dialog.check_status_label.text() and time.time() < deadline:
            self.app.processEvents()
            time.sleep(0.01)
        self.assertIn("检查完成", dialog.check_status_label.text())
        self.assertTrue(dialog.isVisible())
        dialog.reject()
        self.app.processEvents()

    def test_market_status_strip_embedded_in_card_and_ghost_mode(self):
        ctrl = self.controller
        self.assertTrue(ctrl.settings.market_status_enabled)
        card = ctrl.window.card
        strip = card.market_strip
        self.assertIs(strip.parent(), card)
        self.assertFalse(strip.isWindow())
        self.assertTrue(strip.isVisible())
        ctrl.window.set_ghost_mode(True)
        self.assertTrue(strip.isVisible())
        self.assertTrue(strip._compact)
        self.assertEqual(card.height(), GHOST_H)
        self.assertEqual(ctrl.window.size().height(), GHOST_H)
        self.assertTrue(
            card.chart.geometry().bottom() < strip.geometry().top()
        )
        ctrl.window.set_ghost_mode(False)
        self.assertTrue(strip.isVisible())
        self.assertFalse(strip._compact)
        self.assertEqual(card.height(), CARD_H)
        self.assertEqual(ctrl.window.height(), WINDOW_H)

    def test_market_status_strip_all_closed_benchmark_and_countdown(self):
        from goldpulse.global_markets import market_status
        from goldpulse.market_status_ui import MarketStatusStrip

        strip = self.controller.window.card.market_strip
        self.assertIn("最近：", strip.next_label.text())
        self.assertIn("后", strip.next_label.text())
        self.assertEqual(MarketStatusStrip._format_remaining(3720), "1小时2分")
        closed_statuses = [
            market_status(mid, datetime(2026, 12, 26, 12, 0, tzinfo=BEIJING_TZ))
            for mid in ("sge", "comex", "ose", "mcx")
        ]
        self.assertTrue(all(item.status == "closed" for item in closed_statuses))
        with patch(
            "goldpulse.market_status_ui.market_statuses",
            return_value=closed_statuses,
        ):
            strip.set_markets(["sge", "comex", "ose", "mcx"])
            self.assertFalse(strip.all_closed_label.isHidden())
            self.assertTrue(strip.chips["sge"].isHidden())
            with patch(
                "goldpulse.market_status_ui.market_statuses",
                return_value=[],
            ):
                strip.refresh()
            self.assertTrue(strip.all_closed_label.isHidden())
            self.assertFalse(strip.chips["sge"].isHidden())
        lbma = market_status("lbma", datetime(2026, 1, 5, 10, 30, tzinfo=timezone.utc))
        self.assertEqual(lbma.status, "benchmark")
        with patch(
            "goldpulse.market_status_ui.market_statuses",
            return_value=[lbma],
        ):
            strip.set_markets(["lbma"])
            self.assertEqual(strip.chips["lbma"].text(), "LBMA 定价")
            self.assertTrue(strip.chips["lbma"].isHidden() is False)
        strip.set_markets(["sge", "comex", "ose", "mcx"])

    def test_market_status_strip_reorders_chips_scales_metrics_and_keeps_tooltips(self):
        strip = self.controller.window.card.market_strip
        strip.set_markets(["mcx", "sge"])
        top = strip._top_layout
        self.assertIs(top.itemAt(1).widget(), strip.chips["mcx"])
        self.assertIs(top.itemAt(2).widget(), strip.chips["sge"])
        self.assertFalse(
            strip.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        )
        self.assertFalse(
            strip.chips["mcx"].testAttribute(
                Qt.WidgetAttribute.WA_TransparentForMouseEvents
            )
        )
        self.assertTrue(strip.chips["mcx"].toolTip())
        strip.set_ui_scale(0.75)
        self.assertEqual(top.spacing(), round(4 * 0.75))
        self.assertEqual(strip.chips["mcx"].contentsMargins().left(), round(3 * 0.75))
        strip.set_ui_scale(1.0)

    def test_market_status_mode_visibility_and_all_markets_order(self):
        ctrl = self.controller
        card = ctrl.window.card
        strip = card.market_strip
        ctrl.settings.market_status_show_full = False
        ctrl.settings.market_status_show_minimal = True
        ctrl._apply_market_status_settings()
        self.app.processEvents()
        self.assertFalse(strip.isVisible())
        self.assertEqual(card.height(), CARD_H - MARKET_STRIP_EXTRA)
        ctrl.window.set_ghost_mode(True)
        self.app.processEvents()
        self.assertTrue(strip.isVisible())
        self.assertEqual(card.height(), GHOST_H)
        ctrl.window.set_ghost_mode(False)
        all_ids = ["hkgx", "lbma", "sge", "comex", "ose", "mcx", "dgcx"]
        ctrl.settings.market_status_show_full = True
        ctrl.settings.market_status_markets = all_ids
        ctrl._apply_market_status_settings()
        self.assertTrue(strip.isVisible())
        self.assertEqual(strip.selected_markets(), all_ids)
        self.assertEqual(card.height(), CARD_H)
        self.assertIn("2026-12-31", strip.caption_label.text())
        self.assertEqual(ctrl.window.height(), WINDOW_H)

    def test_settings_center_rejects_empty_market_selection(self):
        ctrl = self.controller
        before = list(ctrl.settings.market_status_markets)
        FakeMarketCalendarDialog.values_to_return = {
            "market_status_enabled": True,
            "market_status_markets": [],
        }
        FakeMarketCalendarDialog.check_requested = False
        FakeMarketCalendarDialog.import_sge_requested = False
        FakeMarketCalendarDialog.restore_sge_requested = False
        with patch(
            "goldpulse.app.MarketCalendarDialog", FakeMarketCalendarDialog
        ), patch.object(ctrl, "_notify") as notify:
            ctrl._on_market_calendar_center_triggered()
        notify.assert_called_once()
        self.assertEqual(ctrl.settings.market_status_markets, before)

    def test_manual_market_calendar_check_reports_no_updates(self):
        ctrl = self.controller
        ctrl._market_calendar_check_silent = False
        with patch.object(ctrl, "_show_info") as show:
            ctrl._on_market_calendar_checked({"items": {}, "errors": {}})
        show.assert_called_once()
        self.assertEqual(show.call_args.args[0], "全球市场日历已是最新")

    def test_market_detail_dialog_and_menu_actions(self):
        from goldpulse.dialogs import MarketDetailDialog

        dialog = MarketDetailDialog(None)
        self.assertEqual(dialog.table.rowCount(), 7)
        self.assertEqual(dialog.table.columnCount(), 8)
        self.assertIn("覆盖提醒", dialog.summary_label.text())
        dialog.refresh()
        self.assertEqual(dialog.table.rowCount(), 7)
        dialog.deleteLater()
        ctrl = self.controller
        self.assertTrue(ctrl.act_market_detail.isEnabled())
        with patch("goldpulse.app.MarketDetailDialog") as dialog_cls:
            ctrl.act_market_detail.trigger()
        dialog_cls.assert_called_once()
        with patch.object(ctrl, "_start_market_calendar_check") as start:
            ctrl.act_fetch_market_calendars.trigger()
        start.assert_called_once_with(silent=False)

    def test_market_detail_refresh_updates_coverage_summary(self):
        from goldpulse.dialogs import MarketDetailDialog

        dialog = MarketDetailDialog(None)
        self.addCleanup(dialog.deleteLater)
        with patch(
            "goldpulse.dialogs.now_beijing",
            return_value=datetime(2030, 1, 1, 10, 0, tzinfo=BEIJING_TZ),
        ):
            dialog.refresh()
        self.assertIn("已过期", dialog.summary_label.text())

    def test_market_calendar_center_menu_and_unified_check_summary(self):
        ctrl = self.controller
        self.assertIn(ctrl.act_market_calendar, ctrl.menu.actions())
        for old_action in (
            ctrl.act_import_calendar,
            ctrl.act_restore_calendar,
            ctrl.act_fetch_calendar,
            ctrl.act_market_detail,
            ctrl.act_fetch_market_calendars,
            ctrl.act_auto_update_calendar,
        ):
            self.assertNotIn(old_action, ctrl.reference_menu.actions())
        FakeMarketCalendarDialog.values_to_return = {
            "market_status_enabled": True,
            "market_status_markets": ["sge", "comex"],
            "market_status_show_full": True,
            "market_status_show_minimal": True,
            "market_alerts_enabled": False,
            "market_alert_lead_minutes": 5,
            "market_alert_events": [],
            "auto_update_calendar": True,
        }
        FakeMarketCalendarDialog.check_requested = True
        FakeMarketCalendarDialog.import_sge_requested = False
        FakeMarketCalendarDialog.restore_sge_requested = False
        with patch(
            "goldpulse.app.MarketCalendarDialog", FakeMarketCalendarDialog
        ), patch.object(ctrl, "_start_unified_calendar_check") as unified:
            ctrl._on_market_calendar_center_triggered()
        unified.assert_called_once()
        ctrl._calendar_center_before = (
            ("2026-12-21", "2027-12-31"),
            {
                "sge": ("2026-12-21", "2027-12-31", ""),
                "comex": ("2026-12-26", "2028-12-31", ""),
            },
        )
        ctrl.settings.calendar_last_error = ""
        ctrl.settings.market_calendar_last_error = ""
        ctrl._calendar_center_checking = True
        ctrl._suppress_calendar_notifications = True
        after = (
            ("2026-12-28", "2027-12-31"),
            {
                "sge": ("2026-12-21", "2027-12-31", ""),
                "comex": ("2026-12-28", "2028-12-31", ""),
                "lbma": ("2026-12-28", "2028-12-31", ""),
            },
        )
        with patch.object(
            ctrl, "_calendar_center_snapshot", return_value=after
        ), patch.object(ctrl, "_show_info") as show:
            ctrl._finish_unified_calendar_check()
        show.assert_called_once()
        summary = show.call_args.args[1]
        self.assertIn("上金所休市日历已更新", summary)
        self.assertIn("comex", summary)
        self.assertFalse(ctrl._calendar_center_checking)
        self.assertFalse(ctrl._suppress_calendar_notifications)

    def test_unified_check_queues_when_single_calendar_check_is_running(self):
        ctrl = self.controller
        ctrl._calendar_checking = True
        ctrl._calendar_center_checking = False
        ctrl._calendar_center_pending_start = False
        with patch.object(ctrl, "_start_calendar_check") as start_sge, \
                patch.object(ctrl, "_start_market_calendar_check") as start_market, \
                patch("goldpulse.app.QTimer.singleShot") as single_shot:
            ctrl._start_unified_calendar_check()
            self.assertTrue(ctrl._calendar_center_pending_start)
            self.assertTrue(ctrl._calendar_center_check_active())
            self.assertFalse(ctrl._calendar_center_checking)
            start_sge.assert_not_called()
            start_market.assert_not_called()
            ctrl._calendar_checking = False
            ctrl._poll_pending_unified_calendar_check()
            start_sge.assert_called_once_with(silent=False)
            start_market.assert_called_once_with(silent=False)
        self.assertFalse(ctrl._calendar_center_pending_start)
        self.assertTrue(ctrl._calendar_center_checking)
        single_shot.assert_called()

    def test_center_enabling_auto_update_clears_failure_backoff(self):
        ctrl = self.controller
        ctrl.settings.auto_update_calendar = False
        ctrl.settings.calendar_retry_at = time.time() + 3600.0
        ctrl.settings.market_calendar_retry_at = time.time() + 3600.0
        ctrl.settings.calendar_failure_count = 4
        ctrl.settings.market_calendar_failure_count = 3
        FakeMarketCalendarDialog.values_to_return = {
            "market_status_enabled": ctrl.settings.market_status_enabled,
            "auto_update_calendar": True,
        }
        FakeMarketCalendarDialog.check_requested = False
        FakeMarketCalendarDialog.import_sge_requested = False
        FakeMarketCalendarDialog.restore_sge_requested = False
        with patch("goldpulse.app.MarketCalendarDialog", FakeMarketCalendarDialog):
            ctrl._on_market_calendar_center_triggered()
        self.assertEqual(ctrl.settings.calendar_retry_at, 0.0)
        self.assertEqual(ctrl.settings.market_calendar_retry_at, 0.0)
        self.assertEqual(ctrl.settings.calendar_failure_count, 0)
        self.assertEqual(ctrl.settings.market_calendar_failure_count, 0)

    def test_auto_calendar_menu_toggle_clears_failure_backoff(self):
        ctrl = self.controller
        ctrl.settings.calendar_retry_at = time.time() + 3600.0
        ctrl.settings.market_calendar_retry_at = time.time() + 3600.0
        ctrl.settings.calendar_failure_count = 4
        ctrl.settings.market_calendar_failure_count = 3
        with patch("goldpulse.calendar_update.QTimer.singleShot"):
            ctrl._on_auto_update_calendar_toggled(True)
        self.assertEqual(ctrl.settings.calendar_retry_at, 0.0)
        self.assertEqual(ctrl.settings.market_calendar_retry_at, 0.0)
        self.assertEqual(ctrl.settings.calendar_failure_count, 0)
        self.assertEqual(ctrl.settings.market_calendar_failure_count, 0)

    def test_unified_check_summary_detects_same_date_coverage_change(self):
        ctrl = self.controller
        ctrl._calendar_center_before = (
            ("2026-12-28", "2027-12-31"),
            {
                "comex": ("2026-12-28", "2027-12-31", ""),
                "lbma": ("2026-12-28", "2027-12-31", ""),
            },
        )
        after = (
            ("2026-12-28", "2027-12-31"),
            {
                "comex": ("2026-12-28", "2028-12-31", ""),
                "lbma": ("2026-12-28", "2027-12-31", ""),
            },
        )
        ctrl._calendar_center_checking = True
        ctrl.settings.calendar_last_error = ""
        ctrl.settings.market_calendar_last_error = ""
        with patch.object(
            ctrl, "_calendar_center_snapshot", return_value=after
        ), patch.object(ctrl, "_show_info") as show:
            ctrl._finish_unified_calendar_check()
        summary = show.call_args.args[1]
        self.assertIn("comex", summary)
        self.assertIn("上金所休市日历已是最新", summary)

    def test_global_calendar_coverage_warning_signature(self):
        ctrl = self.controller
        ctrl.settings.market_status_markets = ["hkgx"]
        ctrl._global_calendar_warning_signature = ()
        ctrl._warn_global_calendar_if_needed()
        self.assertTrue(
            any(sig.startswith("hkgx:") for sig in ctrl._global_calendar_warning_signature)
        )

    def test_market_alert_scheduler_deduplicates_and_respects_pause(self):
        from goldpulse.global_markets import MarketEvent

        ctrl = self.controller
        now = datetime.now(timezone.utc)
        ctrl.settings.market_alerts_enabled = True
        ctrl.settings.market_status_markets = ["dgcx"]
        ctrl.settings.market_alert_lead_minutes = 5
        ctrl.settings.market_alert_events = ["before_open", "open"]
        ctrl.settings.market_alert_sent = {}
        ctrl.settings.alert_paused = False
        ctrl.settings.alert_snooze_until = 0.0
        ctrl.settings.alert_muted = False
        event = MarketEvent(
            "dgcx",
            "DGCX 黄金期货",
            "open",
            now + timedelta(minutes=5),
            "continuous",
            "连续交易",
        )
        with patch("goldpulse.app.market_events", return_value=[event]), patch.object(
            ctrl, "_send_market_alert"
        ) as send:
            ctrl._check_market_alerts()
            send.assert_called_once()
            self.assertEqual(send.call_args.args[1], "before_open")
            ctrl._check_market_alerts()
        self.assertEqual(send.call_count, 1)
        ctrl.settings.market_alert_sent = {}
        event_open = MarketEvent(
            "dgcx",
            "DGCX 黄金期货",
            "open",
            now,
            "continuous",
            "连续交易",
        )
        with patch(
            "goldpulse.app.market_events", return_value=[event_open]
        ), patch.object(ctrl, "_send_market_alert") as send:
            ctrl._check_market_alerts()
            send.assert_called_once()
            self.assertEqual(send.call_args.args[1], "open")
        ctrl.settings.market_alert_sent = {}
        ctrl.settings.alert_paused = True
        with patch(
            "goldpulse.app.market_events", return_value=[event]
        ), patch.object(ctrl, "_send_market_alert") as send:
            ctrl._check_market_alerts()
        send.assert_not_called()
        self.assertEqual(ctrl.settings.market_alert_sent, {})

    def test_alert_snooze_blocks_trigger_until_cleared(self):
        ctrl = self.controller
        with patch("goldpulse.app.classify_market_state", return_value="trading"):
            ctrl._on_snapshot(mock_snapshot(779.0))
        ctrl.settings.alert_upper = 770.0
        ctrl.settings.alert_lower = None
        ctrl.settings.alert_percent = None
        ctrl.settings.alert_repeat = True
        ctrl.settings.alert_upper_latched = False
        ctrl.settings.alert_history = []
        ctrl._on_alert_snooze_1h()
        self.assertTrue(ctrl._alert_snoozed())
        self.assertFalse(ctrl._has_armed_alerts())
        ctrl._check_alert()
        self.assertEqual(ctrl.settings.alert_history, [])
        ctrl._on_alert_snooze_clear()
        self.assertFalse(ctrl._alert_snoozed())
        self.assertTrue(ctrl._has_armed_alerts())
        with patch.object(ctrl, "_apply_refresh_pacing"):
            ctrl._check_alert()
        self.assertTrue(ctrl.settings.alert_history)
        self.assertEqual(ctrl.settings.alert_upper, 770.0)
        self.assertTrue(ctrl.settings.alert_upper_latched)
        self.assertEqual(self.store.load().alert_snooze_until, 0.0)

    def test_hidden_window_resumes_feed_when_alerts_are_armed(self):
        ctrl = self.controller
        ctrl.hide_window()
        self.assertTrue(ctrl.feed._paused)
        set_alert_via_dialog(ctrl, upper=800.0)
        self.assertFalse(ctrl.feed._paused)
        ctrl._on_alert_paused_toggled(True)
        self.assertTrue(ctrl.feed._paused)
        ctrl._on_alert_paused_toggled(False)
        self.assertFalse(ctrl.feed._paused)
        ctrl._set_alert_snooze_until(time.time() + 60.0)
        self.assertTrue(ctrl.feed._paused)
        ctrl._on_alert_snooze_clear()
        self.assertFalse(ctrl.feed._paused)

    def test_calendar_fetch_from_github_updates_user_file(self):
        ctrl = self.controller
        bundled = (ROOT / "goldpulse" / "holidays.json").read_text(encoding="utf-8")
        with patch.object(ctrl, "_fetch_remote_calendar_text", return_value=bundled), \
                patch.object(ctrl, "_fetch_remote_calendar_signature_text", return_value="sig"), \
                patch.object(ctrl, "_verify_remote_calendar_signature", return_value=True), \
                patch.object(ctrl, "_show_info") as show_info:
            ctrl._on_fetch_calendar_triggered()
        self.assertTrue((self.store.home / "holidays.json").is_file())
        show_info.assert_called_once()
        self.assertIn("休市日历已更新", show_info.call_args.args[0])
        self.assertIn("RSA 发布签名", show_info.call_args.args[1])

    def test_calendar_fetch_rejects_invalid_signature(self):
        ctrl = self.controller
        bundled = (ROOT / "goldpulse" / "holidays.json").read_text(encoding="utf-8")
        with patch.object(ctrl, "_fetch_remote_calendar_text", return_value=bundled + "\n"), \
                patch.object(ctrl, "_fetch_remote_calendar_signature_text", return_value="x"), \
                patch.object(ctrl, "_verify_remote_calendar_signature", return_value=False), \
                patch.object(ctrl, "_notify") as notify:
            ctrl._on_fetch_calendar_triggered()
        notify.assert_called_once()
        self.assertIn("签名", notify.call_args.args[1])
        self.assertFalse((self.store.home / "holidays.json").exists())

    def test_bundled_calendar_signature_is_valid(self):
        import base64

        from goldpulse.trading_calendar import normalized_calendar_bytes
        from goldpulse.updater import verify_data_signature

        cert_text = (ROOT / "goldpulse" / "holidays.json").read_text(encoding="utf-8")
        signature = base64.b64decode(
            (ROOT / "goldpulse" / "holidays.json.sig").read_text(encoding="ascii").strip()
        )
        self.assertTrue(
            verify_data_signature(normalized_calendar_bytes(cert_text), signature)
        )

    def test_auto_calendar_background_check_applies_newer_calendar(self):
        ctrl = self.controller
        self.addCleanup(load_bundled_calendar)
        text = newer_calendar_text()

        class ImmediateThread:
            def __init__(self, target, name=None, daemon=None):
                self._target = target

            def start(self):
                self._target()

        with patch(
            "goldpulse.calendar_update.threading.Thread", ImmediateThread
        ), patch(
            "goldpulse.calendar_update.fetch_remote_calendar",
            return_value=(text, '"etag-new"'),
        ), patch(
            "goldpulse.calendar_update.fetch_remote_calendar_signature",
            return_value="sig",
        ), patch(
            "goldpulse.calendar_update.verify_remote_calendar_signature",
            return_value=True,
        ), patch.object(ctrl, "_notify") as notify:
            ctrl._start_calendar_check(silent=True)
        self.assertFalse(ctrl._calendar_checking)
        self.assertTrue((self.store.home / "holidays.json").is_file())
        status = calendar_status()
        self.assertTrue(status["user_override"])
        self.assertEqual(status["updated_at"], "2027-01-01")
        self.assertEqual(status["latest"].isoformat(), "2028-12-31")
        self.assertEqual(ctrl.settings.calendar_etag, '"etag-new"')
        self.assertEqual(ctrl.settings.calendar_failure_count, 0)
        self.assertEqual(ctrl.settings.calendar_retry_at, 0.0)
        self.assertTrue(ctrl.settings.calendar_last_check)
        notify.assert_called_once()
        self.assertIn("自动更新", notify.call_args.args[0])

    def test_auto_calendar_unchanged_older_and_toggle(self):
        ctrl = self.controller
        self.addCleanup(load_bundled_calendar)
        with patch.object(ctrl, "_notify") as notify:
            ctrl._on_calendar_check_checked(
                {"unchanged": True, "etag": '"etag-304"'}
            )
        self.assertEqual(ctrl.settings.calendar_etag, '"etag-304"')
        self.assertTrue(ctrl.settings.calendar_last_check)
        notify.assert_not_called()
        self.assertFalse((self.store.home / "holidays.json").exists())

        older = json.loads(
            (ROOT / "goldpulse" / "holidays.json").read_text(encoding="utf-8")
        )
        older["updated_at"] = "2026-01-01"
        text = json.dumps(older, ensure_ascii=False)
        data = parse_calendar_text(text)
        with patch.object(ctrl, "_notify") as notify:
            ctrl._on_calendar_check_checked(
                {
                    "unchanged": False,
                    "etag": '"etag-older"',
                    "text": text,
                    "data": data,
                }
            )
        notify.assert_not_called()
        self.assertFalse((self.store.home / "holidays.json").exists())
        self.assertEqual(calendar_status()["updated_at"], "2026-12-21")

        self.assertTrue(ctrl.act_auto_update_calendar.isChecked())
        ctrl.act_auto_update_calendar.trigger()
        self.assertFalse(ctrl.settings.auto_update_calendar)
        self.assertFalse(self.store.load().auto_update_calendar)
        self.assertFalse(ctrl.act_auto_update_calendar.isChecked())

    def test_auto_calendar_failure_backoff_and_scheduling(self):
        ctrl = self.controller
        with patch.object(ctrl, "_start_calendar_check") as start:
            ctrl._auto_check_calendar()
        start.assert_called_once_with(silent=True)

        ctrl._calendar_check_silent = False
        with patch.object(ctrl, "_notify") as notify:
            ctrl._on_calendar_check_failed("临时网络错误")
        self.assertEqual(ctrl.settings.calendar_failure_count, 1)
        self.assertEqual(ctrl.settings.calendar_last_error, "临时网络错误")
        self.assertGreater(ctrl.settings.calendar_retry_at, time.time())
        notify.assert_called_once_with("检查休市日历失败", "临时网络错误")
        with patch.object(ctrl, "_start_calendar_check") as start:
            ctrl._auto_check_calendar()
        start.assert_not_called()

    def test_calendar_check_ignores_etag_without_local_override(self):
        ctrl = self.controller
        ctrl.settings.calendar_etag = '"etag-stale"'
        seen: dict[str, str] = {}

        def fake_fetch(etag: str = "", timeout: float = 8.0) -> dict:
            seen["etag"] = etag
            return {"unchanged": True, "etag": etag}

        with patch(
            "goldpulse.calendar_update.fetch_verified_calendar",
            side_effect=fake_fetch,
        ):
            ctrl._start_calendar_check(silent=True)
            deadline = time.time() + 3.0
            while ctrl._calendar_checking and time.time() < deadline:
                self.app.processEvents()
                time.sleep(0.005)
        self.assertEqual(seen["etag"], "")

    def test_calendar_near_expiry_warning(self):
        ctrl = self.controller
        ctrl._calendar_warned = False
        ctrl.tray = MagicMock()
        latest = (datetime(2026, 12, 23) + timedelta(days=5)).date()
        with patch(
            "goldpulse.app.calendar_status",
            return_value={
                "expired": False,
                "error": None,
                "latest": latest,
            },
        ):
            ctrl._warn_calendar_if_needed()
            ctrl._warn_calendar_if_needed()
        ctrl.tray.showMessage.assert_called_once()
        message = ctrl.tray.showMessage.call_args.args[1]
        self.assertIn("还剩 5 天", message)
        self.assertIn("自动检查", message)

    def test_calendar_expiry_warning_uses_toast_without_tray(self):
        ctrl = self.controller
        ctrl._calendar_warned = False
        ctrl.tray = None
        latest = (datetime(2026, 12, 23) + timedelta(days=5)).date()
        with patch(
            "goldpulse.app.calendar_status",
            return_value={
                "expired": False,
                "error": None,
                "latest": latest,
            },
        ), patch.object(ctrl, "_toast_fallback") as toast:
            ctrl._warn_calendar_if_needed()
        toast.assert_called_once()
        self.assertIn("还剩 5 天", toast.call_args.args[1])

    def test_market_calendar_auto_update_applies_newer_remote(self):
        ctrl = self.controller
        text = newer_market_text("comex")
        info = parse_market_calendar_text(text, expected_id="comex")
        target = self.store.home / "market_calendars" / "comex.json"
        self.addCleanup(lambda: target.unlink(missing_ok=True))
        self.addCleanup(clear_market_cache)
        with patch.object(ctrl, "_notify") as notify:
            ctrl._on_market_calendar_checked(
                {
                    "items": {
                        "comex": {
                            "unchanged": False,
                            "etag": '"etag-new"',
                            "text": text,
                            "info": info,
                        }
                    },
                    "errors": {},
                }
            )
        self.assertTrue(target.is_file())
        self.assertEqual(market_info("comex")["updated_at"], "2027-02-01")
        self.assertEqual(
            ctrl.settings.market_calendar_etags.get("comex"), '"etag-new"'
        )
        self.assertEqual(ctrl.settings.market_calendar_last_error, "")
        self.assertEqual(ctrl.settings.market_calendar_failure_count, 0)
        self.assertTrue(ctrl.settings.market_calendar_last_check)
        notify.assert_called_once()
        self.assertIn("全球市场日历", notify.call_args.args[0])

    def test_market_calendar_check_ignores_etag_without_local_override(self):
        ctrl = self.controller
        ctrl.settings.market_calendar_etags = {"comex": '"etag-stale"'}
        seen: dict[str, str] = {}

        def fake_fetch(
            market_id: str, etag: str = "", timeout: float = 8.0
        ) -> dict:
            seen[market_id] = etag
            return {"market_id": market_id, "unchanged": True, "etag": etag}

        with patch(
            "goldpulse.market_calendar_update.fetch_verified_market_calendar",
            side_effect=fake_fetch,
        ):
            ctrl._start_market_calendar_check(silent=True)
            deadline = time.time() + 3.0
            while ctrl._market_calendar_checking and time.time() < deadline:
                self.app.processEvents()
                time.sleep(0.005)
        self.assertEqual(seen["comex"], "")

    def test_market_calendar_auto_update_accepts_later_coverage_same_date(self):
        ctrl = self.controller
        payload = json.loads(
            (ROOT / "goldpulse" / "market_calendars" / "lbma.json").read_text(
                encoding="utf-8"
            )
        )
        payload["coverage"] = ["2026-01-01", "2028-12-31"]
        text = json.dumps(payload, ensure_ascii=False)
        info = parse_market_calendar_text(text, expected_id="lbma")
        target = self.store.home / "market_calendars" / "lbma.json"
        self.addCleanup(lambda: target.unlink(missing_ok=True))
        self.addCleanup(clear_market_cache)
        with patch.object(ctrl, "_notify") as notify:
            ctrl._on_market_calendar_checked(
                {
                    "items": {
                        "lbma": {
                            "unchanged": False,
                            "etag": '"etag-lbma"',
                            "text": text,
                            "info": info,
                        }
                    },
                    "errors": {},
                }
            )
        self.assertTrue(target.is_file())
        self.assertEqual(market_info("lbma")["coverage"][1], "2028-12-31")
        notify.assert_called_once()

    def test_market_calendar_auto_update_ignores_older_and_records_errors(self):
        ctrl = self.controller
        older = json.loads(
            (ROOT / "goldpulse" / "market_calendars" / "comex.json").read_text(
                encoding="utf-8"
            )
        )
        older["updated_at"] = "2026-01-01"
        text = json.dumps(older, ensure_ascii=False)
        info = parse_market_calendar_text(text, expected_id="comex")
        target = self.store.home / "market_calendars" / "comex.json"
        self.addCleanup(clear_market_cache)
        with patch.object(ctrl, "_notify") as notify:
            ctrl._on_market_calendar_checked(
                {
                    "items": {
                        "comex": {
                            "unchanged": False,
                            "etag": '"older"',
                            "text": text,
                            "info": info,
                        }
                    },
                    "errors": {"ose": "网络失败"},
                }
            )
        self.assertFalse(target.exists())
        notify.assert_not_called()
        self.assertEqual(ctrl.settings.market_calendar_failure_count, 1)
        self.assertIn("ose", ctrl.settings.market_calendar_last_error)
        self.assertGreater(ctrl.settings.market_calendar_retry_at, time.time())

    def test_market_calendar_auto_check_scheduling_and_failure(self):
        ctrl = self.controller
        with patch.object(ctrl, "_start_market_calendar_check") as start:
            ctrl._auto_check_market_calendars()
        start.assert_called_once_with()
        ctrl._market_calendar_check_silent = False
        with patch.object(ctrl, "_notify") as notify:
            ctrl._on_market_calendar_check_failed("临时网络错误")
        self.assertEqual(ctrl.settings.market_calendar_failure_count, 1)
        self.assertEqual(ctrl.settings.market_calendar_last_error, "临时网络错误")
        self.assertGreater(ctrl.settings.market_calendar_retry_at, time.time())
        notify.assert_called_once_with("检查全球市场日历失败", "临时网络错误")
        with patch.object(ctrl, "_start_market_calendar_check") as start:
            ctrl._auto_check_market_calendars()
        start.assert_not_called()

    def test_settings_export_import_and_reset(self):
        ctrl = self.controller
        env_names = ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")
        saved_env = {name: os.environ.get(name) for name in env_names}
        path = Path(self._tmp.name) / "settings-export.json"
        try:
            ctrl.settings.background_alpha = 0.77
            ctrl.settings.refresh_seconds = 30
            ctrl.settings.proxy_url = "http://user:secret@127.0.0.1:7890"
            ok, message = ctrl._export_settings_to(path)
            self.assertTrue(ok, message)
            self.assertIn("代理凭据未导出", message)
            self.assertNotIn("secret", path.read_text(encoding="utf-8"))
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["settings"]["background_alpha"], 0.77)
            self.assertEqual(data["settings"]["refresh_seconds"], 30)
            self.assertEqual(data["settings"]["proxy_url"], "http://127.0.0.1:7890")

            data["settings"].update(
                {
                    "display_mode": "minimal",
                    "minimal_alpha": 0.4,
                    "alert_upper": 800.0,
                    "proxy_url": "http://127.0.0.1:9999",
                }
            )
            path.write_text(json.dumps(data), encoding="utf-8")
            with patch("goldpulse.settings_actions.autostart_supported", return_value=False):
                ok, message = ctrl._import_settings_from(path)
            self.assertTrue(ok, message)
            self.assertEqual(ctrl.settings.display_mode, "minimal")
            self.assertAlmostEqual(ctrl.settings.minimal_alpha, 0.4)
            self.assertEqual(ctrl.settings.alert_upper, 800.0)
            self.assertEqual(ctrl.settings.proxy_url, "http://127.0.0.1:9999")
            self.assertTrue(ctrl.window._ghost)
            self.assertEqual(os.environ.get("HTTPS_PROXY"), "http://127.0.0.1:9999")
            self.assertEqual(self.store.load().display_mode, "minimal")

            with patch("goldpulse.settings_actions.autostart_supported", return_value=False), \
                    patch(
                        "goldpulse.settings_actions.QMessageBox.question",
                        return_value=QMessageBox.StandardButton.Yes,
                    ), patch.object(ctrl, "_show_info") as show_info:
                ctrl._on_reset_settings_triggered()
            self.assertEqual(ctrl.settings.display_mode, "full")
            self.assertEqual(ctrl.settings.refresh_seconds, 10)
            self.assertIsNone(ctrl.settings.alert_upper)
            self.assertEqual(ctrl.settings.proxy_url, "")
            self.assertFalse(ctrl.window._ghost)
            self.assertNotEqual(os.environ.get("HTTPS_PROXY"), "http://127.0.0.1:9999")
            show_info.assert_called_once()
        finally:
            for name, value in saved_env.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value

    def test_settings_import_clears_volatile_state_and_applies_market_ui(self):
        ctrl = self.controller
        export_path = Path(self._tmp.name) / "volatile-export.json"
        ctrl.settings.update_etag = '"u1"'
        ctrl.settings.calendar_etag = '"c1"'
        ctrl.settings.market_calendar_etags = {"comex": '"m1"'}
        ctrl.settings.market_alert_sent = {"k": "v"}
        ok, _message = ctrl._export_settings_to(export_path)
        self.assertTrue(ok)
        data = json.loads(export_path.read_text(encoding="utf-8"))
        for key in (
            "update_etag",
            "calendar_etag",
            "market_calendar_etags",
            "market_alert_sent",
        ):
            self.assertNotIn(key, data["settings"])

        incoming = Path(self._tmp.name) / "incoming-market-settings.json"
        incoming.write_text(
            json.dumps(
                {
                    "settings": {
                        "market_status_markets": ["lbma"],
                        "market_status_show_full": False,
                        "market_status_show_minimal": True,
                        "alert_upper": 800.0,
                        "calendar_etag": '"should-not-import"',
                        "market_calendar_etags": {"comex": '"should-not-import"'},
                        "market_alert_sent": {"x": "y"},
                    }
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        ctrl.hide_window()
        self.assertTrue(ctrl.feed._paused)
        with patch("goldpulse.settings_actions.autostart_supported", return_value=False):
            ok, message = ctrl._import_settings_from(incoming)
        self.assertTrue(ok, message)
        self.assertIs(ctrl.window._settings, ctrl.settings)
        self.assertEqual(
            ctrl.window.card.market_strip.selected_markets(), ["lbma"]
        )
        self.assertEqual(ctrl.settings.calendar_etag, "")
        self.assertEqual(ctrl.settings.market_calendar_etags, {})
        self.assertEqual(ctrl.settings.market_alert_sent, {})
        self.assertFalse(ctrl.feed._paused)
        self.assertFalse(ctrl.settings.market_status_show_full)

    def test_settings_import_rejects_malformed_envelope_and_accepts_bom(self):
        ctrl = self.controller
        bad = Path(self._tmp.name) / "bad-settings.json"
        bad.write_text(
            json.dumps({"application": "GoldPulse", "settings": []}),
            encoding="utf-8",
        )
        ok, message = ctrl._import_settings_from(bad)
        self.assertFalse(ok)
        self.assertIn("settings", message)
        bom = Path(self._tmp.name) / "bom-settings.json"
        bom.write_text(
            json.dumps({"settings": {"refresh_seconds": 15}}, ensure_ascii=False),
            encoding="utf-8-sig",
        )
        with patch("goldpulse.settings_actions.autostart_supported", return_value=False):
            ok, message = ctrl._import_settings_from(bom)
        self.assertTrue(ok, message)
        self.assertEqual(ctrl.settings.refresh_seconds, 15)
    def test_proxy_test_thread_and_result_feedback(self):
        ctrl = self.controller
        with patch("goldpulse.settings_actions.threading.Thread") as thread:
            ctrl._proxy_testing = False
            ctrl._on_test_proxy_triggered()
            thread.assert_called_once()
            self.assertTrue(ctrl._proxy_testing)
            self.assertEqual(thread.call_args.kwargs["args"], ((ctrl.settings.proxy_url or "").strip(),))
        with patch.object(ctrl, "_notify") as notify:
            ctrl._on_proxy_probe_finished(True, "连接成功")
            self.assertFalse(ctrl._proxy_testing)
            notify.assert_called_once_with("代理连接测试成功", "连接成功")
        with patch("goldpulse.settings_actions.probe_proxy", return_value=(False, "连接失败")), \
                patch.object(ctrl, "_notify") as notify:
            ctrl._run_proxy_probe("http://127.0.0.1:7890")
            self.app.processEvents()
            notify.assert_called_once_with("代理连接测试失败", "连接失败")

    def test_import_settings_preview_requires_confirmation_and_backs_up(self):
        ctrl = self.controller
        path = Path(self._tmp.name) / "incoming-settings.json"
        path.write_text(
            json.dumps(
                {
                    "settings": {
                        "display_mode": "minimal",
                        "minimal_alpha": 0.4,
                        "refresh_seconds": 15,
                    }
                }
            ),
            encoding="utf-8",
        )
        with patch(
            "goldpulse.settings_actions.QFileDialog.getOpenFileName",
            return_value=(str(path), ""),
        ), patch(
            "goldpulse.settings_actions.QMessageBox.question",
            return_value=QMessageBox.StandardButton.No,
        ) as question:
            ctrl._on_import_settings_triggered()
        question.assert_called_once()
        self.assertIn("显示模式", question.call_args.args[2])
        self.assertEqual(ctrl.settings.display_mode, "full")
        self.assertFalse(list(self.store.home.glob("settings-backup-*.json")))

        with patch(
            "goldpulse.settings_actions.QFileDialog.getOpenFileName",
            return_value=(str(path), ""),
        ), patch(
            "goldpulse.settings_actions.QMessageBox.question",
            return_value=QMessageBox.StandardButton.Yes,
        ), patch.object(ctrl, "_show_info") as info:
            ctrl._on_import_settings_triggered()
        self.assertEqual(ctrl.settings.display_mode, "minimal")
        self.assertEqual(ctrl.settings.refresh_seconds, 15)
        backups = list(self.store.home.glob("settings-backup-*.json"))
        self.assertEqual(len(backups), 1)
        self.assertTrue(info.called)
        self.assertIn("备份", info.call_args.args[1])

    def test_reset_settings_file_backs_up_and_restores_defaults(self):
        self.store.save(Settings(display_mode="minimal", background_alpha=0.7, refresh_seconds=30))
        backup = reset_settings_file(self.store)
        self.assertIsNotNone(backup)
        self.assertTrue(backup.is_file())
        old = json.loads(backup.read_text(encoding="utf-8"))
        self.assertEqual(old["display_mode"], "minimal")
        self.assertEqual(old["refresh_seconds"], 30)
        loaded = self.store.load()
        self.assertEqual(loaded.display_mode, "full")
        self.assertEqual(loaded.refresh_seconds, 10)
        self.assertAlmostEqual(loaded.background_alpha, 0.82)

    def test_daily_history_records_restores_and_exports(self):
        ctrl = self.controller
        with patch("goldpulse.app.classify_market_state", return_value="trading"):
            ctrl._on_snapshot(mock_snapshot(779.0))
        ctrl._save_price_history(force=True)
        self.assertTrue(self.store.price_history_path.is_file())
        day = ctrl._snapshot.quote_time[:10]
        self.assertIn(day, ctrl._price_history)
        self.assertGreaterEqual(ctrl._price_history[day]["samples"], 1)

        second = GoldPulseController(
            self.app, store=self.store, start_feed=False, show_window=False
        )
        try:
            self.assertIn(day, second._price_history)
        finally:
            second._shutdown()

        price_csv = Path(self._tmp.name) / "prices.csv"
        with patch(
            "goldpulse.history_ui.QFileDialog.getSaveFileName",
            return_value=(str(price_csv), ""),
        ), patch.object(ctrl, "_show_info") as show_info:
            self.assertTrue(ctrl._on_export_price_history())
            show_info.assert_called_once()
        self.assertTrue(price_csv.is_file())
        self.assertIn("date,open,high,low,close", price_csv.read_text(encoding="utf-8-sig"))

        alert_csv = Path(self._tmp.name) / "alerts.csv"
        ctrl.settings.alert_history = [
            {
                "time": "2026-12-23 10:00:00",
                "kind": "upper",
                "source": "AU9999 现价",
                "price": 780.0,
                "target": 780.0,
                "muted": False,
            }
        ]
        with patch(
            "goldpulse.history_ui.QFileDialog.getSaveFileName",
            return_value=(str(alert_csv), ""),
        ), patch.object(ctrl, "_show_info") as show_info:
            self.assertTrue(ctrl._on_export_alert_history())
            show_info.assert_called_once()
        self.assertTrue(alert_csv.is_file())
        self.assertIn("2026-12-23 10:00:00", alert_csv.read_text(encoding="utf-8-sig"))

    def test_history_dialog_displays_rows_and_export_buttons(self):
        from goldpulse.dialogs import HistoryDialog

        calls: list[str] = []
        dialog = HistoryDialog(
            None,
            [
                {
                    "date": "2026-12-23",
                    "open": 779.0,
                    "high": 780.0,
                    "low": 778.0,
                    "close": 779.5,
                    "samples": 3,
                    "change_pct": 0.5,
                }
            ],
            "到价提醒示例",
            on_export_prices=lambda: calls.append("prices"),
            on_export_alerts=lambda: calls.append("alerts"),
        )
        self.assertEqual(dialog.price_table.rowCount(), 1)
        self.assertEqual(dialog.price_table.item(0, 0).text(), "2026-12-23")
        self.assertEqual(dialog.trend_chart.point_count, 1)
        self.assertFalse(dialog.trend_chart.grab().isNull())
        self.assertTrue(dialog.export_prices_btn.isEnabled())
        self.assertTrue(dialog.export_alerts_btn.isEnabled())
        dialog.export_prices_btn.click()
        dialog.export_alerts_btn.click()
        self.assertEqual(calls, ["prices", "alerts"])

    def test_ghost_corner_position_stays_flush_after_restart(self):
        ctrl = self.controller
        avail = self.app.primaryScreen().availableGeometry()
        ghost_x = avail.right() - GHOST_W + 1
        ghost_y = avail.bottom() - GHOST_H + 1

        ctrl.settings.display_mode = "minimal"
        ctrl.settings.minimal_alpha = 0.0
        ctrl._apply_display_mode()
        self.app.processEvents()
        window = ctrl.window
        self.assertTrue(window._ghost)
        self.assertEqual((window.width(), window.height()), (GHOST_W, GHOST_H))
        window.move(ghost_x, ghost_y)
        ctrl._on_position_changed(ghost_x, ghost_y)
        self.assertEqual((self.store.load().x, self.store.load().y), (ghost_x, ghost_y))
        self.assertEqual(self.store.load().display_mode, "minimal")
        self.assertEqual(self.store.load().minimal_alpha, 0.0)
        self.assertEqual(self.store.load().background_alpha, 0.82)
        ctrl._shutdown()

        second = GoldPulseController(self.app, store=self.store, start_feed=False, show_window=False)
        try:
            restored = second.window
            self.assertTrue(restored._ghost)
            self.assertEqual((restored.width(), restored.height()), (GHOST_W, GHOST_H))
            self.assertEqual((restored.x(), restored.y()), (ghost_x, ghost_y))
            # 右下角贴边：窗口最后一行/列像素正好落在可用区域边缘。
            self.assertEqual(restored.x() + restored.width() - 1, avail.right())
            self.assertEqual(restored.y() + restored.height() - 1, avail.bottom())
        finally:
            second._shutdown()

    def test_display_modes_and_per_mode_opacity_are_exclusive_and_persist(self):
        ctrl = self.controller
        with patch("goldpulse.app.classify_market_state", return_value="trading"):
            ctrl._on_snapshot(mock_snapshot(779.0))

        def checked_alphas():
            return [value for value, action in ctrl.alpha_actions.items() if action.isChecked()]

        def checked_minimal_alphas():
            return [
                value
                for value, action in ctrl.minimal_alpha_actions.items()
                if action.isChecked()
            ]

        def checked_modes():
            return [
                mode for mode, action in ctrl.display_actions.items() if action.isChecked()
            ]

        self.assertEqual(checked_modes(), ["full"])
        self.assertEqual(checked_alphas(), [0.82])
        self.assertEqual(checked_minimal_alphas(), [0.0])
        self.assertTrue(ctrl.alpha_menu.menuAction().isVisible())
        self.assertFalse(ctrl.minimal_alpha_menu.menuAction().isVisible())
        for target in (0.70, 1.00, 0.92, 0.82, 0.70):
            ctrl.alpha_actions[target].trigger()
            self.app.processEvents()
            self.assertEqual(checked_alphas(), [target], f"alpha={target} 应只有一个勾选")
            self.assertEqual(ctrl.settings.background_alpha, target)
            self.assertEqual(self.store.load().background_alpha, target)
        self.assertEqual(checked_modes(), ["full"])

        # 进入“仅保留数字和折线”：与完整卡片透明度互相独立，默认全透明背景。
        ctrl.display_actions["minimal"].trigger()
        self.app.processEvents()
        card, window = ctrl.window.card, ctrl.window
        self.assertEqual(checked_modes(), ["minimal"])
        self.assertEqual(checked_alphas(), [0.70])
        self.assertEqual(checked_minimal_alphas(), [0.0])
        self.assertFalse(ctrl.alpha_menu.menuAction().isVisible())
        self.assertTrue(ctrl.minimal_alpha_menu.menuAction().isVisible())
        self.assertTrue(card._ghost)
        self.assertTrue(window._ghost)
        self.assertEqual(card._alpha, 0.0)
        self.assertEqual((window.width(), window.height()), (GHOST_W, GHOST_H))
        self.assertTrue(card.header_widget.isHidden())
        self.assertTrue(card.footer_widget.isHidden())
        self.assertTrue(card.price_display._ghost)
        self.assertTrue(card.range_panel._ghost)
        self.assertTrue(card.chart._ghost)
        self.assertEqual(card.price_display.height(), 42)
        self.assertEqual(card.range_panel.height(), 18)
        self.assertEqual(card.chart.height(), 58)
        self.assertEqual((window.width(), window.height()), (GHOST_W, GHOST_H))
        # 精简模式也显示紧凑状态条；折线底边留在状态条上方。
        self.assertTrue(card.market_strip.isVisible())
        self.assertEqual(
            card.chart.geometry().bottom(),
            GHOST_H - 4 - GHOST_STRIP_EXTRA,
        )
        # 切到精简模式后，已有的行情与交易状态不能丢。
        self.assertEqual(card.price_display._price, 779.0)
        self.assertEqual(len(card.chart._points), 5)
        self.assertEqual(ctrl._state, "trading")
        self.assertEqual(ctrl.window.card.chart._state, "trading")
        self.assertEqual(self.store.load().display_mode, "minimal")
        self.assertEqual(self.store.load().background_alpha, 0.70)
        self.assertEqual(self.store.load().minimal_alpha, 0.0)

        # 精简模式下单独调整背景透明度：只改精简背景，布局仍紧凑。
        for target in (0.20, 0.60, 0.40):
            ctrl.minimal_alpha_actions[target].trigger()
            self.app.processEvents()
            self.assertEqual(checked_minimal_alphas(), [target])
            self.assertEqual(ctrl.settings.minimal_alpha, target)
            self.assertEqual(card._alpha, target)
            self.assertTrue(card._ghost and window._ghost)
            self.assertEqual((window.width(), window.height()), (GHOST_W, GHOST_H))
            self.assertTrue(card.header_widget.isHidden())
            self.assertTrue(card.footer_widget.isHidden())
            self.assertEqual(ctrl.settings.background_alpha, 0.70)
            self.assertEqual(checked_alphas(), [0.70])
            self.assertFalse(ctrl.alpha_menu.menuAction().isVisible())
            self.assertTrue(ctrl.minimal_alpha_menu.menuAction().isVisible())
            self.assertFalse(window.grab().isNull())
        self.assertEqual(self.store.load().minimal_alpha, 0.40)

        # 切回完整卡片：恢复完整布局和完整卡片自己的透明度。
        ctrl.display_actions["full"].trigger()
        self.app.processEvents()
        self.assertEqual(checked_modes(), ["full"])
        self.assertFalse(card._ghost)
        self.assertFalse(window._ghost)
        self.assertEqual(checked_alphas(), [0.70])
        self.assertEqual(checked_minimal_alphas(), [0.40])
        self.assertEqual(card._alpha, 0.70)
        self.assertTrue(ctrl.alpha_menu.menuAction().isVisible())
        self.assertFalse(ctrl.minimal_alpha_menu.menuAction().isVisible())
        self.assertEqual((window.width(), window.height()), (WINDOW_W, WINDOW_H))
        self.assertTrue(card.header_widget.isVisible())
        self.assertTrue(card.footer_widget.isVisible())
        self.assertFalse(card.price_display._ghost)
        self.assertFalse(card.range_panel._ghost)
        self.assertFalse(card.chart._ghost)
        self.assertEqual(card.price_display.height(), 64)
        self.assertEqual(card.range_panel.height(), 60)
        self.assertEqual(card.chart.height(), 100)
        self.assertTrue(card.chart.geometry().bottom() < card.footer_widget.geometry().top())
        self.assertEqual(card.price_display._price, 779.0)

        # 两种模式与各自的透明度都会在下次启动时恢复。
        ctrl.display_actions["minimal"].trigger()
        self.app.processEvents()
        ctrl._shutdown()
        second = GoldPulseController(self.app, store=self.store, start_feed=False, show_window=False)
        try:
            self.assertTrue(second.window.card._ghost)
            self.assertEqual((second.window.width(), second.window.height()), (GHOST_W, GHOST_H))
            self.assertEqual(second.settings.background_alpha, 0.70)
            self.assertEqual(second.settings.minimal_alpha, 0.40)
            self.assertEqual(second.window.card._alpha, 0.40)
            self.assertEqual(
                [value for value, action in second.alpha_actions.items() if action.isChecked()],
                [0.70],
            )
            self.assertEqual(
                [
                    value
                    for value, action in second.minimal_alpha_actions.items()
                    if action.isChecked()
                ],
                [0.40],
            )
        finally:
            second._shutdown()

    def test_legacy_zero_background_alpha_loads_as_minimal_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = SettingsStore(Path(tmp))
            store.settings_path.write_text(
                json.dumps(
                    {
                        "background_alpha": 0.0,
                        "refresh_seconds": 10,
                        "auto_check_updates": False,
                    }
                ),
                encoding="utf-8",
            )
            legacy = GoldPulseController(
                self.app, store=store, start_feed=False, show_window=False
            )
            try:
                self.assertEqual(legacy.settings.display_mode, "minimal")
                self.assertEqual(legacy.settings.minimal_alpha, 0.0)
                self.assertEqual(legacy.settings.background_alpha, 0.82)
                self.assertTrue(legacy.window._ghost and legacy.window.card._ghost)
                self.assertEqual(legacy.window.card._alpha, 0.0)
                self.assertEqual(
                    [
                        mode
                        for mode, action in legacy.display_actions.items()
                        if action.isChecked()
                    ],
                    ["minimal"],
                )
                self.assertTrue(legacy.minimal_alpha_menu.menuAction().isVisible())
                self.assertFalse(legacy.alpha_menu.menuAction().isVisible())
            finally:
                legacy._shutdown()

    def test_always_on_top_action_keeps_window_visible(self):
        ctrl = self.controller
        self.assertTrue(bool(ctrl.window.windowFlags() & Qt.WindowType.WindowStaysOnTopHint))
        ctrl.act_top.trigger()
        self.app.processEvents()
        self.assertFalse(ctrl.settings.always_on_top)
        self.assertFalse(bool(ctrl.window.windowFlags() & Qt.WindowType.WindowStaysOnTopHint))
        self.assertTrue(ctrl.window.isVisible())
        ctrl.act_top.trigger()
        self.app.processEvents()
        self.assertTrue(ctrl.settings.always_on_top)
        self.assertTrue(bool(ctrl.window.windowFlags() & Qt.WindowType.WindowStaysOnTopHint))
        self.assertTrue(ctrl.window.isVisible())

    def test_lock_action_and_position_persistence(self):
        ctrl = self.controller
        ctrl.act_lock.trigger()
        self.assertTrue(ctrl.settings.locked)
        self.assertTrue(ctrl.window._locked)
        ctrl._on_position_changed(321, 123)
        loaded = self.store.load()
        self.assertEqual((loaded.x, loaded.y), (321, 123))

    def test_click_through_exstyle_flags(self):
        self.assertEqual(
            click_through_exstyle(0x100, True),
            0x100 | 0x20 | 0x80000,
        )
        self.assertEqual(click_through_exstyle(0x80020, False), 0x80000)

    def test_click_through_requires_tray_and_persists(self):
        ctrl = self.controller
        ctrl.tray = None
        ctrl._sync_menu_checks()
        self.assertFalse(ctrl.act_click_through.isEnabled())
        with patch.object(ctrl, "_notify") as notify, \
                patch("goldpulse.window._set_hwnd_click_through") as helper:
            ctrl.settings.click_through = True
            ctrl.act_click_through.setChecked(True)
            ctrl._on_click_through_triggered(True)
            notify.assert_called_once()
            helper.assert_not_called()
        self.assertFalse(ctrl.settings.click_through)
        self.assertFalse(ctrl.window._click_through)
        self.assertFalse(self.store.load().click_through)

        ctrl.tray = MagicMock()
        ctrl._sync_menu_checks()
        self.assertTrue(ctrl.act_click_through.isEnabled())
        ctrl.settings.click_through_confirmed = True
        with patch("goldpulse.window._set_hwnd_click_through", return_value=True) as helper:
            ctrl.act_click_through.trigger()
            self.assertTrue(ctrl.settings.click_through)
            self.assertTrue(ctrl.window._click_through)
            self.assertTrue(self.store.load().click_through)
            self.assertTrue(ctrl.act_click_through.isChecked())
            self.assertIn("点击穿透", ctrl.act_click_through.text())
            self.assertIn(
                "点击穿透", ctrl.tray.setToolTip.call_args.args[0]
            )
            self.assertTrue(helper.called)
            self.assertEqual(helper.call_args.args[1], True)

            helper.reset_mock()
            ctrl.window.set_always_on_top(False)
            self.app.processEvents()
            self.assertTrue(
                any(call.args[1] is True for call in helper.call_args_list)
            )

            ctrl.act_click_through.trigger()
            self.assertFalse(ctrl.settings.click_through)
            self.assertFalse(ctrl.window._click_through)
            self.assertFalse(self.store.load().click_through)
            self.assertTrue(
                any(call.args[1] is False for call in helper.call_args_list)
            )

    def test_click_through_first_enable_requires_confirmation(self):
        ctrl = self.controller
        ctrl.tray = MagicMock()
        ctrl._sync_menu_checks()
        with patch("goldpulse.window._set_hwnd_click_through", return_value=True), \
                patch(
                    "goldpulse.app.QMessageBox.question",
                    return_value=QMessageBox.StandardButton.No,
                ) as question:
            ctrl.act_click_through.trigger()
            question.assert_called_once()
            self.assertFalse(ctrl.settings.click_through)
            self.assertFalse(ctrl.settings.click_through_confirmed)
            self.assertFalse(ctrl.window._click_through)
            self.assertFalse(ctrl.act_click_through.isChecked())
        with patch("goldpulse.window._set_hwnd_click_through", return_value=True), \
                patch(
                    "goldpulse.app.QMessageBox.question",
                    return_value=QMessageBox.StandardButton.Yes,
                ) as question:
            ctrl.act_click_through.trigger()
            question.assert_called_once()
            self.assertTrue(ctrl.settings.click_through)
            self.assertTrue(ctrl.settings.click_through_confirmed)
            self.assertTrue(ctrl.window._click_through)
            self.assertTrue(self.store.load().click_through_confirmed)
            ctrl.act_click_through.trigger()
        self.assertFalse(ctrl.settings.click_through)

    def test_global_hotkey_callbacks_toggle_click_through_and_window(self):
        ctrl = self.controller
        ctrl.tray = MagicMock()
        ctrl.settings.click_through_confirmed = True
        ctrl._sync_menu_checks()
        with patch("goldpulse.window._set_hwnd_click_through", return_value=True):
            ctrl._on_global_hotkey_click_through()
            self.assertTrue(ctrl.settings.click_through)
            ctrl._on_global_hotkey_click_through()
            self.assertFalse(ctrl.settings.click_through)
        self.assertTrue(ctrl.window.isVisible())
        ctrl._on_global_hotkey_toggle_window()
        self.assertFalse(ctrl.window.isVisible())
        ctrl._on_global_hotkey_toggle_window()
        self.assertTrue(ctrl.window.isVisible())

    def test_notification_falls_back_to_toast_without_tray_or_visible_window(self):
        ctrl = self.controller
        ctrl.hide_window()
        ctrl.tray = None
        with patch("goldpulse.app.show_windows_toast", return_value=True) as toast, \
                patch("goldpulse.app.QMessageBox.warning") as warning:
            ctrl._notify("标题", "内容")
            toast.assert_called_once_with("标题", "内容")
            warning.assert_not_called()
        with patch("goldpulse.app.show_windows_toast", return_value=True) as toast:
            ctrl._show_info("信息", "完成")
        toast.assert_called_once_with("信息", "完成")

    def test_click_through_auto_disabled_at_startup_without_tray(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = SettingsStore(Path(tmp))
            store.save(Settings(click_through=True))
            with patch(
                "goldpulse.app.QSystemTrayIcon.isSystemTrayAvailable",
                return_value=False,
            ):
                controller = GoldPulseController(
                    self.app, store=store, start_feed=False, show_window=False
                )
            try:
                self.assertIsNone(controller.tray)
                self.assertFalse(controller.settings.click_through)
                self.assertFalse(store.load().click_through)
                self.assertFalse(controller.window._click_through)
                self.assertFalse(controller.act_click_through.isEnabled())
            finally:
                controller._shutdown()

    def test_show_hide_pauses_feed_and_cache_survives_restart(self):
        ctrl = self.controller
        with patch("goldpulse.app.classify_market_state", return_value="trading"):
            ctrl._on_snapshot(mock_snapshot(779.0))
        self.assertTrue(self.store.cache_path.exists())
        self.controller.hide_window()
        self.assertFalse(ctrl.window.isVisible())
        self.assertTrue(ctrl.feed._paused)
        ctrl.show_window()
        self.assertTrue(ctrl.window.isVisible())
        self.assertFalse(ctrl.feed._paused)
        # 新控制器从缓存恢复，未拿到新行情前保持“连接中”，不误报“交易中”。
        ctrl._shutdown()
        second = GoldPulseController(self.app, store=self.store, start_feed=False, show_window=False)
        try:
            self.assertEqual(second.window.card.price_display._price, 779.0)
            self.assertEqual(second._state, "loading")
            self.assertEqual(second.window.card.chart._state, "loading")
        finally:
            second._shutdown()

    def test_resize_drag_updates_scale_layout_and_persists(self):
        ctrl = self.controller
        window = ctrl.window
        self.assertEqual(window._ui_scale, 1.0)
        self.assertTrue(window.grip.isVisible())
        window._begin_resize(QPoint(100, 100))
        # dx=50, dy=40：比例增量 = 0.5*(dx/起始宽 + dy/起始高)。
        expected = round(
            1.0 + 0.5 * (50.0 / window._resize_start_width + 40.0 / window._resize_start_height),
            2,
        )
        window._continue_resize(QPoint(150, 140))
        window._finish_resize()
        self.app.processEvents()
        self.assertEqual(window._ui_scale, expected)
        self.assertGreater(window._ui_scale, 1.0)
        self.assertEqual(ctrl.settings.ui_scale, expected)
        self.assertEqual(self.store.load().ui_scale, expected)
        margin = round(14 * expected)
        self.assertEqual(window.card.width(), round(CARD_W * expected))
        self.assertEqual(window.card.height(), round(CARD_H * expected))
        self.assertEqual((window.width(), window.height()), (window.card.width() + 2 * margin, window.card.height() + 2 * margin))
        self.assertEqual(window.card.price_display.height(), round(64 * expected))
        self.assertEqual(window.card.range_panel.height(), round(60 * expected))
        self.assertEqual(window.card.chart.height(), round(100 * expected))
        self.assertGreaterEqual(window.grip.geometry().left(), 0)
        self.assertLessEqual(window.grip.geometry().right(), window.width() - 1)
        self.assertLessEqual(window.grip.geometry().bottom(), window.height() - 1)

        # 精简模式沿用同一缩放比例，并在切回卡片后保持。
        ctrl.display_actions["minimal"].trigger()
        self.app.processEvents()
        self.assertEqual(window.card.width(), round(300 * expected))
        self.assertEqual(window.card.height(), round(GHOST_H * expected))
        self.assertEqual((window.width(), window.height()), (window.card.width(), window.card.height()))
        self.assertEqual(window.card.chart.height(), round(58 * expected))
        self.assertEqual(window.card.price_display.height(), round(42 * expected))
        self.assertTrue(window.grip.isVisible())
        ctrl.display_actions["full"].trigger()
        self.app.processEvents()
        self.assertEqual(window.card.width(), round(CARD_W * expected))
        self.assertEqual(window.card.height(), round(CARD_H * expected))

    def test_resize_clamps_reset_lock_and_restore(self):
        ctrl = self.controller
        window = ctrl.window
        window._begin_resize(QPoint(0, 0))
        window._continue_resize(QPoint(9000, 9000))
        window._finish_resize()
        self.assertEqual(window._ui_scale, MAX_UI_SCALE)
        self.assertEqual(ctrl.settings.ui_scale, MAX_UI_SCALE)
        window._begin_resize(QPoint(0, 0))
        window._continue_resize(QPoint(-9000, -9000))
        window._finish_resize()
        self.assertEqual(window._ui_scale, MIN_UI_SCALE)
        self.assertEqual(ctrl.settings.ui_scale, MIN_UI_SCALE)

        ctrl.act_reset_scale.trigger()
        self.app.processEvents()
        self.assertEqual(window._ui_scale, 1.0)
        self.assertEqual(ctrl.settings.ui_scale, 1.0)
        self.assertEqual((window.width(), window.height()), (WINDOW_W, WINDOW_H))

        window.set_ui_scale(1.25)
        self.app.processEvents()
        self.assertEqual(window._ui_scale, 1.25)
        self.assertEqual(self.store.load().ui_scale, 1.25)

        # 锁定后不能拖动位置，也不能通过手柄缩放；解锁后恢复手柄。
        ctrl.act_lock.trigger()
        self.app.processEvents()
        self.assertTrue(window._locked)
        self.assertFalse(window.grip.isVisible())
        window._begin_resize(QPoint(0, 0))
        self.assertFalse(window._resizing)
        ctrl.act_lock.trigger()
        self.app.processEvents()
        self.assertFalse(window._locked)
        self.assertTrue(window.grip.isVisible())

        ctrl._shutdown()
        second = GoldPulseController(self.app, store=self.store, start_feed=False, show_window=False)
        try:
            self.assertEqual(second.window._ui_scale, 1.25)
            self.assertEqual(second.window.card.width(), round(CARD_W * 1.25))
            self.assertEqual(second.window.width(), second.window.card.width() + 2 * round(14 * 1.25))
        finally:
            second._shutdown()


if __name__ == "__main__":
    unittest.main(verbosity=2)
