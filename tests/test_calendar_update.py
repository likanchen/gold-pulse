from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from goldpulse.calendar_update import (  # noqa: E402
    CalendarUpdateError,
    fetch_verified_calendar,
    fetch_remote_calendar,
    verify_remote_calendar_signature,
)
from goldpulse.settings import Settings  # noqa: E402
from goldpulse.trading_calendar import (  # noqa: E402
    load_bundled_calendar,
    reload_calendar,
)


def bundled_text() -> str:
    return (ROOT / "goldpulse" / "holidays.json").read_text(encoding="utf-8")


def bundled_signature() -> str:
    return (ROOT / "goldpulse" / "holidays.json.sig").read_text(encoding="ascii")


class CalendarUpdatePureTests(unittest.TestCase):
    def tearDown(self):
        load_bundled_calendar()

    def test_bundled_calendar_signature_is_valid(self):
        self.assertTrue(
            verify_remote_calendar_signature(bundled_text(), bundled_signature())
        )

    def test_fetch_verified_calendar_checks_real_signature(self):
        with patch(
            "goldpulse.calendar_update.fetch_remote_calendar",
            return_value=(bundled_text(), '"etag-1"'),
        ), patch(
            "goldpulse.calendar_update.fetch_remote_calendar_signature",
            return_value=bundled_signature(),
        ):
            result = fetch_verified_calendar(etag='"old"', timeout=1.0)
        self.assertFalse(result["unchanged"])
        self.assertEqual(result["etag"], '"etag-1"')
        self.assertEqual(result["data"]["latest"].isoformat(), "2027-12-31")
        self.assertEqual(result["data"]["updated_at"], "2026-12-21")

    def test_fetch_verified_calendar_handles_304_without_fetching_signature(self):
        with patch(
            "goldpulse.calendar_update.fetch_remote_calendar",
            return_value=(None, '"etag-same"'),
        ), patch(
            "goldpulse.calendar_update.fetch_remote_calendar_signature"
        ) as fetch_sig:
            result = fetch_verified_calendar(etag='"etag-same"')
        self.assertEqual(result, {"unchanged": True, "etag": '"etag-same"'})
        fetch_sig.assert_not_called()

    def test_fetch_verified_calendar_rejects_tampered_text(self):
        with patch(
            "goldpulse.calendar_update.fetch_remote_calendar",
            return_value=(bundled_text() + " ", '"etag-x"'),
        ), patch(
            "goldpulse.calendar_update.fetch_remote_calendar_signature",
            return_value=bundled_signature(),
        ):
            with self.assertRaises(CalendarUpdateError) as ctx:
                fetch_verified_calendar()
        self.assertIn("签名", str(ctx.exception))

    def test_fetch_verified_calendar_rejects_invalid_json_after_signature(self):
        with patch(
            "goldpulse.calendar_update.fetch_remote_calendar",
            return_value=("{}", '"etag-x"'),
        ), patch(
            "goldpulse.calendar_update.fetch_remote_calendar_signature",
            return_value="sig",
        ), patch(
            "goldpulse.calendar_update.verify_remote_calendar_signature",
            return_value=True,
        ):
            with self.assertRaises(CalendarUpdateError) as ctx:
                fetch_verified_calendar()
        self.assertIn("内容无效", str(ctx.exception))

    def test_fetch_remote_calendar_sends_conditional_etag(self):
        class FakeResponse:
            headers = {"ETag": '"fresh-etag"'}

            def __enter__(self):
                return self

            def __exit__(self, *_exc):
                return False

            def read(self, _limit):
                return b"{}"

        with patch(
            "goldpulse.calendar_update.urllib.request.urlopen",
            return_value=FakeResponse(),
        ) as urlopen:
            text, etag = fetch_remote_calendar(etag='"old-etag"', timeout=1.0)
        self.assertEqual(text, "{}")
        self.assertEqual(etag, '"fresh-etag"')
        request = urlopen.call_args.args[0]
        headers = {key.lower(): value for key, value in request.header_items()}
        self.assertEqual(headers.get("if-none-match"), '"old-etag"')

    def test_fetch_remote_calendar_maps_http_errors(self):
        import urllib.error

        with patch(
            "goldpulse.calendar_update.urllib.request.urlopen",
            side_effect=urllib.error.HTTPError(
                "https://example.invalid", 503, "Unavailable", {}, None
            ),
        ):
            with self.assertRaises(CalendarUpdateError) as ctx:
                fetch_remote_calendar()
        self.assertIn("503", str(ctx.exception))

    def test_stale_user_override_can_be_ignored_at_startup(self):
        payload = json.loads(bundled_text())
        payload["updated_at"] = "2026-01-01"
        payload["source"] = "旧版用户覆盖"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "holidays.json"
            path.write_text(
                json.dumps(payload, ensure_ascii=False), encoding="utf-8"
            )
            status = reload_calendar(user_path=path, prefer_newer=True)
            self.assertTrue(status["stale_user_override"])
            self.assertFalse(status["user_override"])
            self.assertEqual(status["updated_at"], "2026-12-21")
            self.assertEqual(status["latest"].isoformat(), "2027-12-31")
            # 显式导入/加载仍允许用户覆盖
            status = reload_calendar(user_path=path)
            self.assertTrue(status["user_override"])
            self.assertEqual(status["updated_at"], "2026-01-01")

    def test_auto_update_calendar_setting_parsing(self):
        self.assertTrue(Settings().auto_update_calendar)
        self.assertFalse(
            Settings.from_dict({"auto_update_calendar": False}).auto_update_calendar
        )
        self.assertTrue(
            Settings.from_dict({"auto_update_calendar": "yes"}).auto_update_calendar
        )
        self.assertEqual(Settings().calendar_failure_count, 0)
        parsed = Settings.from_dict(
            {
                "calendar_etag": '"abc"',
                "calendar_last_check": "2026-12-26 10:00:00",
                "calendar_last_error": "offline",
                "calendar_failure_count": 99,
                "calendar_retry_at": 123.5,
            }
        )
        self.assertEqual(parsed.calendar_etag, '"abc"')
        self.assertEqual(parsed.calendar_last_check, "2026-12-26 10:00:00")
        self.assertEqual(parsed.calendar_last_error, "offline")
        self.assertEqual(parsed.calendar_failure_count, 20)
        self.assertEqual(parsed.calendar_retry_at, 123.5)
        market_parsed = Settings.from_dict(
            {
                "market_calendar_etags": {
                    "comex": '"e1"',
                    "ose": "e2",
                    "bad/id": "ignored",
                },
                "market_calendar_last_check": "2026-12-26 11:00:00",
                "market_calendar_last_error": "partial",
                "market_calendar_failure_count": 99,
                "market_calendar_retry_at": 42.0,
            }
        )
        self.assertEqual(
            market_parsed.market_calendar_etags, {"comex": '"e1"', "ose": "e2"}
        )
        self.assertEqual(
            market_parsed.market_calendar_last_check, "2026-12-26 11:00:00"
        )
        self.assertEqual(market_parsed.market_calendar_last_error, "partial")
        self.assertEqual(market_parsed.market_calendar_failure_count, 20)
        self.assertEqual(market_parsed.market_calendar_retry_at, 42.0)
        self.assertTrue(Settings().market_status_enabled)
        self.assertEqual(
            Settings().market_status_markets, ["sge", "comex", "ose", "mcx"]
        )
        status_settings = Settings.from_dict(
            {
                "market_status_enabled": False,
                "market_status_markets": ["mcx", "bogus/id", "sge", "mcx"],
            }
        )
        self.assertFalse(status_settings.market_status_enabled)
        self.assertEqual(status_settings.market_status_markets, ["mcx", "sge"])
        empty_status = Settings.from_dict({"market_status_markets": []})
        self.assertEqual(empty_status.market_status_markets, [])
        alert_settings = Settings.from_dict(
            {
                "market_status_show_full": False,
                "market_status_show_minimal": False,
                "market_alerts_enabled": True,
                "market_alert_lead_minutes": 14,
                "market_alert_events": ["open", "bogus", "before_close", "open"],
                "market_alert_sent": {"dgcx|open|open|x": "2026-12-28T00:00:00+00:00"},
            }
        )
        self.assertFalse(alert_settings.market_status_show_full)
        self.assertFalse(alert_settings.market_status_show_minimal)
        self.assertTrue(alert_settings.market_alerts_enabled)
        self.assertEqual(alert_settings.market_alert_lead_minutes, 15)
        self.assertEqual(
            alert_settings.market_alert_events, ["open", "before_close"]
        )
        self.assertIn("dgcx|open|open|x", alert_settings.market_alert_sent)


if __name__ == "__main__":
    unittest.main()
