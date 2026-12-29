from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"
for entry in (str(ROOT), str(TOOLS)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import calendar_data_bot as bot  # noqa: E402
import calendar_generators as generators  # noqa: E402
from verify_calendar_data import verify_data_dir  # noqa: E402


class CalendarGeneratorTests(unittest.TestCase):
    def test_lbma_and_dgcx_generators_match_curated_2026_2027(self):
        market_dir = ROOT / "goldpulse" / "market_calendars"
        for market_id, generator in (
            ("lbma", generators.generate_lbma_exceptions),
            ("dgcx", generators.generate_dgcx_exceptions),
        ):
            current = json.loads(
                (market_dir / f"{market_id}.json").read_text(encoding="utf-8")
            )["exceptions"]
            for year in (2026, 2027):
                expected = {
                    key: value
                    for key, value in current.items()
                    if key.startswith(f"{year}-")
                }
                generated = {
                    day.isoformat(): info
                    for day, info in generator(year).items()
                }
                self.assertEqual(set(generated), set(expected), f"{market_id} {year}")
                for day, info in expected.items():
                    self.assertEqual(
                        bool(info.get("closed", False)),
                        bool(generated[day].get("closed", False)),
                        f"{market_id} {day} closed",
                    )
                    self.assertEqual(
                        tuple(info.get("closed_sessions", ())),
                        tuple(generated[day].get("closed_sessions", ())),
                        f"{market_id} {day} sessions",
                    )

    def test_sge_generator_from_holiday_cn_shape(self):
        sample = {
            "year": 2026,
            "days": [
                {"name": "元旦", "date": "2026-01-01", "isOffDay": True},
                {"name": "元旦", "date": "2026-01-02", "isOffDay": True},
                {"name": "元旦", "date": "2026-01-03", "isOffDay": True},
                {"name": "春节", "date": "2026-02-15", "isOffDay": True},
                {"name": "春节", "date": "2026-02-16", "isOffDay": True},
                {"name": "春节", "date": "2026-02-17", "isOffDay": True},
                {"name": "春节", "date": "2026-02-18", "isOffDay": True},
                {"name": "春节", "date": "2026-02-19", "isOffDay": True},
                {"name": "春节", "date": "2026-02-20", "isOffDay": True},
                {"name": "春节", "date": "2026-02-21", "isOffDay": True},
                {"name": "春节", "date": "2026-02-22", "isOffDay": True},
                {"name": "春节", "date": "2026-02-23", "isOffDay": True},
                {"name": "春节", "date": "2026-02-14", "isOffDay": False},
            ],
        }
        labels, no_night = generators.generate_sge_year(sample)
        self.assertEqual(labels["2026-02-15"], "2026 春节")
        self.assertEqual(len(labels), 12)
        self.assertIn("2025-12-31", no_night)
        self.assertIn("2026-02-13", no_night)
        self.assertNotIn("2026-02-14", no_night)

    def test_sge_generator_rejects_empty_wrong_year_and_foreign_dates(self):
        with self.assertRaises(ValueError):
            generators.generate_sge_year({"year": 2028, "days": []})
        sample = {
            "year": 2026,
            "days": [
                {"name": "元旦", "date": "2026-01-01", "isOffDay": True},
                {"name": "元旦", "date": "2026-01-02", "isOffDay": True},
                {"name": "春节", "date": "2026-02-15", "isOffDay": True},
                {"name": "春节", "date": "2026-02-16", "isOffDay": True},
                {"name": "春节", "date": "2026-02-17", "isOffDay": True},
            ],
        }
        with self.assertRaises(ValueError):
            generators.generate_sge_year(sample, expected_year=2027)
        sample["days"][0]["date"] = "2027-01-01"
        with self.assertRaises(ValueError):
            generators.generate_sge_year(sample, expected_year=2026)

    def test_extend_holiday_calendar_stops_before_invalid_feed_year(self):
        payload = {
            "coverage": ["2026-01-01", "2027-12-31"],
            "holidays": {},
            "no_night_session": [],
        }
        updated = bot._extend_holiday_calendar(
            payload,
            {2028: {"year": 2028, "days": []}},
            date(2027, 12, 20),
        )
        self.assertEqual(updated["coverage"], ["2026-01-01", "2027-12-31"])

    def test_jpx_parser_handles_year_rows_and_open_markers(self):
        html = """
        <table><tr><th>Eligible Holidays</th><th>Markets</th><th>Finalized or Scheduled</th></tr>
        <tr><td>2027</td><td>January 11</td><td>Mon.</td><td>Coming of Age Day</td><td>Open</td><td>Finalized</td></tr>
        <tr><td>September 20</td><td>Mon.</td><td>BCP</td><td>Not Open7</td><td>Finalized</td></tr>
        </table>
        """
        parsed = generators.parse_jpx_holiday_html(html)
        self.assertEqual(parsed[2027][date(2027, 1, 11)]["closed"], False)
        self.assertEqual(parsed[2027][date(2027, 9, 20)]["closed"], True)
        self.assertEqual(parsed[2027][date(2027, 1, 1)]["closed"], True)

    def test_mcx_parser_parses_sessions(self):
        markdown = """
        ### Trading holidays for the calendar year 2028
        <table><tbody>
        <tr><td>New Year Day</td><td>January 01, 2028</td><td>Saturday</td><td>Open</td><td>Closed</td></tr>
        <tr><td>Republic Day</td><td>January 26, 2028</td><td>Wednesday</td><td><strong>Closed</strong></td><td><strong>Closed</strong></td></tr>
        <tr><td>Holi (2nd day)</td><td>March 10, 2028</td><td>Friday</td><td>Closed</td><td>Open</td></tr>
        </tbody></table>
        """
        parsed = generators.parse_mcx_markdown(markdown)
        self.assertEqual(
            parsed[2028][date(2028, 1, 1)]["closed_sessions"], ["evening"]
        )
        self.assertTrue(parsed[2028][date(2028, 1, 26)]["closed"])
        self.assertEqual(
            parsed[2028][date(2028, 3, 10)]["closed_sessions"], ["morning"]
        )

    def test_bot_extends_rule_based_markets_in_isolated_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            shutil.copytree(
                ROOT / "goldpulse" / "market_calendars",
                data_dir / "market_calendars",
            )
            shutil.copy2(
                ROOT / "goldpulse" / "holidays.json",
                data_dir / "holidays.json",
            )
            changes = bot.update_all(
                data_dir,
                today=date(2026, 12, 28),
                dry_run=True,
                markets={"lbma", "dgcx"},
            )
            self.assertEqual(
                set(changes),
                {"market_calendars/lbma.json", "market_calendars/dgcx.json"},
            )
            written = bot.update_all(
                data_dir,
                today=date(2026, 12, 28),
                dry_run=False,
                markets={"lbma", "dgcx"},
            )
            self.assertEqual(set(written), set(changes))
            for market_id in ("lbma", "dgcx"):
                payload = json.loads(
                    (data_dir / "market_calendars" / f"{market_id}.json").read_text(
                        encoding="utf-8"
                    )
                )
                self.assertEqual(payload["coverage"][1], "2028-12-31")
                self.assertEqual(payload["updated_at"], "2026-12-28")
                self.assertIn("2028-04-14", payload["exceptions"])
            again = bot.update_all(
                data_dir,
                today=date(2026, 12, 28),
                dry_run=True,
                markets={"lbma", "dgcx"},
            )
            self.assertEqual(again, [])

    def test_bundled_and_branch_style_calendar_signatures_verify(self):
        self.assertEqual(verify_data_dir(ROOT / "goldpulse"), [])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shutil.copytree(
                ROOT / "goldpulse" / "market_calendars",
                root / "market_calendars",
            )
            for name in ("holidays.json", "holidays.json.sig"):
                shutil.copy2(ROOT / "goldpulse" / name, root / name)
            self.assertEqual(verify_data_dir(root), [])
            holiday = root / "holidays.json"
            holiday.write_text(
                holiday.read_text(encoding="utf-8") + " ", encoding="utf-8"
            )
            errors = verify_data_dir(root)
            self.assertTrue(any("holidays.json" in item for item in errors))


if __name__ == "__main__":
    unittest.main()
