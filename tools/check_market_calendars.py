"""Pre-release coverage check for the bundled global market calendars.

Usage:
  py -3 tools/check_market_calendars.py
  py -3 tools/check_market_calendars.py --min-days 365 --as-of 2026-12-28

Exits non-zero when any connected market's coverage ends before
``as_of + min_days``.  This is intentionally a release gate rather than a
runtime check; the application itself shows coverage warnings in the UI.
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from goldpulse.global_markets import (  # noqa: E402
    list_markets,
    market_coverage_status,
    validate_market_calendars,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--min-days", type=int, default=365)
    parser.add_argument("--as-of", type=date.fromisoformat, default=date.today())
    args = parser.parse_args(argv)
    validate_market_calendars()
    required_end = args.as_of + timedelta(days=args.min_days)
    failures = 0
    for info in list_markets():
        market_id = str(info["id"])
        status = market_coverage_status(market_id, args.as_of)
        ok = status["days_left"] >= args.min_days
        if not ok:
            failures += 1
        print(
            f"{'OK' if ok else 'NEED'} {market_id:6s} "
            f"cover={status['coverage_start']}..{status['coverage_end']} "
            f"days_left={status['days_left']} level={status['level']} "
            f"updated={status['updated_at'] or 'missing'}"
        )
    if failures:
        print(
            f"\n{failures} market(s) do not cover through {required_end.isoformat()} "
            f"(as-of {args.as_of.isoformat()}, min-days {args.min_days})."
        )
        return 1
    print(
        f"\nAll {len(list_markets())} markets cover through {required_end.isoformat()}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
