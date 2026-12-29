"""上海黄金交易所法定节假日休市日历（数据文件：holidays.json）。

随包内置的 holidays.json 默认覆盖 2026–2027 年，来源于上金所年度休市安排公告
（2026 年度公告 2025-12-22，2027 年度公告 2026-12-21）。
可通过菜单导入更新的 holidays.json 覆盖内置日历（保存到 GOLDPULSE_HOME），
导入时会校验格式；日历过期或无效时在界面/诊断中明确提示，不再静默降级。
"""

from __future__ import annotations

import json
import logging
import hashlib
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

# 兼容旧导入：默认内置覆盖范围（导入用户日历后由 calendar_status() 报告实际范围）。
CALENDAR_EARLIEST = date(2026, 1, 1)
CALENDAR_LATEST = date(2027, 12, 31)

# 内置兜底（仅当 holidays.json 丢失/损坏时使用，保证程序仍能启动）。
_FALLBACK_RANGES: tuple[tuple[str, str, str], ...] = (
    ("2026-01-01", "2026-01-03", "2026 元旦"),
    ("2026-02-15", "2026-02-23", "2026 春节"),
    ("2026-04-04", "2026-04-06", "2026 清明节"),
    ("2026-05-01", "2026-05-05", "2026 劳动节"),
    ("2026-06-19", "2026-06-21", "2026 端午节"),
    ("2026-09-25", "2026-09-27", "2026 中秋节"),
    ("2026-10-01", "2026-10-07", "2026 国庆节"),
    ("2027-01-01", "2027-01-03", "2027 元旦"),
    ("2027-02-05", "2027-02-13", "2027 春节"),
    ("2027-04-03", "2027-04-05", "2027 清明节"),
    ("2027-05-01", "2027-05-05", "2027 劳动节"),
    ("2027-06-09", "2027-06-09", "2027 端午节"),
    ("2027-09-15", "2027-09-15", "2027 中秋节"),
    ("2027-10-01", "2027-10-07", "2027 国庆节"),
)
_FALLBACK_NO_NIGHT: tuple[str, ...] = (
    "2025-12-31",
    "2026-02-13",
    "2026-04-03",
    "2026-04-30",
    "2026-06-18",
    "2026-09-24",
    "2026-09-30",
    "2026-12-31",
    "2027-02-04",
    "2027-04-02",
    "2027-04-30",
    "2027-06-08",
    "2027-09-14",
    "2027-09-30",
)

HOLIDAY_NAMES: dict[date, str] = {}
NO_NIGHT_SESSION_DATES: frozenset[date] = frozenset()
CALENDAR_SOURCE = ""
CALENDAR_UPDATED = ""
CALENDAR_USER_OVERRIDE = False
CALENDAR_STALE_USER_OVERRIDE = False
CALENDAR_ERROR: str | None = None
CALENDAR_LOADED_FROM = "bundled"


def _date_span(start: str, end: str) -> list[date]:
    y1, m1, d1 = (int(part) for part in start.split("-"))
    y2, m2, d2 = (int(part) for part in end.split("-"))
    current, last = date(y1, m1, d1), date(y2, m2, d2)
    out: list[date] = []
    while current <= last:
        out.append(current)
        current += timedelta(days=1)
    return out


def _parse_iso_date(raw: Any, what: str) -> date:
    if not isinstance(raw, str) or len(raw) != 10:
        raise ValueError(f"{what} 不是 YYYY-MM-DD 日期")
    try:
        return date.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError(f"{what} 日期无效：{raw}") from exc


def parse_calendar_payload(payload: Any) -> dict[str, Any]:
    """校验并规范化节假日日历 JSON；无效时抛出 ValueError。"""

    if not isinstance(payload, dict):
        raise ValueError("日历必须是 JSON 对象")
    schema = payload.get("schema", 1)
    if schema != 1:
        raise ValueError(f"不支持的日历 schema：{schema!r}")
    coverage = payload.get("coverage")
    if not isinstance(coverage, list) or len(coverage) != 2:
        raise ValueError("coverage 必须为 [起始日期, 结束日期]")
    earliest = _parse_iso_date(coverage[0], "coverage 起始")
    latest = _parse_iso_date(coverage[1], "coverage 结束")
    if earliest > latest:
        raise ValueError("coverage 起始日期晚于结束日期")
    raw_holidays = payload.get("holidays")
    if not isinstance(raw_holidays, dict) or not raw_holidays:
        raise ValueError("holidays 必须是非空对象")
    if len(raw_holidays) > 2000:
        raise ValueError("holidays 条目过多")
    holidays: dict[date, str] = {}
    for raw_day, raw_name in raw_holidays.items():
        day = _parse_iso_date(raw_day, "holidays 键")
        if not isinstance(raw_name, str) or not raw_name.strip():
            raise ValueError(f"{raw_day} 的节假日名称无效")
        if len(raw_name.strip()) > 40:
            raise ValueError(f"{raw_day} 的节假日名称过长")
        holidays[day] = raw_name.strip()
    raw_no_night = payload.get("no_night_session", [])
    if not isinstance(raw_no_night, list) or len(raw_no_night) > 2000:
        raise ValueError("no_night_session 必须为日期数组")
    no_night = {_parse_iso_date(item, "no_night_session") for item in raw_no_night}
    source = payload.get("source", "用户导入的节假日日历")
    if not isinstance(source, str) or not source.strip():
        raise ValueError("source 必须是非空字符串")
    updated = payload.get("updated_at", "")
    if not isinstance(updated, str):
        raise ValueError("updated_at 必须为字符串")
    updated = updated.strip()[:40]
    if updated and not _normalize_updated_at(updated):
        raise ValueError("updated_at 必须为有效的 ISO 日期或日期时间")
    return {
        "source": source.strip()[:120],
        "updated_at": updated,
        "earliest": earliest,
        "latest": latest,
        "holidays": holidays,
        "no_night": frozenset(no_night),
    }


def parse_calendar_text(text: str) -> dict[str, Any]:
    if not isinstance(text, str) or len(text.encode("utf-8", errors="replace")) > 1_000_000:
        raise ValueError("日历文件过大或内容无效")
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"JSON 解析失败：{exc}") from exc
    return parse_calendar_payload(payload)


def _fallback_payload() -> dict[str, Any]:
    holidays: dict[str, str] = {}
    for start, end, name in _FALLBACK_RANGES:
        for day in _date_span(start, end):
            holidays[day.isoformat()] = name
    return {
        "schema": 1,
        "source": "内置兜底节假日日历",
        "updated_at": "",
        "coverage": ["2026-01-01", "2027-12-31"],
        "holidays": holidays,
        "no_night_session": list(_FALLBACK_NO_NIGHT),
    }


def _bundled_path() -> Path:
    candidates = [Path(__file__).resolve().parent / "holidays.json"]
    bundle_dir = getattr(sys, "_MEIPASS", None)
    if bundle_dir:
        candidates.append(Path(bundle_dir) / "goldpulse" / "holidays.json")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return candidates[0]


def _normalize_updated_at(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        if len(text) == 10:
            return date.fromisoformat(text).isoformat()
        normalized = text.replace("Z", "+00:00")
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return ""
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed.isoformat(timespec="seconds")


def calendar_order(updated_at: Any, latest: Any) -> tuple[str, str]:
    """Sortable freshness key for calendars (updated_at date, coverage end)."""

    updated = _normalize_updated_at(updated_at)
    if isinstance(latest, date):
        latest_text = latest.isoformat()
    else:
        raw = str(latest or "").strip()
        try:
            latest_text = date.fromisoformat(raw).isoformat()
        except ValueError:
            latest_text = raw
    if not updated:
        updated = latest_text
    return updated, latest_text


def normalized_calendar_bytes(text: str) -> bytes:
    """日历文本的规范化 UTF-8 字节（换行统一为 LF，避免 Windows 检出差异）。"""

    normalized = str(text).replace("\r\n", "\n").replace("\r", "\n")
    return normalized.encode("utf-8")


def normalized_calendar_sha256(text: str) -> str:
    return hashlib.sha256(normalized_calendar_bytes(text)).hexdigest()


def bundled_calendar_sha256() -> str:
    return normalized_calendar_sha256(_bundled_path().read_text(encoding="utf-8"))


def _apply_parsed(data: dict[str, Any], *, from_user: bool, loaded_from: str) -> None:
    global CALENDAR_EARLIEST, CALENDAR_LATEST
    global HOLIDAY_NAMES, NO_NIGHT_SESSION_DATES
    global CALENDAR_SOURCE, CALENDAR_UPDATED, CALENDAR_USER_OVERRIDE
    global CALENDAR_ERROR, CALENDAR_LOADED_FROM
    CALENDAR_EARLIEST = data["earliest"]
    CALENDAR_LATEST = data["latest"]
    HOLIDAY_NAMES = dict(data["holidays"])
    NO_NIGHT_SESSION_DATES = frozenset(data["no_night"])
    CALENDAR_SOURCE = data["source"]
    CALENDAR_UPDATED = data["updated_at"]
    CALENDAR_USER_OVERRIDE = bool(from_user)
    CALENDAR_ERROR = None
    CALENDAR_LOADED_FROM = loaded_from


def _load_bundled_data() -> tuple[dict[str, Any], str | None, str]:
    path = _bundled_path()
    try:
        return parse_calendar_text(path.read_text(encoding="utf-8")), None, "bundled"
    except Exception as exc:  # noqa: BLE001 - 数据文件损坏时用内置兜底，避免启动失败
        log.warning("内置节假日日历读取失败，使用兜底数据: %s", exc)
        return (
            parse_calendar_payload(_fallback_payload()),
            f"内置日历读取失败：{exc}",
            "fallback",
        )


def load_bundled_calendar() -> None:
    global CALENDAR_ERROR, CALENDAR_STALE_USER_OVERRIDE
    data, error, loaded_from = _load_bundled_data()
    _apply_parsed(data, from_user=False, loaded_from=loaded_from)
    CALENDAR_ERROR = error
    CALENDAR_STALE_USER_OVERRIDE = False


def reload_calendar(
    user_path: Path | None = None, *, prefer_newer: bool = False
) -> dict[str, Any]:
    """启动/导入后重新加载：优先校验用户日历，失败回退内置并记录错误。

    prefer_newer=True 用于启动：忽略比内置日历更旧的本地覆盖，避免旧覆盖
    遮蔽随程序升级带来的新日历；显式导入仍由调用方控制。
    """

    global CALENDAR_ERROR, CALENDAR_STALE_USER_OVERRIDE
    bundled_data, bundled_error, loaded_from = _load_bundled_data()
    _apply_parsed(bundled_data, from_user=False, loaded_from=loaded_from)
    CALENDAR_ERROR = bundled_error
    CALENDAR_STALE_USER_OVERRIDE = False
    if user_path is not None:
        path = Path(user_path)
        if path.is_file():
            try:
                data = parse_calendar_text(path.read_text(encoding="utf-8"))
            except Exception as exc:  # noqa: BLE001 - 用户文件无效时保留内置日历
                CALENDAR_ERROR = f"用户日历无效，已使用内置日历：{exc}"
                log.warning("%s", CALENDAR_ERROR)
            else:
                if prefer_newer and calendar_order(
                    data.get("updated_at"), data.get("latest")
                ) < calendar_order(
                    bundled_data.get("updated_at"), bundled_data.get("latest")
                ):
                    CALENDAR_STALE_USER_OVERRIDE = True
                    log.info(
                        "忽略比内置日历更旧的本机覆盖日历（%s vs %s）",
                        data.get("updated_at") or "未记录",
                        bundled_data.get("updated_at") or "未记录",
                    )
                else:
                    _apply_parsed(data, from_user=True, loaded_from="user")
    if CALENDAR_ERROR is None and CALENDAR_LOADED_FROM == "fallback":
        CALENDAR_ERROR = CALENDAR_ERROR or "内置日历数据损坏"
    return calendar_status()


def calendar_status(today: date | None = None) -> dict[str, Any]:
    current = today or date.today()
    return {
        "earliest": CALENDAR_EARLIEST,
        "latest": CALENDAR_LATEST,
        "source": CALENDAR_SOURCE,
        "updated_at": CALENDAR_UPDATED,
        "holiday_count": len(HOLIDAY_NAMES),
        "no_night_count": len(NO_NIGHT_SESSION_DATES),
        "user_override": CALENDAR_USER_OVERRIDE,
        "stale_user_override": CALENDAR_STALE_USER_OVERRIDE,
        "loaded_from": CALENDAR_LOADED_FROM,
        "error": CALENDAR_ERROR,
        "expired": current > CALENDAR_LATEST,
        "covers_today": CALENDAR_EARLIEST <= current <= CALENDAR_LATEST,
        "today": current.isoformat(),
    }


def is_trading_holiday(day: date) -> bool:
    return day in HOLIDAY_NAMES


def trading_holiday_name(day: date) -> str | None:
    return HOLIDAY_NAMES.get(day)


def is_no_night_session(day: date) -> bool:
    return day in NO_NIGHT_SESSION_DATES


def calendar_covers(day: date) -> bool:
    return CALENDAR_EARLIEST <= day <= CALENDAR_LATEST


load_bundled_calendar()
