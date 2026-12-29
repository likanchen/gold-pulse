from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from goldpulse.market import (  # noqa: E402
    BEIJING_TZ,
    DAY_START_SLOT,
    EASTMONEY_COOLDOWN_SECONDS,
    EASTMONEY_SOURCE,
    KLINE_COOLDOWN_SECONDS,
    KLINE_SOURCE,
    LAST_SLOT,
    MarketDataError,
    PRIMARY_SOURCE,
    SGE_ONLY_SOURCE,
    SINA_ONLY_SOURCE,
    Snapshot,
    MarketFeed,
    _combine_sina_sge,
    build_snapshot_from_kline,
    build_snapshot,
    classify_market_state,
    market_session_open,
    parse_quote,
    parse_sge_quotations,
    parse_sina_gds_quote,
    parse_trends,
    reset_market_state,
    session_slot,
    fetch_snapshot,
)
import goldpulse.market as market_module  # noqa: E402
from goldpulse import MAX_UI_SCALE, MIN_UI_SCALE  # noqa: E402
from goldpulse.settings import Settings, SettingsStore  # noqa: E402
from goldpulse.trading_calendar import (  # noqa: E402
    CALENDAR_EARLIEST,
    CALENDAR_LATEST,
    calendar_covers,
    calendar_status,
    is_no_night_session,
    is_trading_holiday,
    parse_calendar_payload,
    parse_calendar_text,
    reload_calendar,
    trading_holiday_name,
)


def make_quote(**overrides):
    data = {
        "f43": 77900,
        "f44": 79300,
        "f45": 77800,
        "f46": 78749,
        "f57": "AU9999",
        "f58": "黄金9999",
        "f60": 78958,
        "f86": 1797914469,
    }
    data.update(overrides)
    return {"rc": 0, "data": data}


def make_trends(lines):
    return {"rc": 0, "data": {"trends": lines}}


def make_kline(lines, pre_k_price=789.58, name="黄金9999"):
    return {
        "rc": 0,
        "data": {
            "code": "AU9999",
            "market": 118,
            "name": name,
            "decimal": 2,
            "preKPrice": pre_k_price,
            "klines": lines,
        },
    }


KLINE_LINES = [
    # 上一交易日的尾部（应被交易日分组丢弃）
    "2026-12-21 15:29,790.00,790.50,791.00,789.00,10,100.00,0.00",
    "2026-12-21 15:30,790.50,791.00,791.50,790.00,10,100.00,0.00",
    # 当前交易日：夜盘 20:01 开始
    "2026-12-21 20:01,789.58,789.00,790.00,788.50,0,0.00,0.00",
    "2026-12-21 21:12,789.00,793.00,793.50,788.90,5,50.00,0.00",
    "2026-12-22 02:30,789.00,788.50,789.20,788.00,2,20.00,0.00",
    "2026-12-22 09:01,787.00,785.00,787.50,784.50,20,200.00,0.00",
    "2026-12-22 12:00,785.00,778.20,785.00,777.81,30,300.00,0.00",
    "2026-12-22 12:53,778.20,779.00,779.30,778.10,40,400.00,0.00",
]

SINA_TEXT = (
    'var hq_str_gds_AU9999="779.00,0,778.95,779.00,793.00,777.81,'
    '13:50:28,789.58,787.49,697896,1.00,4.00,2026-12-22,沪金99";'
)


def make_sge_payload():
    return {
        "times": [
            "20:00", "20:01", "23:59", "00:00", "02:30",
            "09:00", "09:01", "13:48", "13:49", "15:30",
        ],
        "data": [
            "789.58", "789.10", "786.00", "786.00", "786.02",
            "780.00", "780.50", "779.02", "775.81", "775.81",
        ],
        "min": 777,
        "max": 793,
        "heyue": "Au99.99",
        "now": "13:48",
        "delaystr": "2026年12月22日 13:47:57",
    }


class SessionSlotTests(unittest.TestCase):
    def test_key_session_slots(self):
        self.assertEqual(session_slot("2026-12-21 20:00"), 0)
        self.assertEqual(session_slot("2026-12-21 23:59"), 239)
        self.assertEqual(session_slot("2026-12-22 00:00"), 240)
        self.assertEqual(session_slot("2026-12-22 02:30"), 390)
        self.assertEqual(session_slot("2026-12-22 09:00"), DAY_START_SLOT)
        self.assertEqual(session_slot("2026-12-22 09:01"), DAY_START_SLOT)
        self.assertEqual(session_slot("2026-12-22 15:30"), LAST_SLOT)
        self.assertEqual(session_slot("2026-12-22 15:31"), None)
        self.assertEqual(session_slot("2026-12-22 02:31"), None)
        self.assertEqual(session_slot("2026-12-22 08:59"), None)
        self.assertEqual(session_slot("2026-12-22 19:59"), None)
        self.assertEqual(session_slot("2026-12-22 12:00"), 390 + 180)
        self.assertIsNone(session_slot("bad"))

    def test_slots_are_strictly_increasing_for_trading_times(self):
        sequence = [
            "2026-12-21 20:00",
            "2026-12-21 23:59",
            "2026-12-22 00:00",
            "2026-12-22 02:30",
            "2026-12-22 09:01",
            "2026-12-22 12:00",
            "2026-12-22 15:30",
        ]
        slots = [session_slot(x) for x in sequence]
        self.assertEqual(slots, sorted(set(slots)))


class MarketClockTests(unittest.TestCase):
    def dt(self, text):
        return datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=BEIJING_TZ)

    def test_session_boundaries(self):
        self.assertTrue(market_session_open(self.dt("2026-12-22 09:00")))   # 周二日盘
        self.assertTrue(market_session_open(self.dt("2026-12-22 15:30")))
        self.assertFalse(market_session_open(self.dt("2026-12-22 15:31")))
        self.assertFalse(market_session_open(self.dt("2026-12-22 19:59")))
        self.assertTrue(market_session_open(self.dt("2026-12-22 20:00")))
        self.assertTrue(market_session_open(self.dt("2026-12-23 02:30")))
        self.assertFalse(market_session_open(self.dt("2026-12-23 02:31")))
        self.assertTrue(market_session_open(self.dt("2026-12-26 01:00")))   # 周六凌晨 = 周五夜盘
        self.assertFalse(market_session_open(self.dt("2026-12-26 09:00")))  # 周六日盘休市
        self.assertFalse(market_session_open(self.dt("2026-12-27 20:00")))  # 周日夜盘休市
        self.assertFalse(market_session_open(self.dt("2026-12-28 01:00")))  # 周一凌晨休市
        self.assertTrue(market_session_open(self.dt("2026-12-25 20:00")))   # 周五夜盘开市

    def test_holiday_calendar_and_no_night_eves(self):
        self.assertTrue(is_trading_holiday(date(2026, 2, 17)))
        self.assertEqual(trading_holiday_name(date(2026, 2, 17)), "2026 春节")
        self.assertFalse(is_trading_holiday(date(2026, 12, 22)))
        self.assertTrue(is_trading_holiday(date(2027, 10, 7)))
        self.assertEqual(CALENDAR_EARLIEST, date(2026, 1, 1))
        self.assertEqual(CALENDAR_LATEST, date(2027, 12, 31))

        # 春节休市期间全部休市，节前周五晚上无夜市，节后周二 9:00 才开市。
        self.assertTrue(market_session_open(self.dt("2026-02-13 15:30")))
        self.assertFalse(market_session_open(self.dt("2026-02-13 20:00")))
        self.assertFalse(market_session_open(self.dt("2026-02-14 01:00")))  # 节前无夜盘的延续
        self.assertFalse(market_session_open(self.dt("2026-02-17 10:00")))
        self.assertEqual(
            classify_market_state("2026-02-13 15:30", self.dt("2026-02-17 10:00")),
            "closed",
        )
        self.assertFalse(market_session_open(self.dt("2026-02-23 20:00")))
        self.assertFalse(market_session_open(self.dt("2026-02-24 01:00")))
        self.assertTrue(market_session_open(self.dt("2026-02-24 09:00")))

        # 2026-12-31 晚上无夜市，2027 元旦后周一开市。
        self.assertTrue(market_session_open(self.dt("2026-12-31 15:30")))
        self.assertFalse(market_session_open(self.dt("2026-12-31 20:30")))
        self.assertFalse(market_session_open(self.dt("2027-01-01 10:00")))
        self.assertTrue(market_session_open(self.dt("2027-01-04 09:00")))

        # 2027 端午单日休市，节前晚上无夜市。
        self.assertFalse(market_session_open(self.dt("2027-06-08 20:30")))
        self.assertFalse(market_session_open(self.dt("2027-06-09 10:00")))
        self.assertTrue(market_session_open(self.dt("2027-06-10 09:00")))
        # 调休上班的周末对上金所仍是周末休市。
        self.assertFalse(market_session_open(self.dt("2026-02-28 10:00")))
        self.assertFalse(market_session_open(self.dt("2026-10-10 10:00")))

    def test_calendar_json_validation_status_and_override(self):
        payload = {
            "schema": 1,
            "source": "测试日历",
            "updated_at": "2026-01-01",
            "coverage": ["2026-01-01", "2026-01-02"],
            "holidays": {"2026-01-01": "测试元旦"},
            "no_night_session": ["2025-12-31"],
        }
        parsed = parse_calendar_payload(payload)
        self.assertEqual(parsed["earliest"], date(2026, 1, 1))
        self.assertEqual(parsed["latest"], date(2026, 1, 2))
        self.assertEqual(parsed["holidays"], {date(2026, 1, 1): "测试元旦"})
        self.assertIn(date(2025, 12, 31), parsed["no_night"])
        for bad in (
            [],
            {**payload, "schema": 2},
            {**payload, "coverage": ["2026-01-02", "2026-01-01"]},
            {**payload, "coverage": ["bad", "2026-01-02"]},
            {**payload, "coverage": ["2026-01-01"]},
            {**payload, "holidays": {}},
            {**payload, "holidays": {"not-date": "x"}},
            {**payload, "holidays": {"2026-01-01": ""}},
            {**payload, "no_night_session": ["bad"]},
            {**payload, "source": ""},
        ):
            with self.assertRaises(ValueError):
                parse_calendar_payload(bad)
        with self.assertRaises(ValueError):
            parse_calendar_text("{not json")
        parsed_from_text = parse_calendar_text(json.dumps(payload, ensure_ascii=False))
        self.assertEqual(parsed_from_text["source"], "测试日历")

        reload_calendar()  # 恢复内置日历
        self.assertFalse(calendar_status()["user_override"])
        self.assertEqual(calendar_status()["latest"], date(2027, 12, 31))
        self.assertFalse(calendar_status(today=date(2027, 12, 31))["expired"])
        self.assertTrue(calendar_status(today=date(2028, 1, 1))["expired"])
        self.assertTrue(calendar_covers(date(2027, 12, 31)))
        self.assertFalse(calendar_covers(date(2028, 1, 1)))
        self.assertTrue(is_no_night_session(date(2026, 12, 31)))

    def test_classify_trading_closed_and_waiting(self):
        now = self.dt("2026-12-22 12:53")
        self.assertEqual(classify_market_state("2026-12-22 12:53", now), "trading")
        self.assertEqual(classify_market_state("2026-12-21 15:30", now), "closed")
        # 交易时钟内但行情长时间不更新，按节假日休市处理。
        self.assertEqual(classify_market_state("2026-12-21 15:30", now), "closed")
        # 开盘前两分钟尚无新行情 → 等待开盘
        self.assertEqual(
            classify_market_state("2026-12-22 02:30", self.dt("2026-12-22 09:02")),
            "waiting",
        )
        # 收盘后：
        self.assertEqual(
            classify_market_state("2026-12-22 15:30", self.dt("2026-12-22 15:31")),
            "closed",
        )


class ParseTests(unittest.TestCase):
    def test_parse_quote_scales_cents_to_yuan(self):
        q = parse_quote(make_quote())
        self.assertEqual(q["code"], "AU9999")
        self.assertEqual(q["price"], 779.00)
        self.assertEqual(q["high"], 793.00)
        self.assertEqual(q["low"], 778.00)
        self.assertEqual(q["prev_close"], 789.58)
        self.assertEqual(q["open"], 787.49)

    def test_parse_quote_rejects_wrong_symbol(self):
        with self.assertRaises(MarketDataError):
            parse_quote(make_quote(f57="AU(T+D)"))

    def test_parse_quote_rejects_missing_price(self):
        with self.assertRaises(MarketDataError):
            parse_quote(make_quote(f43="-"))

    def test_parse_trends_maps_session_and_keeps_latest_duplicate(self):
        payload = make_trends(
            [
                "2026-12-21 20:00,789.58",
                "2026-12-21 20:00,789.60",
                "2026-12-21 20:01,789.10",
                "2026-12-22 02:30,788.00",
                "2026-12-22 08:00,999.00",  # 非交易时段丢弃
                "2026-12-22 09:01,787.50",
                "2026-12-22 09:02,788.20",
                "2026-12-22 15:30,790.00",
            ]
        )
        points = parse_trends(payload)
        self.assertEqual([p[0] for p in points], [0, 1, 390, 391, 392, 780])
        self.assertEqual(points[0][1], 789.60)
        self.assertEqual(points[-1][1], 790.00)
        self.assertNotIn(999.0, [p[1] for p in points])

    def test_parse_trends_rollover_keeps_new_session(self):
        payload = make_trends(
            [
                "2026-12-22 14:59,790.00",
                "2026-12-22 15:30,791.00",
                "2026-12-22 20:00,792.00",
                "2026-12-22 20:01,792.50",
            ]
        )
        points = parse_trends(payload)
        self.assertEqual([p[0] for p in points], [0, 1])
        self.assertEqual(points[-1][1], 792.50)

    def test_build_snapshot_combines_quote_and_trends(self):
        trends = make_trends(
            [
                "2026-12-21 20:00,789.58",
                "2026-12-21 21:12,793.00",
                "2026-12-22 02:30,788.00",
                "2026-12-22 09:01,785.00",
                "2026-12-22 12:00,778.00",
                "2026-12-22 12:53,779.00",
            ]
        )
        snap = build_snapshot(make_quote(), trends)
        self.assertAlmostEqual(snap.price, 779.00)
        self.assertAlmostEqual(snap.prev_close, 789.58)
        self.assertAlmostEqual(snap.high, 793.00)
        self.assertAlmostEqual(snap.low, 778.00)
        self.assertAlmostEqual(snap.change, -10.58)
        self.assertAlmostEqual(snap.change_pct, -1.33996, places=4)
        self.assertEqual(snap.quote_time, "2026-12-22 12:53")
        self.assertEqual(len(snap.points), 6)
        self.assertEqual(snap.source, EASTMONEY_SOURCE)

    def test_build_snapshot_uses_trends_when_quote_extremes_missing(self):
        quote = make_quote(f44="-", f45=0)
        trends = make_trends(
            [
                "2026-12-22 09:01,785.00",
                "2026-12-22 10:00,800.00",
                "2026-12-22 11:00,770.00",
                "2026-12-22 12:00,779.00",
            ]
        )
        snap = build_snapshot(quote, trends)
        self.assertEqual(snap.high, 800.00)
        self.assertEqual(snap.low, 770.00)

    def test_build_snapshot_without_trends_still_works(self):
        snap = build_snapshot(make_quote(), None)
        self.assertEqual(snap.price, 779.00)
        self.assertEqual(snap.points, [])
        self.assertEqual(snap.high, 793.00)
        self.assertRegex(snap.quote_time, r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$")

    def test_snapshot_roundtrip(self):
        snap = Snapshot(
            price=779.0,
            prev_close=789.58,
            open=787.49,
            high=793.0,
            low=778.0,
            change=-10.58,
            change_pct=-1.34,
            quote_time="2026-12-22 12:53",
            fetched_at=123456.0,
            points=[(0, 789.58, "2026-12-21 20:00"), (1, 789.1, "2026-12-21 20:01")],
        )
        restored = Snapshot.from_dict(json.loads(json.dumps(snap.to_dict())))
        self.assertEqual(restored.price, snap.price)
        self.assertEqual(restored.high, snap.high)
        self.assertEqual(restored.points, snap.points)
        self.assertEqual(restored.quote_time, snap.quote_time)

    def test_build_snapshot_from_kline_uses_latest_trading_day(self):
        snap = build_snapshot_from_kline(make_kline(KLINE_LINES), fetched_at=1.0)
        self.assertEqual(snap.source, KLINE_SOURCE)
        self.assertAlmostEqual(snap.price, 779.00)
        self.assertAlmostEqual(snap.prev_close, 789.58)
        self.assertAlmostEqual(snap.open, 789.58)
        # 最高/最低取 K 线柱内的极值，而不是仅取收盘价。
        self.assertAlmostEqual(snap.high, 793.50)
        self.assertAlmostEqual(snap.low, 777.81)
        self.assertAlmostEqual(snap.change, -10.58)
        self.assertEqual(snap.quote_time, "2026-12-22 12:53")
        self.assertEqual([p[0] for p in snap.points], [1, 72, 390, 391, 570, 623])
        self.assertEqual(snap.points[-1][1], 779.00)

    def test_kline_prev_close_falls_back_to_previous_group(self):
        snap = build_snapshot_from_kline(make_kline(KLINE_LINES, pre_k_price=None), fetched_at=1.0)
        self.assertAlmostEqual(snap.prev_close, 791.00)

    def test_kline_rejects_bad_payload(self):
        for payload in (
            {"data": {"code": "AU9999", "klines": []}},
            {"data": {"code": "AU9999", "klines": ["bad"]}},
            {"data": {"code": "AU(T+D)", "klines": KLINE_LINES}},
            {"data": None},
        ):
            with self.assertRaises(MarketDataError):
                build_snapshot_from_kline(payload)

    def test_parse_sina_gds_quote(self):
        quote = parse_sina_gds_quote(SINA_TEXT)
        self.assertEqual(quote["price"], 779.00)
        self.assertEqual(quote["high"], 793.00)
        self.assertEqual(quote["low"], 777.81)
        self.assertEqual(quote["prev_close"], 789.58)
        self.assertEqual(quote["open"], 787.49)
        self.assertEqual(quote["quote_time"], "2026-12-22 13:50")
        with self.assertRaises(MarketDataError):
            parse_sina_gds_quote('var hq_str_gds_AU9999="";')

    def test_parse_sge_quotations_truncates_at_now(self):
        series = parse_sge_quotations(make_sge_payload())
        self.assertEqual(series["price"], 779.02)
        self.assertEqual(series["prev_close"], 789.58)
        self.assertEqual(series["high"], 793.0)
        self.assertEqual(series["low"], 777.0)
        self.assertEqual(series["quote_time"], "2026-12-22 13:48")
        # now 之后的占位值（775.81）不能进入折线；09:00 与 09:01 合并到同一槽位。
        self.assertEqual([p[0] for p in series["points"]], [0, 1, 239, 240, 390, 391, 678])
        self.assertEqual(series["points"][-1][1], 779.02)
        self.assertEqual(series["points"][-1][2], "2026-12-22 13:48")
        self.assertNotIn(775.81, [p[1] for p in series["points"]])

    def test_parse_sge_quotations_night_session_dates(self):
        payload = {
            "times": ["20:00", "20:01", "20:02"],
            "data": ["789.50", "790.00", "999.00"],
            "min": 789,
            "max": 790,
            "heyue": "Au99.99",
            "now": "20:01",
            "delaystr": "2026年12月21日 20:01:30",
        }
        series = parse_sge_quotations(payload)
        self.assertEqual(series["quote_time"], "2026-12-21 20:01")
        self.assertEqual([p[2] for p in series["points"]], ["2026-12-21 20:00", "2026-12-21 20:01"])
        self.assertEqual(series["price"], 790.0)

    def test_parse_sge_quotations_truncates_future_points_outside_sessions(self):
        payload = make_sge_payload()
        payload["now"] = "08:50"
        payload["delaystr"] = "2026年12月22日 08:50:00"
        series = parse_sge_quotations(payload)
        self.assertEqual(
            [point[2] for point in series["points"]],
            [
                "2026-12-21 20:00",
                "2026-12-21 20:01",
                "2026-12-21 23:59",
                "2026-12-22 00:00",
                "2026-12-22 02:30",
            ],
        )
        payload["now"] = "02:31"
        payload["delaystr"] = "2026年12月22日 02:31:00"
        series = parse_sge_quotations(payload)
        self.assertEqual(series["points"][-1][2], "2026-12-22 02:30")
        self.assertNotIn(775.81, [point[1] for point in series["points"]])
        payload["now"] = "15:40"
        payload["delaystr"] = "2026年12月22日 15:40:00"
        series = parse_sge_quotations(payload)
        self.assertEqual(series["points"][-1][2], "2026-12-22 15:30")
        self.assertEqual(series["price"], 775.81)

    def test_parse_sge_quotations_rejects_wrong_contract_or_empty(self):
        bad = make_sge_payload()
        bad["heyue"] = "Au(T+D)"
        with self.assertRaises(MarketDataError):
            parse_sge_quotations(bad)
        with self.assertRaises(MarketDataError):
            parse_sge_quotations({"times": [], "data": []})

    def test_combine_sina_sge_appends_live_point_and_marks_source(self):
        sina = parse_sina_gds_quote(SINA_TEXT)
        sge = parse_sge_quotations(make_sge_payload())
        snap = _combine_sina_sge(sina, sge)
        self.assertEqual(snap.source, PRIMARY_SOURCE)
        self.assertAlmostEqual(snap.price, 779.00)
        # 最高/最低以新浪成交快照为准，不采用上金所官网可能被取整的 777。
        self.assertAlmostEqual(snap.low, 777.81)
        self.assertEqual(snap.quote_time, "2026-12-22 13:50")
        self.assertEqual(snap.points[-1][0], session_slot("2026-12-22 13:50"))
        self.assertEqual(snap.points[-1][1], 779.00)
        self.assertEqual(len(snap.points), 8)
        # 上金所与新浪的交易日历/日期组合正确
        self.assertEqual(snap.points[-2][2], "2026-12-22 13:48")

    def test_combine_sources_without_series_or_sina(self):
        sina = parse_sina_gds_quote(SINA_TEXT)
        only_sina = _combine_sina_sge(sina, None)
        self.assertEqual(only_sina.source, SINA_ONLY_SOURCE)
        self.assertEqual(only_sina.points, [])
        only_sge = _combine_sina_sge(None, parse_sge_quotations(make_sge_payload()))
        self.assertEqual(only_sge.source, SGE_ONLY_SOURCE)
        self.assertEqual(only_sge.price, 779.02)
        self.assertEqual(len(only_sge.points), 7)


class SettingsTests(unittest.TestCase):
    def test_sanitize_invalid_values(self):
        s = Settings.from_dict(
            {
                "x": "abc",
                "y": 10,
                "always_on_top": "yes",
                "locked": True,
                "click_through": True,
                "background_alpha": 0.77,
                "refresh_seconds": 17,
                "autostart": 1,
            }
        )
        self.assertIsNone(s.x)
        self.assertIsNone(s.y)
        self.assertTrue(s.always_on_top)
        self.assertTrue(s.locked)
        self.assertTrue(s.click_through)
        self.assertAlmostEqual(s.background_alpha, 0.77)
        self.assertIn(s.refresh_seconds, (10, 15, 30, 60))
        self.assertFalse(s.autostart)

    def test_old_fast_intervals_are_migrated_to_minimum(self):
        self.assertEqual(Settings.from_dict({"refresh_seconds": 5}).refresh_seconds, 10)
        self.assertEqual(Settings.from_dict({"refresh_seconds": 3}).refresh_seconds, 10)
        self.assertEqual(Settings.from_dict({"refresh_seconds": 30}).refresh_seconds, 30)
        self.assertEqual(Settings.from_dict({"refresh_seconds": 600}).refresh_seconds, 60)

    def test_ui_scale_is_sanitized_and_roundtrips(self):
        self.assertEqual(Settings.from_dict({"ui_scale": 9}).ui_scale, MAX_UI_SCALE)
        self.assertEqual(Settings.from_dict({"ui_scale": 0.1}).ui_scale, MIN_UI_SCALE)
        self.assertEqual(Settings.from_dict({"ui_scale": "bad"}).ui_scale, 1.0)
        self.assertEqual(Settings.from_dict({}).ui_scale, 1.0)
        self.assertEqual(Settings.from_dict({"ui_scale": 1.255}).ui_scale, 1.25)

    def test_reference_product_is_sanitized_and_roundtrips(self):
        self.assertEqual(Settings.from_dict({}).reference_product, "generic")
        self.assertEqual(Settings.from_dict({"reference_product": "icbc"}).reference_product, "icbc")
        self.assertEqual(Settings.from_dict({"reference_product": "czb"}).reference_product, "czb")
        self.assertEqual(Settings.from_dict({"reference_product": "unknown"}).reference_product, "generic")
        self.assertEqual(Settings.from_dict({"reference_product": 123}).reference_product, "generic")
        with tempfile.TemporaryDirectory() as tmp:
            store = SettingsStore(Path(tmp))
            settings = Settings(reference_product="czb")
            self.assertTrue(store.save(settings))
            self.assertEqual(store.load().reference_product, "czb")

    def test_price_alert_settings_sanitized_and_roundtrip(self):
        self.assertIsNone(Settings.from_dict({}).alert_upper)
        self.assertIsNone(Settings.from_dict({}).alert_lower)
        self.assertIsNone(Settings.from_dict({}).alert_percent)
        legacy = Settings.from_dict({"alert_price": 781.236, "alert_direction": "below"})
        self.assertEqual(legacy.alert_lower, 781.24)
        self.assertIsNone(legacy.alert_upper)
        legacy_up = Settings.from_dict({"alert_price": 780, "alert_direction": "sideways"})
        self.assertEqual(legacy_up.alert_upper, 780.0)
        self.assertIsNone(legacy_up.alert_lower)
        for bad in (0, -1, "x", True, float("nan"), float("inf"), 100001):
            self.assertIsNone(Settings.from_dict({"alert_upper": bad}).alert_upper)
        self.assertEqual(
            Settings.from_dict({"alert_upper": 781.236, "alert_lower": 778.444}),
            Settings(
                alert_upper=781.24, alert_lower=778.44
            ),
        )
        bad_percent = Settings.from_dict(
            {"alert_percent": 2.5, "alert_percent_baseline": 780.0}
        )
        self.assertEqual(bad_percent.alert_percent, 2.5)
        self.assertEqual(bad_percent.alert_percent_baseline, 780.0)
        self.assertIsNone(Settings.from_dict({"alert_percent": 2.5}).alert_percent)
        self.assertIsNone(Settings.from_dict({"alert_percent": 0}).alert_percent)
        self.assertIsNone(Settings.from_dict({"alert_percent": 100}).alert_percent)
        flags = Settings.from_dict(
            {
                "alert_repeat": True,
                "alert_muted": True,
                "alert_paused": True,
                "alert_upper_latched": True,
                "alert_lower_latched": True,
                "alert_upper": 781.0,
                "alert_lower": 778.0,
            }
        )
        self.assertTrue(flags.alert_repeat and flags.alert_muted and flags.alert_paused)
        self.assertTrue(flags.alert_upper_latched and flags.alert_lower_latched)
        self.assertFalse(
            Settings.from_dict({"alert_upper_latched": True}).alert_upper_latched
        )
        params = Settings.from_dict(
            {
                "reference_params": {
                    "icbc": {"spread": 9.0, "bias": -1.5, "band": 6.5, "junk": 1},
                    "unknown": {"spread": 9.0},
                    "czb": {"spread": "bad"},
                }
            }
        ).reference_params
        self.assertEqual(params, {"icbc": {"spread": 9.0, "bias": -1.5, "band": 6.5}})
        hist = Settings.from_dict(
            {
                "alert_history": [
                    {
                        "time": "2026-12-23 14:00:00",
                        "kind": "upper",
                        "price": 782.0,
                        "target": 781.0,
                        "source": "AU9999 现价",
                        "muted": True,
                        "junk": "ignored",
                    },
                    {"kind": ""},
                    "bad",
                ]
            }
        ).alert_history
        self.assertEqual(len(hist), 1)
        self.assertEqual(hist[0]["kind"], "upper")
        self.assertTrue(hist[0]["muted"])
        self.assertNotIn("junk", hist[0])
        with tempfile.TemporaryDirectory() as tmp:
            store = SettingsStore(Path(tmp))
            settings = Settings(
                alert_upper=781.0,
                alert_lower=778.0,
                alert_percent=1.5,
                alert_percent_baseline=779.0,
                alert_repeat=True,
                reference_params={"icbc": {"spread": 6.0}},
                alert_history=[{"kind": "upper", "price": 782.0, "time": "t"}],
            )
            self.assertTrue(store.save(settings))
            loaded = store.load()
            self.assertEqual((loaded.alert_upper, loaded.alert_lower), (781.0, 778.0))
            self.assertEqual(loaded.alert_percent, 1.5)
            self.assertEqual(loaded.alert_percent_baseline, 779.0)
            self.assertTrue(loaded.alert_repeat)
            self.assertEqual(loaded.reference_params, {"icbc": {"spread": 6.0}})
            self.assertEqual(loaded.alert_history[0]["kind"], "upper")

    def test_auto_check_updates_default_and_roundtrip(self):
        self.assertTrue(Settings.from_dict({}).auto_check_updates)
        self.assertFalse(
            Settings.from_dict({"auto_check_updates": False}).auto_check_updates
        )
        self.assertTrue(
            Settings.from_dict({"auto_check_updates": "no"}).auto_check_updates
        )
        with tempfile.TemporaryDirectory() as tmp:
            store = SettingsStore(Path(tmp))
            self.assertTrue(store.save(Settings(auto_check_updates=False)))
            self.assertFalse(store.load().auto_check_updates)

    def test_display_mode_and_minimal_alpha_sanitized_and_migrated(self):
        defaults = Settings.from_dict({})
        self.assertEqual(defaults.display_mode, "full")
        self.assertEqual(defaults.background_alpha, 0.82)
        self.assertEqual(defaults.minimal_alpha, 0.0)

        # 旧版用 background_alpha=0.0 表示“全透明 · 仅保留数字和折线”，迁移为精简模式。
        legacy = Settings.from_dict({"background_alpha": 0.0})
        self.assertEqual(legacy.display_mode, "minimal")
        self.assertEqual(legacy.minimal_alpha, 0.0)
        self.assertEqual(legacy.background_alpha, 0.82)

        explicit = Settings.from_dict(
            {
                "display_mode": "minimal",
                "minimal_alpha": 0.43,
                "background_alpha": 0.92,
            }
        )
        self.assertEqual(explicit.display_mode, "minimal")
        self.assertEqual(explicit.minimal_alpha, 0.43)
        self.assertEqual(explicit.background_alpha, 0.92)

        full_zero = Settings.from_dict(
            {"display_mode": "full", "background_alpha": 0.0, "minimal_alpha": 0.6}
        )
        self.assertEqual(full_zero.display_mode, "full")
        self.assertEqual(full_zero.background_alpha, 0.82)
        self.assertEqual(full_zero.minimal_alpha, 0.6)

        for bad in ("weird", 123, None):
            inferred = Settings.from_dict(
                {"display_mode": bad, "background_alpha": 0.0}
            )
            self.assertEqual(inferred.display_mode, "minimal")
        for bad in (None, "x", True, float("nan"), float("inf"), -1, 5):
            clamped = Settings.from_dict({"minimal_alpha": bad})
            self.assertIn(clamped.minimal_alpha, (0.0, 0.2, 0.4, 0.6))

        with tempfile.TemporaryDirectory() as tmp:
            store = SettingsStore(Path(tmp))
            settings = Settings(
                display_mode="minimal",
                background_alpha=0.92,
                minimal_alpha=0.4,
            )
            self.assertTrue(store.save(settings))
            loaded = store.load()
            self.assertEqual(loaded.display_mode, "minimal")
            self.assertEqual(loaded.background_alpha, 0.92)
            self.assertEqual(loaded.minimal_alpha, 0.4)


class FeedAndFallbackTests(unittest.TestCase):
    def setUp(self):
        self._saved_state = (
            market_module._eastmoney_blocked_until,
            market_module._kline_blocked_until,
            market_module._sge_cache,
        )
        reset_market_state()

    def tearDown(self):
        (
            market_module._eastmoney_blocked_until,
            market_module._kline_blocked_until,
            market_module._sge_cache,
        ) = self._saved_state

    def test_primary_sge_sina_is_used_without_touching_eastmoney(self):
        primary_snap = build_snapshot(make_quote(), make_trends(["2026-12-22 12:53,779.00"]))
        primary_snap.source = PRIMARY_SOURCE
        with patch.object(market_module, "_fetch_sge_sina_snapshot", return_value=primary_snap) as primary_src, \
                patch.object(market_module, "_fetch_eastmoney_snapshot", side_effect=AssertionError("must not call")) as em, \
                patch.object(market_module, "_fetch_kline_snapshot", side_effect=AssertionError("must not call")) as kline:
            result = fetch_snapshot()
        self.assertEqual(result.source, PRIMARY_SOURCE)
        self.assertEqual(result.price, 779.00)
        self.assertEqual((primary_src.call_count, em.call_count, kline.call_count), (1, 0, 0))

    def test_incomplete_primary_uses_eastmoney_backup_and_cools_down(self):
        sina_only = _combine_sina_sge(parse_sina_gds_quote(SINA_TEXT), None)
        eastmoney_snap = build_snapshot(make_quote(f43=77920), make_trends(["2026-12-22 12:53,779.20"]))
        eastmoney_snap.source = EASTMONEY_SOURCE
        kline_snap = build_snapshot_from_kline(make_kline(KLINE_LINES), fetched_at=1.0)
        clock = {"t": 100.0}
        # 主源缺分时 → 备用一（东财实时）失败进入冷却 → 备用二（分钟线）补上。
        with patch.object(market_module, "_fetch_sge_sina_snapshot", return_value=sina_only) as primary_src, \
                patch.object(market_module, "_fetch_eastmoney_snapshot", side_effect=MarketDataError("blocked")) as em, \
                patch.object(market_module, "_fetch_kline_snapshot", return_value=kline_snap) as kline, \
                patch.object(market_module.time, "monotonic", side_effect=lambda: clock["t"]):
            first = fetch_snapshot()
        self.assertEqual(first.source, KLINE_SOURCE)
        self.assertEqual((primary_src.call_count, em.call_count, kline.call_count), (1, 1, 1))
        self.assertEqual(market_module._eastmoney_blocked_until, 100.0 + EASTMONEY_COOLDOWN_SECONDS)

        # 冷却期内再次缺分时：不再请求东财实时，但仍可用分钟线（成功不设冷却）。
        clock["t"] = 105.0
        with patch.object(market_module, "_fetch_sge_sina_snapshot", return_value=sina_only), \
                patch.object(market_module, "_fetch_eastmoney_snapshot") as em2, \
                patch.object(market_module, "_fetch_kline_snapshot", return_value=kline_snap) as kline2, \
                patch.object(market_module.time, "monotonic", side_effect=lambda: clock["t"]):
            second = fetch_snapshot()
        self.assertEqual(second.source, KLINE_SOURCE)
        self.assertEqual((em2.call_count, kline2.call_count), (0, 1))

        # 冷却结束后恢复东财实时备用。
        clock["t"] = 100.0 + EASTMONEY_COOLDOWN_SECONDS + 1.0
        with patch.object(market_module, "_fetch_sge_sina_snapshot", return_value=sina_only), \
                patch.object(market_module, "_fetch_eastmoney_snapshot", return_value=eastmoney_snap) as em3, \
                patch.object(market_module, "_fetch_kline_snapshot") as kline3, \
                patch.object(market_module.time, "monotonic", side_effect=lambda: clock["t"]):
            third = fetch_snapshot()
        self.assertEqual(third.source, EASTMONEY_SOURCE)
        self.assertEqual(third.price, 779.20)
        self.assertEqual((em3.call_count, kline3.call_count), (1, 0))
        self.assertEqual(market_module._eastmoney_blocked_until, 0.0)

    def test_kline_is_last_resort_and_throttled_after_failure(self):
        clock = {"t": 200.0}
        fallback_snap = build_snapshot_from_kline(make_kline(KLINE_LINES), fetched_at=1.0)
        with patch.object(market_module, "_fetch_sge_sina_snapshot", side_effect=MarketDataError("primary down")) as primary_src, \
                patch.object(market_module, "_fetch_eastmoney_snapshot", side_effect=MarketDataError("eastmoney down")) as em, \
                patch.object(market_module, "_fetch_kline_snapshot", side_effect=MarketDataError("kline down")) as kline, \
                patch.object(market_module.time, "monotonic", side_effect=lambda: clock["t"]):
            with self.assertRaises(MarketDataError):
                fetch_snapshot()
        self.assertEqual((primary_src.call_count, em.call_count, kline.call_count), (1, 1, 1))
        self.assertEqual(market_module._eastmoney_blocked_until, 200.0 + EASTMONEY_COOLDOWN_SECONDS)
        self.assertEqual(market_module._kline_blocked_until, 200.0 + KLINE_COOLDOWN_SECONDS)

        # 冷却期内不再尝试两个东财备用源，只重试主源。
        clock["t"] += 5.0
        with patch.object(market_module, "_fetch_sge_sina_snapshot", side_effect=MarketDataError("primary down")) as primary_src2, \
                patch.object(market_module, "_fetch_eastmoney_snapshot") as em2, \
                patch.object(market_module, "_fetch_kline_snapshot") as kline2, \
                patch.object(market_module.time, "monotonic", side_effect=lambda: clock["t"]):
            with self.assertRaises(MarketDataError):
                fetch_snapshot()
        self.assertEqual((primary_src2.call_count, em2.call_count, kline2.call_count), (1, 0, 0))

        # 冷却结束后恢复东财分钟线备用源。
        clock["t"] = 200.0 + max(EASTMONEY_COOLDOWN_SECONDS, KLINE_COOLDOWN_SECONDS) + 1.0
        with patch.object(market_module, "_fetch_sge_sina_snapshot", side_effect=MarketDataError("primary down")), \
                patch.object(market_module, "_fetch_eastmoney_snapshot", side_effect=MarketDataError("eastmoney down")), \
                patch.object(market_module, "_fetch_kline_snapshot", return_value=fallback_snap) as kline3, \
                patch.object(market_module.time, "monotonic", side_effect=lambda: clock["t"]):
            recovered = fetch_snapshot()
        self.assertEqual(recovered.source, KLINE_SOURCE)
        self.assertEqual(kline3.call_count, 1)

    def test_all_failing_raises_market_data_error(self):
        with patch.object(market_module, "_fetch_sge_sina_snapshot", side_effect=MarketDataError("primary down")), \
                patch.object(market_module, "_fetch_eastmoney_snapshot", side_effect=MarketDataError("eastmoney down")), \
                patch.object(market_module, "_fetch_kline_snapshot", side_effect=MarketDataError("fallback down")):
            with self.assertRaises(MarketDataError):
                fetch_snapshot()

    def test_sina_only_snapshot_returned_when_no_series_source_available(self):
        sina_only = _combine_sina_sge(parse_sina_gds_quote(SINA_TEXT), None)
        with patch.object(market_module, "_fetch_sge_sina_snapshot", return_value=sina_only), \
                patch.object(market_module, "_fetch_eastmoney_snapshot", side_effect=MarketDataError("eastmoney down")), \
                patch.object(market_module, "_fetch_kline_snapshot", side_effect=MarketDataError("kline down")):
            snap = fetch_snapshot()
        self.assertEqual(snap.source, SINA_ONLY_SOURCE)
        self.assertEqual(snap.price, 779.00)
        self.assertEqual(snap.points, [])

    def test_feed_backoff_is_exponential_and_capped(self):
        feed = MarketFeed(bridge=object(), interval=10.0)
        self.assertEqual(feed._retry_delay(), 10.0)
        feed._failures = 1
        self.assertEqual(feed._retry_delay(), 10.0)
        feed._failures = 2
        self.assertEqual(feed._retry_delay(), 20.0)
        feed._failures = 3
        self.assertEqual(feed._retry_delay(), 40.0)
        feed._failures = 4
        self.assertEqual(feed._retry_delay(), 60.0)
        feed._failures = 5
        self.assertEqual(feed._retry_delay(), 60.0)

    def test_roundtrip_and_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = SettingsStore(Path(tmp))
            settings = Settings(x=100, y=200, refresh_seconds=10, background_alpha=0.92)
            self.assertTrue(store.save(settings))
            loaded = store.load()
            self.assertEqual(loaded.to_dict(), settings.to_dict())
            self.assertIsNone(store.load_cache())

            snap = build_snapshot(make_quote(), make_trends(["2026-12-22 12:00,779.00"]))
            self.assertTrue(store.save_cache(snap))
            cached = store.load_cache()
            self.assertIsNotNone(cached)
            self.assertEqual(cached.price, snap.price)
            self.assertEqual(cached.points, snap.points)

    def test_corrupt_files_are_tolerated(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = SettingsStore(Path(tmp))
            store.settings_path.write_text("{not json", encoding="utf-8")
            store.cache_path.write_text("[]", encoding="utf-8")
            self.assertEqual(store.load().to_dict(), Settings().to_dict())
            self.assertIsNone(store.load_cache())


if __name__ == "__main__":
    unittest.main(verbosity=2)
