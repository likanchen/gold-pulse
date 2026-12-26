from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from goldpulse.market_calendar_update import (  # noqa: E402
    MarketCalendarUpdateError,
    fetch_verified_market_calendar,
    verify_market_calendar_signature,
)

CALENDAR_DIR = ROOT / "goldpulse" / "market_calendars"


def calendar_text(market_id: str) -> str:
    return (CALENDAR_DIR / f"{market_id}.json").read_text(encoding="utf-8")


def signature_text(market_id: str) -> str:
    return (CALENDAR_DIR / f"{market_id}.json.sig").read_text(encoding="ascii")


class MarketCalendarUpdatePureTests(unittest.TestCase):
    def test_all_market_calendars_have_valid_signatures(self):
        for path in sorted(CALENDAR_DIR.glob("*.json")):
            market_id = path.stem
            with self.subTest(market_id=market_id):
                self.assertTrue(path.with_name(path.name + ".sig").is_file())
                self.assertTrue(
                    verify_market_calendar_signature(
                        path.read_text(encoding="utf-8"),
                        signature_text(market_id),
                    )
                )

    def test_fetch_verified_market_calendar_checks_signature_and_schema(self):
        text = calendar_text("comex")
        with patch(
            "goldpulse.market_calendar_update.fetch_remote_market_calendar",
            return_value=(text, '"etag-1"'),
        ), patch(
            "goldpulse.market_calendar_update.fetch_remote_market_signature",
            return_value=signature_text("comex"),
        ):
            result = fetch_verified_market_calendar(
                "comex", etag='"old"', timeout=1.0
            )
        self.assertFalse(result["unchanged"])
        self.assertEqual(result["etag"], '"etag-1"')
        self.assertEqual(result["info"]["id"], "comex")
        self.assertEqual(result["info"]["coverage"], ["2026-01-01", "2027-12-31"])

    def test_fetch_verified_market_calendar_handles_304(self):
        with patch(
            "goldpulse.market_calendar_update.fetch_remote_market_calendar",
            return_value=(None, '"same"'),
        ), patch(
            "goldpulse.market_calendar_update.fetch_remote_market_signature"
        ) as sig:
            result = fetch_verified_market_calendar("ose", etag='"same"')
        self.assertEqual(
            result, {"market_id": "ose", "unchanged": True, "etag": '"same"'}
        )
        sig.assert_not_called()

    def test_fetch_verified_market_calendar_rejects_tampering(self):
        with patch(
            "goldpulse.market_calendar_update.fetch_remote_market_calendar",
            return_value=(calendar_text("mcx") + " ", '"e"'),
        ), patch(
            "goldpulse.market_calendar_update.fetch_remote_market_signature",
            return_value=signature_text("mcx"),
        ):
            with self.assertRaises(MarketCalendarUpdateError) as ctx:
                fetch_verified_market_calendar("mcx")
        self.assertIn("签名", str(ctx.exception))

    def test_fetch_verified_market_calendar_rejects_wrong_id(self):
        with patch(
            "goldpulse.market_calendar_update.fetch_remote_market_calendar",
            return_value=(calendar_text("comex"), '"e"'),
        ), patch(
            "goldpulse.market_calendar_update.fetch_remote_market_signature",
            return_value=signature_text("comex"),
        ), patch(
            "goldpulse.market_calendar_update.verify_market_calendar_signature",
            return_value=True,
        ):
            with self.assertRaises(MarketCalendarUpdateError) as ctx:
                fetch_verified_market_calendar("ose")
        self.assertIn("内容无效", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
