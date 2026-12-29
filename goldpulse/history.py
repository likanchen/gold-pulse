"""多日行情摘要与 CSV 导出（纯数据处理，便于测试）。"""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

from .settings import _atomic_write_text

MAX_DAILY_HISTORY_DAYS = 90
PRICE_HISTORY_VERSION = 1


def _clean_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not (number == number) or abs(number) == float("inf") or abs(number) > 1e9:
        return None
    return number


def _clean_entry(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    entry: dict[str, Any] = {}
    for key in ("open", "high", "low", "close"):
        value = _clean_float(raw.get(key))
        if value is None or value <= 0:
            return None
        entry[key] = round(value, 2)
    if entry["high"] < entry["low"]:
        entry["high"], entry["low"] = entry["low"], entry["high"]
    entry["open"] = min(max(entry["open"], entry["low"]), entry["high"])
    entry["close"] = min(max(entry["close"], entry["low"]), entry["high"])
    try:
        samples = max(0, int(raw.get("samples", 0)))
    except (TypeError, ValueError):
        samples = 0
    entry["samples"] = samples
    entry["first_time"] = str(raw.get("first_time", ""))[:16]
    entry["last_time"] = str(raw.get("last_time", ""))[:16]
    return entry


def load_daily_history(path: Path) -> dict[str, dict[str, Any]]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    days_raw = data.get("days") if isinstance(data, dict) else None
    if not isinstance(days_raw, dict):
        return {}
    days: dict[str, dict[str, Any]] = {}
    for day, raw in days_raw.items():
        if not isinstance(day, str) or len(day) != 10:
            continue
        entry = _clean_entry(raw)
        if entry is not None:
            days[day] = entry
    return dict(sorted(days.items())[-MAX_DAILY_HISTORY_DAYS:])


def record_daily_price(
    history: dict[str, dict[str, Any]],
    day: str,
    time_label: str,
    price: float,
    *,
    high: float | None = None,
    low: float | None = None,
) -> bool:
    """更新某天的 OHLC 摘要；返回是否有变化。"""

    day = str(day)[:10]
    value = _clean_float(price)
    if len(day) != 10 or value is None or value <= 0:
        return False
    day_high = _clean_float(high)
    day_low = _clean_float(low)
    if day_high is None or day_high < value:
        day_high = value
    if day_low is None or day_low > value:
        day_low = value
    existing = history.get(day)
    label = str(time_label)[:16]
    if existing is None:
        history[day] = {
            "open": round(value, 2),
            "high": round(day_high, 2),
            "low": round(day_low, 2),
            "close": round(value, 2),
            "samples": 1,
            "first_time": label,
            "last_time": label,
        }
    else:
        existing["high"] = round(max(float(existing["high"]), day_high), 2)
        existing["low"] = round(min(float(existing["low"]), day_low), 2)
        existing["samples"] = int(existing.get("samples", 0)) + 1
        previous_label = str(existing.get("last_time") or "")
        if not previous_label or label >= previous_label:
            existing["close"] = round(value, 2)
            existing["last_time"] = label
    for old_day in sorted(history)[:-MAX_DAILY_HISTORY_DAYS]:
        history.pop(old_day, None)
    return True


def save_daily_history(path: Path, history: dict[str, dict[str, Any]]) -> bool:
    payload = {
        "version": PRICE_HISTORY_VERSION,
        "days": dict(sorted(history.items())[-MAX_DAILY_HISTORY_DAYS:]),
    }
    try:
        _atomic_write_text(
            Path(path), json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        )
        return True
    except OSError:
        return False


def history_rows(history: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """按日期倒序返回带涨跌的历史摘要，供对话框展示。"""

    ordered = sorted(history.items())
    previous_close: float | None = None
    rows: list[dict[str, Any]] = []
    for day, raw in ordered:
        entry = _clean_entry(raw)
        if entry is None:
            continue
        if previous_close is None:
            change: float | None = None
            change_pct: float | None = None
        else:
            change = entry["close"] - previous_close
            change_pct = change / previous_close * 100.0 if previous_close else None
        rows.append(
            {
                "date": day,
                **entry,
                "change": change,
                "change_pct": change_pct,
            }
        )
        previous_close = entry["close"]
    return list(reversed(rows))


def export_price_history_csv(path: Path, history: dict[str, dict[str, Any]]) -> int:
    rows = list(reversed(history_rows(history)))
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            [
                "date",
                "open",
                "high",
                "low",
                "close",
                "samples",
                "first_time",
                "last_time",
                "change",
                "change_pct",
            ]
        )
        for row in rows:
            change = row.get("change")
            change_pct = row.get("change_pct")
            writer.writerow(
                [
                    row["date"],
                    f"{row['open']:.2f}",
                    f"{row['high']:.2f}",
                    f"{row['low']:.2f}",
                    f"{row['close']:.2f}",
                    row["samples"],
                    row["first_time"],
                    row["last_time"],
                    "" if change is None else f"{float(change):.2f}",
                    "" if change_pct is None else f"{float(change_pct):.2f}",
                ]
            )
    return len(rows)


def export_alert_history_csv(path: Path, alerts: list[dict[str, Any]]) -> int:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["time", "kind", "source", "price", "target", "pct", "muted"])
        count = 0
        for entry in alerts:
            if not isinstance(entry, dict):
                continue
            writer.writerow(
                [
                    entry.get("time", ""),
                    entry.get("kind", ""),
                    entry.get("source", ""),
                    entry.get("price", ""),
                    entry.get("target", ""),
                    entry.get("pct", ""),
                    "1" if entry.get("muted") else "0",
                ]
            )
            count += 1
    return count
