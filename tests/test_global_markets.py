from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from goldpulse import global_markets  # noqa: E402
from goldpulse.global_markets import (  # noqa: E402
    MarketCalendarError,
    clear_market_cache,
    configure_market_override_dir,
    is_market_open,
    list_markets,
    market_coverage_status,
    market_coverage_warnings,
    market_events,
    market_info,
    market_status,
    market_statuses,
    validate_market_calendars,
)
from goldpulse.trading_calendar import (  # noqa: E402
    load_bundled_calendar,
    reload_calendar,
)

UTC = timezone.utc
BEIJING = timezone(timedelta(hours=8))
TOKYO = timezone(timedelta(hours=9))
IST = timezone(timedelta(hours=5, minutes=30))


def local(year: int, month: int, day: int, hour: int, minute: int, tz: timezone) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=tz)


class GlobalMarketTests(unittest.TestCase):
    def setUp(self):
        configure_market_override_dir(None)
        load_bundled_calendar()

    def tearDown(self):
        configure_market_override_dir(None)
        load_bundled_calendar()
        clear_market_cache()

    def test_all_markets_validate_and_expose_metadata(self):
        ids = validate_market_calendars()
        self.assertEqual(
            ids, ["comex", "dgcx", "hkgx", "lbma", "mcx", "ose", "sge"]
        )
        markets = list_markets()
        self.assertEqual(
            [item["id"] for item in markets],
            ["sge", "lbma", "comex", "ose", "mcx", "dgcx", "hkgx"],
        )
        for item in markets:
            expected_end = (
                "2026-12-31" if item["id"] == "hkgx" else "2027-12-31"
            )
            self.assertEqual(
                item["coverage"], ["2026-01-01", expected_end]
            )
            self.assertTrue(item["source"])
            self.assertGreater(item["exception_count"], 0)
        self.assertEqual(market_info("sge")["timezone"], "Asia/Shanghai")
        self.assertEqual(market_info("lbma")["kind"], "benchmark")
        self.assertEqual(len(market_info("lbma")["auction_times"]), 2)
        self.assertEqual(market_info("dgcx")["schedule_versions"], ["2026-11-05"])

    def test_sge_sessions_holidays_and_no_night(self):
        self.assertTrue(is_market_open("sge", local(2026, 1, 5, 10, 0, BEIJING)))
        self.assertTrue(is_market_open("sge", local(2026, 1, 5, 14, 0, BEIJING)))
        self.assertFalse(is_market_open("sge", local(2026, 1, 5, 16, 0, BEIJING)))
        self.assertTrue(is_market_open("sge", local(2026, 1, 5, 21, 0, BEIJING)))
        # 周五夜盘延续到周六凌晨
        self.assertTrue(is_market_open("sge", local(2026, 1, 10, 1, 0, BEIJING)))
        self.assertFalse(is_market_open("sge", local(2026, 1, 10, 3, 0, BEIJING)))
        # 春节休市
        self.assertFalse(is_market_open("sge", local(2026, 2, 17, 10, 0, BEIJING)))
        # 节前无夜市，但日盘仍开
        self.assertTrue(is_market_open("sge", local(2026, 2, 13, 10, 0, BEIJING)))
        self.assertFalse(is_market_open("sge", local(2026, 2, 13, 21, 0, BEIJING)))

    def test_sge_dynamic_provider_reflects_current_calendar(self):
        payload = {
            "schema": 1,
            "source": "测试 SGE 覆盖日历",
            "updated_at": "2026-06-01",
            "coverage": ["2026-01-01", "2026-12-31"],
            "holidays": {"2026-06-01": "测试休市"},
            "no_night_session": [],
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "holidays.json"
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            reload_calendar(user_path=path)
            self.assertFalse(
                is_market_open("sge", local(2026, 6, 1, 10, 0, BEIJING))
            )
            info = market_info("sge")
            self.assertEqual(info["coverage"], ["2026-01-01", "2026-12-31"])
            self.assertEqual(info["updated_at"], "2026-06-01")
        load_bundled_calendar()

    def test_sge_market_survives_missing_updated_at_and_bundled_fallback(self):
        payload = {
            "schema": 1,
            "source": "测试无 updated_at 日历",
            "coverage": ["2026-01-01", "2027-12-31"],
            "holidays": {"2026-06-01": "测试休市"},
            "no_night_session": [],
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "holidays.json"
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            reload_calendar(user_path=path)
            info = market_info("sge")
            self.assertTrue(info["updated_at"])
            self.assertFalse(is_market_open("sge", local(2026, 6, 1, 10, 0, BEIJING)))
        with patch(
            "goldpulse.trading_calendar._bundled_path",
            return_value=Path("Z:/definitely-missing-holidays.json"),
        ):
            load_bundled_calendar()
            info = market_info("sge")
            self.assertTrue(info["updated_at"])
            self.assertEqual(len(list_markets()), 7)
        load_bundled_calendar()

    def test_comex_hours_dst_break_holidays_and_early_closes(self):
        # 周三 10:00 北京时间 = 周二 21:00 CT，正常夜盘（EST）
        self.assertTrue(
            is_market_open("comex", local(2026, 1, 6, 10, 0, BEIJING))
        )
        # DST 开始日的周日 17:00 CDT = 22:00 UTC
        self.assertFalse(
            is_market_open("comex", datetime(2026, 3, 8, 21, 30, tzinfo=UTC))
        )
        self.assertTrue(
            is_market_open("comex", datetime(2026, 3, 8, 22, 0, tzinfo=UTC))
        )
        # 冬季周日 17:00 CST = 23:00 UTC
        self.assertFalse(
            is_market_open("comex", datetime(2026, 1, 4, 22, 59, tzinfo=UTC))
        )
        self.assertTrue(
            is_market_open("comex", datetime(2026, 1, 4, 23, 0, tzinfo=UTC))
        )
        # 每日 16:00–17:00 CT 维护休市（2026-03-09 周一，CDT）
        self.assertTrue(
            is_market_open("comex", datetime(2026, 3, 9, 20, 30, tzinfo=UTC))
        )
        self.assertFalse(
            is_market_open("comex", datetime(2026, 3, 9, 21, 30, tzinfo=UTC))
        )
        self.assertTrue(
            is_market_open("comex", datetime(2026, 3, 9, 22, 30, tzinfo=UTC))
        )
        # Juneteenth 2026 周五 12:00 CDT（17:00 UTC）提前收盘
        self.assertTrue(
            is_market_open("comex", datetime(2026, 6, 19, 16, 59, tzinfo=UTC))
        )
        self.assertFalse(
            is_market_open("comex", datetime(2026, 6, 19, 17, 0, tzinfo=UTC))
        )
        # Good Friday 2026 全天休市
        self.assertFalse(
            is_market_open("comex", datetime(2026, 4, 3, 14, 0, tzinfo=UTC))
        )
        # 2027 Christmas observed 周五全天休市
        self.assertFalse(
            is_market_open("comex", datetime(2027, 12, 24, 18, 0, tzinfo=UTC))
        )
        sat = market_status("comex", datetime(2026, 1, 10, 15, 0, tzinfo=UTC))
        self.assertEqual(sat.status, "closed")
        self.assertEqual(sat.next_change, datetime(2026, 1, 11, 23, 0, tzinfo=UTC))

    def test_ose_holiday_trading_night_session_and_special_closures(self):
        # 2026-01-12 成人の日：JPX 节假日交易开放
        status = market_status("ose", local(2026, 1, 12, 10, 0, TOKYO))
        self.assertEqual(status.status, "open")
        self.assertIn("节假日交易", status.holiday_name)
        # 2026-11-23 BCP 演练停市
        self.assertFalse(is_market_open("ose", local(2026, 11, 23, 10, 0, TOKYO)))
        # 2027 年 BCP / TSE 迁移停市与节假日交易
        self.assertFalse(is_market_open("ose", local(2027, 9, 20, 10, 0, TOKYO)))
        self.assertFalse(is_market_open("ose", local(2027, 10, 11, 10, 0, TOKYO)))
        self.assertTrue(is_market_open("ose", local(2027, 9, 23, 10, 0, TOKYO)))
        # 周五夜盘延续到周六早晨
        self.assertTrue(is_market_open("ose", local(2026, 1, 9, 23, 0, TOKYO)))
        self.assertTrue(is_market_open("ose", local(2026, 1, 10, 3, 0, TOKYO)))
        self.assertFalse(is_market_open("ose", local(2026, 1, 10, 6, 0, TOKYO)))
        # 元旦休市
        self.assertFalse(is_market_open("ose", local(2026, 1, 1, 10, 0, TOKYO)))
        self.assertFalse(is_market_open("ose", local(2027, 12, 31, 10, 0, TOKYO)))

    def test_mcx_partial_holiday_and_us_dst_evening_close(self):
        # 2026-04-14 美国夏令时期间：仅上午休市，晚间 23:30 IST 收盘
        self.assertFalse(is_market_open("mcx", local(2026, 4, 14, 16, 0, IST)))
        self.assertTrue(is_market_open("mcx", local(2026, 4, 14, 17, 0, IST)))
        self.assertTrue(is_market_open("mcx", local(2026, 4, 14, 23, 29, IST)))
        self.assertFalse(is_market_open("mcx", local(2026, 4, 14, 23, 31, IST)))
        # 标准时间：晚间 23:55 IST 收盘
        self.assertTrue(is_market_open("mcx", local(2026, 1, 2, 23, 54, IST)))
        self.assertFalse(is_market_open("mcx", local(2026, 1, 2, 23, 55, IST)))
        # 仅上午休市的标准时间节假日（2026-03-03）
        self.assertFalse(is_market_open("mcx", local(2026, 3, 3, 10, 0, IST)))
        self.assertTrue(is_market_open("mcx", local(2026, 3, 3, 18, 0, IST)))
        # 全天休市
        self.assertFalse(is_market_open("mcx", local(2026, 10, 2, 10, 0, IST)))
        self.assertFalse(is_market_open("mcx", local(2027, 10, 29, 18, 0, IST)))
        # New Year Day：上午开、晚间休
        self.assertTrue(is_market_open("mcx", local(2026, 1, 1, 10, 0, IST)))
        self.assertFalse(is_market_open("mcx", local(2026, 1, 1, 18, 0, IST)))

    def test_outside_coverage_is_expired_or_unknown_and_statuses_sorted(self):
        status = market_status(
            "comex", datetime(2028, 1, 3, 15, 0, tzinfo=UTC)
        )
        self.assertFalse(status.covered)
        self.assertEqual(status.status, "expired")
        self.assertFalse(status.is_open)
        before = market_status(
            "comex", datetime(2025, 12, 31, 15, 0, tzinfo=UTC)
        )
        self.assertFalse(before.covered)
        self.assertEqual(before.status, "unknown")
        statuses = market_statuses(datetime(2026, 1, 5, 10, 0, tzinfo=BEIJING))
        self.assertEqual(
            [item.market_id for item in statuses],
            ["sge", "lbma", "comex", "ose", "mcx", "dgcx", "hkgx"],
        )
        self.assertTrue(all(isinstance(item.to_dict(), dict) for item in statuses))

    def test_lbma_auction_calendar_and_benchmark_status(self):
        self.assertEqual(
            market_status("lbma", datetime(2026, 1, 1, 12, 0, tzinfo=UTC)).status,
            "closed",
        )
        status = market_status(
            "lbma", datetime(2026, 1, 5, 10, 30, tzinfo=UTC)
        )
        self.assertEqual(status.status, "benchmark")
        self.assertFalse(status.is_open)
        self.assertEqual(
            status.next_change, datetime(2026, 1, 5, 15, 0, tzinfo=UTC)
        )
        summer = market_status(
            "lbma", datetime(2026, 7, 6, 9, 30, tzinfo=UTC)
        )
        self.assertEqual(summer.status, "benchmark")
        self.assertEqual(
            summer.next_change, datetime(2026, 7, 6, 14, 0, tzinfo=UTC)
        )
        # 2026-12-24/31 仅上午定价；12-28 Boxing Day 补休
        christmas_eve = market_status(
            "lbma", datetime(2026, 12, 24, 16, 0, tzinfo=UTC)
        )
        self.assertEqual(christmas_eve.status, "benchmark")
        self.assertEqual(
            christmas_eve.next_change, datetime(2026, 12, 29, 10, 30, tzinfo=UTC)
        )
        self.assertEqual(
            market_status("lbma", datetime(2027, 1, 1, 12, 0, tzinfo=UTC)).status,
            "closed",
        )
        self.assertEqual(
            market_status("lbma", datetime(2027, 12, 27, 12, 0, tzinfo=UTC)).status,
            "closed",
        )

    def test_dgcx_schedule_version_and_holidays(self):
        self.assertFalse(
            is_market_open("dgcx", local(2026, 3, 2, 5, 0, timezone(timedelta(hours=4))))
        )
        self.assertTrue(
            is_market_open("dgcx", local(2026, 3, 2, 7, 0, timezone(timedelta(hours=4))))
        )
        self.assertFalse(
            is_market_open(
                "dgcx", local(2026, 11, 4, 4, 30, timezone(timedelta(hours=4)))
            )
        )
        self.assertTrue(
            is_market_open(
                "dgcx", local(2026, 11, 5, 4, 30, timezone(timedelta(hours=4)))
            )
        )
        self.assertFalse(
            is_market_open("dgcx", local(2026, 12, 25, 10, 0, timezone(timedelta(hours=4))))
        )
        self.assertFalse(
            is_market_open("dgcx", local(2027, 3, 26, 10, 0, timezone(timedelta(hours=4))))
        )

    def test_hkgx_23_hour_sessions_early_closes_and_coverage(self):
        self.assertTrue(
            is_market_open("hkgx", local(2026, 1, 5, 7, 0, BEIJING))
        )
        self.assertFalse(
            is_market_open("hkgx", local(2026, 1, 5, 6, 59, BEIJING))
        )
        self.assertTrue(
            is_market_open("hkgx", local(2026, 3, 9, 6, 0, BEIJING))
        )
        # 周五夜盘延续到周六早晨（标准时 06:00 收盘）
        self.assertTrue(
            is_market_open("hkgx", local(2026, 1, 10, 5, 59, BEIJING))
        )
        self.assertFalse(
            is_market_open("hkgx", local(2026, 1, 10, 6, 0, BEIJING))
        )
        # 2026-01-19 MLK 提前收盘，次日凌晨 03:30 止
        self.assertTrue(
            is_market_open("hkgx", local(2026, 1, 20, 3, 29, BEIJING))
        )
        self.assertFalse(
            is_market_open("hkgx", local(2026, 1, 20, 3, 30, BEIJING))
        )
        self.assertFalse(
            is_market_open("hkgx", local(2026, 12, 25, 10, 0, BEIJING))
        )
        self.assertEqual(
            market_status("hkgx", local(2027, 1, 4, 10, 0, BEIJING)).status,
            "expired",
        )

    def test_market_events_and_coverage_warnings(self):
        start = datetime(2026, 3, 2, 0, 0, tzinfo=UTC)
        events = market_events(
            "dgcx", start, start + timedelta(days=1)
        )
        self.assertEqual(
            [(event.event_type, event.time_utc) for event in events],
            [
                ("open", datetime(2026, 3, 2, 3, 0, tzinfo=UTC)),
                ("close", datetime(2026, 3, 2, 19, 55, tzinfo=UTC)),
            ],
        )
        self.assertEqual(market_events("lbma", start, start + timedelta(days=1)), [])
        self.assertEqual(
            market_coverage_status("hkgx", date(2026, 11, 1))["level"], "90d"
        )
        self.assertEqual(
            market_coverage_status("hkgx", date(2026, 12, 1))["level"], "30d"
        )
        self.assertEqual(
            market_coverage_status("hkgx", date(2027, 1, 1))["level"], "expired"
        )
        warnings = market_coverage_warnings(
            date(2026, 12, 1), ["hkgx", "comex"]
        )
        self.assertEqual([item["id"] for item in warnings], ["hkgx"])

    def test_stable_markets_cover_a_full_year_from_2026_12_28(self):
        for market_id in ("sge", "lbma", "comex", "ose", "mcx", "dgcx"):
            status = market_coverage_status(market_id, date(2026, 12, 28))
            self.assertGreaterEqual(
                status["days_left"], 365, msg=market_id
            )
        # HKGX 2027 notices are not published yet; this is intentionally partial.
        self.assertEqual(
            market_coverage_status("hkgx", date(2026, 12, 28))["level"], "30d"
        )

    def test_invalid_market_file_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = {
                "schema": 1,
                "id": "bad",
                "name": "Bad",
                "exchange": "Bad Exchange",
                "country": "XX",
                "source": "test",
                "updated_at": "2026-01-01",
                "coverage": ["2026-01-01", "2026-12-31"],
                "weekly": {"mon": []},
            }
            (Path(tmp) / "bad.json").write_text(
                json.dumps(bad), encoding="utf-8"
            )
            clear_market_cache()
            with patch.object(global_markets, "_calendar_dir", return_value=Path(tmp)):
                with self.assertRaises(MarketCalendarError):
                    list_markets()
        clear_market_cache()

    def test_local_override_and_invalid_override_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            overrides = Path(tmp) / "market_calendars"
            overrides.mkdir()
            payload = json.loads(
                (ROOT / "goldpulse" / "market_calendars" / "comex.json").read_text(
                    encoding="utf-8"
                )
            )
            payload["updated_at"] = "2027-02-01"
            override_path = overrides / "comex.json"
            override_path.write_text(
                json.dumps(payload, ensure_ascii=False), encoding="utf-8"
            )
            configure_market_override_dir(overrides)
            clear_market_cache()
            self.assertEqual(market_info("comex")["updated_at"], "2027-02-01")

            override_path.write_text("{broken", encoding="utf-8")
            clear_market_cache()
            info = market_info("comex")
            self.assertEqual(info["updated_at"], "2026-12-26")
        configure_market_override_dir(None)
        clear_market_cache()


if __name__ == "__main__":
    unittest.main()
