from __future__ import annotations

import csv
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from goldpulse.history import (  # noqa: E402
    MAX_DAILY_HISTORY_DAYS,
    export_alert_history_csv,
    export_price_history_csv,
    history_rows,
    load_daily_history,
    record_daily_price,
    save_daily_history,
)
from goldpulse.netcheck import (  # noqa: E402
    _mask_proxy,
    probe_proxy,
    strip_proxy_credentials,
)
from goldpulse import notify  # noqa: E402


class DailyHistoryTests(unittest.TestCase):
    def test_record_update_and_prune(self):
        history: dict = {}
        self.assertTrue(
            record_daily_price(history, "2026-12-23", "10:00", 779.0, high=780.0, low=778.0)
        )
        self.assertTrue(
            record_daily_price(history, "2026-12-23", "10:01", 781.0, high=782.0, low=777.0)
        )
        entry = history["2026-12-23"]
        self.assertEqual(entry["open"], 779.0)
        self.assertEqual(entry["high"], 782.0)
        self.assertEqual(entry["low"], 777.0)
        self.assertEqual(entry["close"], 781.0)
        self.assertEqual(entry["samples"], 2)
        self.assertEqual(entry["first_time"], "10:00")
        self.assertEqual(entry["last_time"], "10:01")
        for day in range(1, 101):
            record_daily_price(history, f"2025-{1 + day // 31:02d}-{1 + day % 31:02d}", "10:00", 700.0 + day)
        self.assertLessEqual(len(history), MAX_DAILY_HISTORY_DAYS)
        self.assertIn("2026-12-23", history)
        self.assertFalse(record_daily_price(history, "bad", "10:00", 779.0))
        self.assertFalse(record_daily_price(history, "2026-12-23", "10:00", -1))

    def test_older_fallback_quote_does_not_overwrite_close(self):
        history: dict = {}
        record_daily_price(
            history, "2026-12-23", "13:50", 779.0, high=780.0, low=778.0
        )
        self.assertTrue(
            record_daily_price(
                history, "2026-12-23", "12:53", 778.0, high=779.0, low=777.0
            )
        )
        entry = history["2026-12-23"]
        self.assertEqual(entry["close"], 779.0)
        self.assertEqual(entry["last_time"], "13:50")
        self.assertEqual(entry["samples"], 2)
        self.assertEqual(entry["high"], 780.0)
        self.assertEqual(entry["low"], 777.0)

    def test_save_load_roundtrip_and_corrupt_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "price_history.json"
            history: dict = {}
            record_daily_price(history, "2026-12-22", "10:00", 770.0)
            record_daily_price(history, "2026-12-23", "10:00", 780.0)
            self.assertTrue(save_daily_history(path, history))
            loaded = load_daily_history(path)
            self.assertEqual(set(loaded), {"2026-12-22", "2026-12-23"})
            self.assertEqual(loaded["2026-12-23"]["close"], 780.0)
            path.write_text("{broken", encoding="utf-8")
            self.assertEqual(load_daily_history(path), {})

    def test_history_rows_and_csv_exports(self):
        history: dict = {}
        record_daily_price(history, "2026-12-22", "10:00", 770.0)
        record_daily_price(history, "2026-12-23", "10:00", 780.0)
        record_daily_price(history, "2026-12-24", "10:00", 777.0)
        rows = history_rows(history)
        self.assertEqual([row["date"] for row in rows], ["2026-12-24", "2026-12-23", "2026-12-22"])
        self.assertAlmostEqual(rows[1]["change_pct"], (780.0 - 770.0) / 770.0 * 100.0)
        self.assertIsNone(rows[2]["change_pct"])
        with tempfile.TemporaryDirectory() as tmp:
            price_csv = Path(tmp) / "prices.csv"
            self.assertEqual(export_price_history_csv(price_csv, history), 3)
            with price_csv.open(encoding="utf-8-sig", newline="") as handle:
                parsed = list(csv.reader(handle))
            self.assertEqual(parsed[0][0], "date")
            self.assertEqual(parsed[1][0], "2026-12-22")
            self.assertEqual(parsed[0][-2:], ["change", "change_pct"])
            self.assertEqual(parsed[1][-2:], ["", ""])
            self.assertEqual(parsed[-1][-2], "-3.00")
            alerts_csv = Path(tmp) / "alerts.csv"
            alerts = [
                {"time": "2026-12-23 10:00:00", "kind": "upper", "source": "AU9999", "price": 780.0, "target": 780.0, "muted": True}
            ]
            self.assertEqual(export_alert_history_csv(alerts_csv, alerts), 1)
            with alerts_csv.open(encoding="utf-8-sig", newline="") as handle:
                parsed_alerts = list(csv.reader(handle))
            self.assertEqual(parsed_alerts[0][0], "time")
            self.assertEqual(parsed_alerts[1][6], "1")


class ProxyCheckTests(unittest.TestCase):
    def test_mask_proxy_hides_credentials(self):
        self.assertEqual(_mask_proxy(""), "系统默认网络")
        self.assertEqual(_mask_proxy("http://user:pass@127.0.0.1:7890"), "http://***@127.0.0.1:7890")
        self.assertEqual(_mask_proxy("http://127.0.0.1:7890"), "http://127.0.0.1:7890")
        self.assertEqual(_mask_proxy("http://[::1]:7890"), "http://[::1]:7890")
        self.assertEqual(
            strip_proxy_credentials("http://[::1]:7890"), "http://[::1]:7890"
        )

    def test_probe_proxy_rejects_invalid_url_without_network(self):
        ok, message = probe_proxy("ftp://example.com")
        self.assertFalse(ok)
        self.assertIn("格式无效", message)

    def test_probe_proxy_reports_success_and_failure(self):
        class FakeResponse:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        class FakeOpener:
            def __init__(self, response=None, error=None):
                self.response = response
                self.error = error

            def open(self, request, timeout=0):
                if self.error is not None:
                    raise self.error
                return self.response

        with patch("goldpulse.netcheck.urllib.request.build_opener", return_value=FakeOpener(FakeResponse())):
            ok, message = probe_proxy("http://127.0.0.1:7890")
        self.assertTrue(ok)
        self.assertIn("HTTP 200", message)
        self.assertIn("http://127.0.0.1:7890", message)
        with patch("goldpulse.netcheck.urllib.request.build_opener", return_value=FakeOpener(error=OSError("refused"))):
            ok, message = probe_proxy("")
        self.assertFalse(ok)
        self.assertIn("refused", message)


class WindowsToastTests(unittest.TestCase):
    def test_toast_is_disabled_for_offscreen_and_launch_uses_safe_env(self):
        with patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"}):
            self.assertFalse(notify.toast_available())
            with patch("goldpulse.notify.subprocess.Popen") as popen:
                self.assertFalse(notify.show_windows_toast("标题", "内容"))
                popen.assert_not_called()

        process = MagicMock()
        process.wait.return_value = 0
        with patch.dict(os.environ, {"QT_QPA_PLATFORM": "windows"}, clear=False), \
                patch("goldpulse.notify.toast_available", return_value=True), \
                patch("goldpulse.notify.subprocess.Popen", return_value=process) as popen:
            os.environ.pop("GOLDPULSE_DISABLE_TOAST", None)
            self.assertTrue(notify.show_windows_toast("标题", "内容"))
            process.wait.assert_called_once_with(timeout=8)
            args, kwargs = popen.call_args
            self.assertEqual(args[0][0], "powershell.exe")
            self.assertIn("ToastNotificationManager", args[0][-1])
            self.assertEqual(kwargs["env"]["GOLDPULSE_TOAST_TITLE"], "标题")
            self.assertEqual(kwargs["env"]["GOLDPULSE_TOAST_BODY"], "内容")
            self.assertNotIn("shell", kwargs)

        process = MagicMock()
        process.wait.return_value = 1
        with patch.dict(os.environ, {"QT_QPA_PLATFORM": "windows"}, clear=False), \
                patch("goldpulse.notify.toast_available", return_value=True), \
                patch("goldpulse.notify.subprocess.Popen", return_value=process):
            os.environ.pop("GOLDPULSE_DISABLE_TOAST", None)
            self.assertFalse(notify.show_windows_toast("标题", "内容"))


if __name__ == "__main__":
    unittest.main()
