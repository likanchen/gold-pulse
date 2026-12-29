"""Scheduled data publisher for signed GoldPulse calendars.

The app only consumes signed data; this tool is run by the GitHub Actions
``calendar-data`` workflow. It extends the data repository with newly published
years for sources that can be generated reliably, validates every changed file,
signs it with the repository-external release key, and leaves unsupported
sources untouched so the coverage issue can be raised by the workflow.
"""

from __future__ import annotations

import argparse
import base64
import json
import sys
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
TOOLS = Path(__file__).resolve().parent
for entry in (str(ROOT), str(TOOLS)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import calendar_generators as generators  # noqa: E402
from sign_calendar import canonical_calendar_bytes  # noqa: E402
from sign_release import load_private_numbers, sign_data  # noqa: E402

from goldpulse.global_markets import parse_market_calendar_text  # noqa: E402
from goldpulse.trading_calendar import parse_calendar_text  # noqa: E402

USER_AGENT = "GoldPulse-calendar-bot/1.0"
HOLIDAY_CN = (
    "https://raw.githubusercontent.com/NateScarlet/holiday-cn/master/{year}.json"
)
JPX_HOLIDAY_URL = (
    "https://www.jpx.co.jp/english/derivatives/rules/holidaytrading/index.html"
)
MCX_MARKDOWN_URL = (
    "https://notifications.geojit.com/calendar/exchange-holidays-mcx.md"
)


def fetch_text(url: str, *, timeout: float = 30.0, optional: bool = False) -> str | None:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read(4 * 1024 * 1024).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        if optional and exc.code == 404:
            return None
        raise RuntimeError(f"GET {url} -> HTTP {exc.code}") from exc
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"GET {url} failed: {exc}") from exc


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _sign(path: Path, key_path: Path) -> None:
    modulus, private_exponent = load_private_numbers(
        key_path.read_text(encoding="utf-8")
    )
    signature = sign_data(
        canonical_calendar_bytes(path), private_exponent, modulus
    )
    path.with_name(path.name + ".sig").write_text(
        base64.b64encode(signature).decode("ascii") + "\n",
        encoding="ascii",
    )


def _sorted_exceptions(items: dict[str, Any]) -> dict[str, Any]:
    return {key: items[key] for key in sorted(items)}


def _merge_market_year(
    payload: dict[str, Any],
    year: int,
    generated: dict[date, dict[str, Any]],
    today: date,
) -> bool:
    coverage = payload.get("coverage")
    if not isinstance(coverage, list) or len(coverage) != 2:
        return False
    end_year = date.fromisoformat(str(coverage[1])).year
    if year <= end_year:
        return False
    exceptions = dict(payload.get("exceptions", {}))
    for day, info in generated.items():
        exceptions[day.isoformat()] = info
    payload["exceptions"] = _sorted_exceptions(exceptions)
    payload["coverage"] = [str(coverage[0]), f"{year}-12-31"]
    payload["updated_at"] = today.isoformat()
    return True


def _extend_holiday_calendar(
    payload: dict[str, Any],
    source_data: dict[str, dict[str, Any]],
    today: date,
) -> dict[str, Any]:
    holidays = dict(payload.get("holidays", {}))
    no_night = set(payload.get("no_night_session", []))
    coverage = payload.get("coverage", ["", ""])
    current_end = date.fromisoformat(str(coverage[1])).year
    added_years: list[int] = []
    expected_year = current_end + 1
    for year in sorted(source_data):
        if year != expected_year:
            break
        try:
            labels, no_night_new = generators.generate_sge_year(
                source_data[year], expected_year=year
            )
        except ValueError:
            break
        holidays.update(labels)
        no_night.update(no_night_new)
        added_years.append(year)
        expected_year += 1
    if not added_years:
        return payload
    latest_year = max(added_years)
    return {
        **payload,
        "source": "国务院办公厅节假日安排（经 holiday-cn 数据源整理）；上金所休市日与节前无夜市按规则推导",
        "updated_at": today.isoformat(),
        "coverage": [str(coverage[0]), f"{latest_year}-12-31"],
        "holidays": {key: holidays[key] for key in sorted(holidays)},
        "no_night_session": sorted(no_night),
    }


def update_all(
    data_dir: Path,
    *,
    today: date,
    key_path: Path | None = None,
    dry_run: bool = False,
    markets: set[str] | None = None,
) -> list[str]:
    """Apply available updates and return the changed file names."""

    market_dir = data_dir / "market_calendars"
    target_year = today.year + 2
    changes: list[str] = []

    # SGE holidays (holiday-cn is a community mirror of the State Council
    # schedule; it matched the curated 2026/2027 data exactly in tests).
    holiday_path = data_dir / "holidays.json"
    if holiday_path.is_file() and (markets is None or "sge_holidays" in markets):
        payload = json.loads(holiday_path.read_text(encoding="utf-8"))
        current_end = date.fromisoformat(str(payload.get("coverage", ["", ""])[1])).year
        source_data: dict[str, dict[str, Any]] = {}
        for year in range(current_end + 1, target_year + 1):
            text = fetch_text(
                HOLIDAY_CN.format(year=year), timeout=20.0, optional=True
            )
            if text is None:
                break
            source_data[year] = json.loads(text)
        updated = _extend_holiday_calendar(payload, source_data, today)
        if updated != payload:
            parsed = parse_calendar_text(json.dumps(updated, ensure_ascii=False))
            if parsed.get("error"):
                raise RuntimeError(f"generated holidays.json invalid: {parsed['error']}")
            changes.append("holidays.json")
            if not dry_run:
                _write_json(holiday_path, updated)
                if key_path is not None:
                    _sign(holiday_path, key_path)

    # Market calendars.
    market_payloads: dict[str, dict[str, Any]] = {}
    for path in sorted(market_dir.glob("*.json")):
        market_payloads[path.stem] = json.loads(path.read_text(encoding="utf-8"))

    jpx_cache: dict[int, dict[date, dict[str, Any]]] | None = None
    mcx_cache: dict[int, dict[date, dict[str, Any]]] | None = None

    def get_jpx() -> dict[int, dict[date, dict[str, Any]]]:
        nonlocal jpx_cache
        if jpx_cache is None:
            jpx_cache = generators.parse_jpx_holiday_html(
                fetch_text(JPX_HOLIDAY_URL) or ""
            )
        return jpx_cache

    def get_mcx() -> dict[int, dict[date, dict[str, Any]]]:
        nonlocal mcx_cache
        if mcx_cache is None:
            mcx_cache = generators.parse_mcx_markdown(
                fetch_text(MCX_MARKDOWN_URL) or ""
            )
        return mcx_cache

    generators_by_market: dict[
        str, Callable[[int], dict[date, dict[str, Any]]]
    ] = {
        "lbma": generators.generate_lbma_exceptions,
        "dgcx": generators.generate_dgcx_exceptions,
        "ose": lambda year: get_jpx().get(year, {}),
        "mcx": lambda year: get_mcx().get(year, {}),
    }

    for market_id, payload in market_payloads.items():
        if markets is not None and market_id not in markets:
            continue
        generator = generators_by_market.get(market_id)
        if generator is None:
            continue
        end_year = date.fromisoformat(str(payload["coverage"][1])).year
        changed = False
        for year in range(end_year + 1, target_year + 1):
            generated = generator(year)
            if not generated:
                break
            if _merge_market_year(payload, year, generated, today):
                changed = True
        if not changed:
            continue
        candidate_text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        try:
            parse_market_calendar_text(candidate_text, expected_id=market_id)
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(
                f"generated market calendar {market_id} invalid: {exc}"
            ) from exc
        changes.append(f"market_calendars/{market_id}.json")
        if not dry_run:
            path = market_dir / f"{market_id}.json"
            _write_json(path, payload)
            if key_path is not None:
                _sign(path, key_path)
    return changes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--key", type=Path)
    parser.add_argument("--today", type=date.fromisoformat, default=date.today())
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--markets", help="comma-separated subset of market ids / sge_holidays")
    args = parser.parse_args(argv)
    if not args.dry_run and args.key is None:
        parser.error("--key is required unless --dry-run is used")
    markets = (
        {item.strip() for item in args.markets.split(",") if item.strip()}
        if args.markets
        else None
    )
    try:
        changes = update_all(
            args.data_dir,
            today=args.today,
            key_path=args.key,
            dry_run=args.dry_run,
            markets=markets,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"calendar data update failed: {exc}", file=sys.stderr)
        return 1
    if changes:
        print("updates prepared: " + ", ".join(changes))
    else:
        print("no updates available")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
