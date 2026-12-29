"""Independent exchange calendar data layer for major gold markets.

Each exchange has its own JSON file under ``market_calendars/``.  The layer
keeps market sessions, timezone/DST rules and date-specific exceptions separate
from the existing Shanghai Gold Exchange holiday calendar used by the rest of
GoldPulse.
"""

from __future__ import annotations

import json
import logging
import re
import sys
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1
WEEKDAY_KEYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_MARKET_ID_RE = re.compile(r"^[a-z0-9_]+$")
_OVERRIDE_DIR: Path | None = None


class MarketCalendarError(ValueError):
    """Raised when a market calendar file is invalid or unavailable."""


@dataclass(frozen=True)
class _SessionTemplate:
    session_id: str
    label: str
    open_minutes: int
    close_minutes: int
    close_us_dst_minutes: int | None = None
    open_us_dst_minutes: int | None = None


@dataclass(frozen=True)
class _AuctionTemplate:
    auction_id: str
    label: str
    minute: int


@dataclass
class _Market:
    market_id: str
    name: str
    exchange: str
    country: str
    kind: str
    timezone_name: str
    tz_rule: str
    standard_offset_minutes: int
    dst_offset_minutes: int
    coverage_start: date
    coverage_end: date
    updated_at: str
    source: str
    source_urls: list[str]
    notes: str
    display_order: int
    weekly: dict[int, list[_SessionTemplate]]
    exceptions: dict[date, dict[str, Any]]
    weekly_versions: tuple[tuple[date, dict[int, list[_SessionTemplate]]], ...] = ()
    auction_times: tuple[_AuctionTemplate, ...] = ()
    auction_weekdays: frozenset[int] = frozenset()
    own_order: tuple[str, str, str] = ("", "", "")


@dataclass(frozen=True)
class _SessionWindow:
    session_id: str
    label: str
    start_utc: datetime
    end_utc: datetime
    source_date: date


@dataclass(frozen=True)
class MarketEvent:
    market_id: str
    market_name: str
    event_type: str
    time_utc: datetime
    session_id: str
    session_label: str

    def to_dict(self) -> dict[str, str]:
        return {
            "market_id": self.market_id,
            "market_name": self.market_name,
            "event_type": self.event_type,
            "time": self.time_utc.isoformat(),
            "session_id": self.session_id,
            "session_label": self.session_label,
        }


@dataclass(frozen=True)
class MarketStatus:
    market_id: str
    name: str
    exchange: str
    country: str
    kind: str
    timezone_name: str
    local_datetime: datetime
    covered: bool
    status: str
    session_id: str | None = None
    session_label: str = ""
    session_date: date | None = None
    holiday_name: str = ""
    next_change: datetime | None = None
    coverage_start: date | None = None
    coverage_end: date | None = None
    source: str = ""
    updated_at: str = ""

    @property
    def is_open(self) -> bool:
        return self.status == "open"

    def to_dict(self) -> dict[str, Any]:
        return {
            "market_id": self.market_id,
            "name": self.name,
            "exchange": self.exchange,
            "country": self.country,
            "kind": self.kind,
            "timezone": self.timezone_name,
            "local_datetime": self.local_datetime.isoformat(sep=" "),
            "covered": self.covered,
            "status": self.status,
            "session_id": self.session_id,
            "session_label": self.session_label,
            "session_date": self.session_date.isoformat() if self.session_date else None,
            "holiday_name": self.holiday_name,
            "next_change": self.next_change.isoformat() if self.next_change else None,
            "coverage_start": self.coverage_start.isoformat() if self.coverage_start else None,
            "coverage_end": self.coverage_end.isoformat() if self.coverage_end else None,
            "source": self.source,
            "updated_at": self.updated_at,
        }


def _calendar_dir() -> Path:
    candidates = [Path(__file__).resolve().parent / "market_calendars"]
    bundle_dir = getattr(sys, "_MEIPASS", None)
    if bundle_dir:
        candidates.append(Path(bundle_dir) / "goldpulse" / "market_calendars")
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    raise MarketCalendarError("找不到全局市场日历数据目录")


def _market_ids() -> list[str]:
    try:
        return sorted(path.stem for path in _calendar_dir().glob("*.json"))
    except OSError as exc:
        raise MarketCalendarError(f"无法读取全局市场日历目录：{exc}") from exc


def configure_market_override_dir(path: Path | None) -> None:
    """Set the per-user directory containing downloaded market calendar overrides."""

    global _OVERRIDE_DIR
    _OVERRIDE_DIR = Path(path) if path is not None else None
    clear_market_cache()


def _override_path(market_id: str) -> Path | None:
    if _OVERRIDE_DIR is None:
        return None
    candidate = _OVERRIDE_DIR / f"{market_id}.json"
    return candidate if candidate.is_file() else None


def has_market_override(market_id: str) -> bool:
    """Return whether a downloaded local override exists for this market."""

    return _override_path(market_id) is not None


def available_market_ids() -> list[str]:
    return _market_ids()


@lru_cache(maxsize=None)
def _read_json_file(path_text: str) -> dict[str, Any]:
    path = Path(path_text)
    if not path.is_file():
        raise MarketCalendarError(f"找不到市场日历文件：{path.name}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise MarketCalendarError(f"读取 {path.name} 失败：{exc}") from exc
    if not isinstance(payload, dict):
        raise MarketCalendarError(f"{path.name} 顶层必须为对象")
    return payload


def clear_market_cache() -> None:
    _read_json_file.cache_clear()


def _parse_hhmm(value: Any, *, allow_24: bool = False) -> int:
    if not isinstance(value, str):
        raise MarketCalendarError(f"时间必须为 HH:MM 字符串：{value!r}")
    match = re.fullmatch(r"(\d{1,2}):(\d{2})", value.strip())
    if not match:
        raise MarketCalendarError(f"时间格式无效：{value!r}")
    hours, minutes = int(match.group(1)), int(match.group(2))
    if minutes > 59:
        raise MarketCalendarError(f"分钟无效：{value!r}")
    if hours == 24 and minutes == 0 and allow_24:
        return 24 * 60
    if not (0 <= hours < 24):
        raise MarketCalendarError(f"小时无效：{value!r}")
    return hours * 60 + minutes


def _parse_date(value: Any, what: str) -> date:
    if not isinstance(value, str):
        raise MarketCalendarError(f"{what} 必须为 YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise MarketCalendarError(f"{what} 日期无效：{value!r}") from exc


def _parse_session(raw: Any, context: str) -> _SessionTemplate:
    if not isinstance(raw, dict):
        raise MarketCalendarError(f"{context} 必须为对象")
    session_id = raw.get("id")
    if not isinstance(session_id, str) or not session_id.strip():
        raise MarketCalendarError(f"{context} 缺少 id")
    open_minutes = _parse_hhmm(raw.get("open"))
    close_minutes = _parse_hhmm(raw.get("close"), allow_24=True)
    close_dst_raw = raw.get("close_us_dst")
    close_us_dst = (
        _parse_hhmm(close_dst_raw, allow_24=True)
        if close_dst_raw is not None
        else None
    )
    open_dst_raw = raw.get("open_us_dst")
    open_us_dst = (
        _parse_hhmm(open_dst_raw) if open_dst_raw is not None else None
    )
    label = raw.get("label", session_id)
    if not isinstance(label, str) or not label.strip():
        raise MarketCalendarError(f"{context} 的 label 无效")
    return _SessionTemplate(
        session_id=session_id.strip(),
        label=label.strip(),
        open_minutes=open_minutes,
        close_minutes=close_minutes,
        close_us_dst_minutes=close_us_dst,
        open_us_dst_minutes=open_us_dst,
    )


def _us_dst_bounds(year: int) -> tuple[date, date]:
    def nth_sunday(month: int, n: int) -> date:
        first = date(year, month, 1)
        return first + timedelta(days=(6 - first.weekday()) % 7 + 7 * (n - 1))

    return nth_sunday(3, 2), nth_sunday(11, 1)


def _us_dst_active_date(day: date) -> bool:
    start, end = _us_dst_bounds(day.year)
    return start <= day < end


def _last_weekday(year: int, month: int, weekday: int) -> date:
    if month == 12:
        last = date(year + 1, 1, 1) - timedelta(days=1)
    else:
        last = date(year, month + 1, 1) - timedelta(days=1)
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def _eu_dst_bounds(year: int) -> tuple[date, date]:
    return _last_weekday(year, 3, 6), _last_weekday(year, 10, 6)


def _eu_dst_active_date(day: date) -> bool:
    start, end = _eu_dst_bounds(day.year)
    return start <= day < end


def _local_offset_minutes(market: _Market, local_dt: datetime) -> int:
    if market.tz_rule == "us" and _us_dst_active_date(local_dt.date()):
        return market.dst_offset_minutes
    if market.tz_rule == "eu" and _eu_dst_active_date(local_dt.date()):
        return market.dst_offset_minutes
    return market.standard_offset_minutes


def _local_to_utc(market: _Market, local_dt: datetime) -> datetime:
    offset = _local_offset_minutes(market, local_dt)
    return (local_dt - timedelta(minutes=offset)).replace(tzinfo=timezone.utc)


def _utc_to_local(market: _Market, utc_dt: datetime) -> datetime:
    offset = market.standard_offset_minutes
    if market.tz_rule == "us":
        start_date, end_date = _us_dst_bounds(utc_dt.year)
        start_utc = datetime.combine(start_date, time(2, 0)) - timedelta(
            minutes=market.standard_offset_minutes
        )
        start_utc = start_utc.replace(tzinfo=timezone.utc)
        end_utc = datetime.combine(end_date, time(2, 0)) - timedelta(
            minutes=market.dst_offset_minutes
        )
        end_utc = end_utc.replace(tzinfo=timezone.utc)
        if start_utc <= utc_dt < end_utc:
            offset = market.dst_offset_minutes
    elif market.tz_rule == "eu":
        start_date, end_date = _eu_dst_bounds(utc_dt.year)
        start_utc = datetime.combine(start_date, time(1, 0)).replace(
            tzinfo=timezone.utc
        )
        end_utc = datetime.combine(end_date, time(1, 0)).replace(
            tzinfo=timezone.utc
        )
        if start_utc <= utc_dt < end_utc:
            offset = market.dst_offset_minutes
    return utc_dt.replace(tzinfo=None) + timedelta(minutes=offset)


def _merge_contiguous_windows(
    windows: list[_SessionWindow],
) -> list[_SessionWindow]:
    ordered = sorted(windows, key=lambda item: (item.start_utc, item.end_utc))
    merged: list[_SessionWindow] = []
    for window in ordered:
        if merged and window.start_utc <= merged[-1].end_utc:
            previous = merged[-1]
            if window.end_utc > previous.end_utc:
                merged[-1] = _SessionWindow(
                    session_id=previous.session_id,
                    label=previous.label,
                    start_utc=previous.start_utc,
                    end_utc=window.end_utc,
                    source_date=previous.source_date,
                )
            continue
        merged.append(window)
    return merged


def _sge_dynamic_payload(raw: dict[str, Any]) -> dict[str, Any]:
    from . import trading_calendar as tc

    if not tc.HOLIDAY_NAMES:
        tc.load_bundled_calendar()
    coverage_start = tc.CALENDAR_EARLIEST
    coverage_end = tc.CALENDAR_LATEST
    exceptions: dict[str, dict[str, Any]] = {}
    for day, label in tc.HOLIDAY_NAMES.items():
        if coverage_start <= day <= coverage_end:
            exceptions[day.isoformat()] = {
                "name": str(label),
                "closed": True,
            }
    for day in tc.NO_NIGHT_SESSION_DATES:
        if not (coverage_start <= day <= coverage_end):
            continue
        if day.isoformat() in exceptions:
            continue
        exceptions[day.isoformat()] = {
            "name": "无夜市交易",
            "closed_sessions": ["night"],
        }
    payload = dict(raw)
    payload["coverage"] = [
        coverage_start.isoformat(),
        coverage_end.isoformat(),
    ]
    payload["source"] = tc.CALENDAR_SOURCE
    payload["updated_at"] = (
        str(tc.CALENDAR_UPDATED or "").strip()
        or tc.CALENDAR_LATEST.isoformat()
    )
    payload["exceptions"] = exceptions
    return payload


def _freshness_text(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        if len(text) == 10:
            return date.fromisoformat(text).isoformat()
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
        return parsed.isoformat(timespec="seconds")
    except ValueError:
        return ""


def _market_payload_order(raw: dict[str, Any]) -> tuple[str, str, str]:
    coverage = raw.get("coverage")
    coverage_end = ""
    if isinstance(coverage, list) and len(coverage) == 2:
        coverage_end = _freshness_text(coverage[1])
    versions = raw.get("schedule_versions")
    last_version = ""
    if isinstance(versions, list) and versions:
        last_item = versions[-1]
        if isinstance(last_item, dict):
            last_version = _freshness_text(last_item.get("effective_from"))
    updated = _freshness_text(raw.get("updated_at"))
    if not updated:
        updated = coverage_end
    return updated, coverage_end, last_version


def market_order(info: dict[str, Any]) -> tuple[str, str, str]:
    """Public freshness key for a market metadata mapping."""

    return _market_payload_order(info)


def market_file_order(market_id: str) -> tuple[str, str, str]:
    """Freshness of the selected raw sge/market file, not dynamic display metadata."""

    return _build_market(market_id).own_order


def _build_market(market_id: str) -> _Market:
    if not _MARKET_ID_RE.match(market_id):
        raise MarketCalendarError("市场标识格式无效")
    candidates: list[Path] = []
    override = _override_path(market_id)
    if override is not None:
        candidates.append(override)
    candidates.append(_calendar_dir() / f"{market_id}.json")
    last_error: Exception | None = None
    parsed_candidates: list[tuple[tuple[str, str, str], _Market, Path]] = []
    for path in candidates:
        if not path.is_file():
            last_error = MarketCalendarError(f"未知市场日历：{market_id}")
            continue
        try:
            raw = _read_json_file(str(path))
            own_order = _market_payload_order(raw)
            if raw.get("holiday_provider") == "sge_calendar":
                raw = _sge_dynamic_payload(raw)
            market = _parse_market_payload(raw, market_id)
            market.own_order = own_order
            parsed_candidates.append((own_order, market, path))
        except MarketCalendarError as exc:
            last_error = exc
            if path != candidates[-1]:
                log.warning("本机市场日历覆盖无效，回退内置文件: %s", path)
            else:
                log.warning("内置市场日历文件无效: %s", path)
            continue
    if not parsed_candidates:
        raise last_error or MarketCalendarError(f"未知市场日历：{market_id}")
    if len(parsed_candidates) > 1:
        parsed_candidates.sort(key=lambda item: item[0], reverse=True)
        winner_order, winner, winner_path = parsed_candidates[0]
        if winner_path != candidates[-1]:
            log.info("使用比内置文件更新的本机市场日历: %s", winner_path)
        else:
            for _order, _market, other_path in parsed_candidates[1:]:
                if other_path != candidates[-1]:
                    log.info(
                        "忽略比内置文件更旧的本机市场日历: %s", other_path
                    )
        return winner
    return parsed_candidates[0][1]


def parse_market_calendar_text(
    text: str, *, expected_id: str | None = None
) -> dict[str, Any]:
    """Validate arbitrary market-calendar JSON text and return its metadata."""

    if not isinstance(text, str) or len(text.encode("utf-8", errors="replace")) > 512_000:
        raise MarketCalendarError("市场日历文件过大或内容无效")
    try:
        payload = json.loads(text)
    except ValueError as exc:
        raise MarketCalendarError(f"JSON 解析失败：{exc}") from exc
    if not isinstance(payload, dict):
        raise MarketCalendarError("市场日历顶层必须为对象")
    market_id = expected_id or payload.get("id")
    if not isinstance(market_id, str) or not _MARKET_ID_RE.match(market_id):
        raise MarketCalendarError("市场日历缺少有效 id")
    market = _parse_market_payload(payload, market_id)
    return _market_info(market)


def _require_text(raw: dict[str, Any], key: str, context: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value.strip():
        raise MarketCalendarError(f"{context}: {key} 无效")
    return value.strip()


def _parse_weekly_template(
    raw_weekly: Any, context: str
) -> dict[int, list[_SessionTemplate]]:
    if not isinstance(raw_weekly, dict):
        raise MarketCalendarError(f"{context} 必须为对象")
    weekly: dict[int, list[_SessionTemplate]] = {}
    for index, key in enumerate(WEEKDAY_KEYS):
        sessions: list[_SessionTemplate] = []
        raw_sessions = raw_weekly.get(key, [])
        if not isinstance(raw_sessions, list):
            raise MarketCalendarError(f"{context}.{key} 必须为数组")
        for session_index, raw_session in enumerate(raw_sessions):
            session = _parse_session(
                raw_session, f"{context}.{key}[{session_index}]"
            )
            if any(existing.session_id == session.session_id for existing in sessions):
                raise MarketCalendarError(f"{context}: {key} 会话 id 重复")
            sessions.append(session)
        weekly[index] = sessions
    return weekly


def _templates_for_date(
    weekly: dict[int, list[_SessionTemplate]],
    versions: tuple[tuple[date, dict[int, list[_SessionTemplate]]], ...],
    day: date,
) -> list[_SessionTemplate]:
    templates = weekly
    for effective_from, version in versions:
        if effective_from <= day:
            templates = version
        else:
            break
    return templates.get(day.weekday(), [])


def _parse_market_payload(raw: dict[str, Any], market_id: str) -> _Market:
    context = market_id
    if raw.get("schema") != SCHEMA_VERSION:
        raise MarketCalendarError(f"{context}: schema 必须为 {SCHEMA_VERSION}")
    actual_id = raw.get("id")
    if actual_id != market_id:
        raise MarketCalendarError(f"{context}: id 与文件名不一致")
    name = _require_text(raw, "name", context)
    exchange = _require_text(raw, "exchange", context)
    country = _require_text(raw, "country", context)
    source = _require_text(raw, "source", context)
    updated_at = _require_text(raw, "updated_at", context)
    updated_at = _freshness_text(updated_at)
    if not updated_at:
        raise MarketCalendarError(f"{context}: updated_at 必须为有效的 ISO 日期")
    timezone_payload = raw.get("timezone")
    if not isinstance(timezone_payload, dict):
        raise MarketCalendarError(f"{context}: 缺少 timezone 对象")
    timezone_name = _require_text(timezone_payload, "name", f"{context}.timezone")
    tz_rule = timezone_payload.get("rule", "fixed")
    if tz_rule not in ("fixed", "us", "eu"):
        raise MarketCalendarError(f"{context}: 不支持的时区规则 {tz_rule!r}")
    standard_offset = timezone_payload.get("standard_offset_minutes")
    dst_offset = timezone_payload.get("dst_offset_minutes", standard_offset)
    if (
        not isinstance(standard_offset, int)
        or isinstance(standard_offset, bool)
        or not isinstance(dst_offset, int)
        or isinstance(dst_offset, bool)
    ):
        raise MarketCalendarError(f"{context}: 时区偏移必须为整数分钟")
    if tz_rule in ("us", "eu") and dst_offset <= standard_offset:
        raise MarketCalendarError(f"{context}: 夏令时偏移必须大于标准时间偏移")
    coverage = raw.get("coverage")
    if not isinstance(coverage, list) or len(coverage) != 2:
        raise MarketCalendarError(f"{context}: coverage 必须为两个日期")
    coverage_start = _parse_date(coverage[0], f"{context}.coverage[0]")
    coverage_end = _parse_date(coverage[1], f"{context}.coverage[1]")
    if coverage_start > coverage_end:
        raise MarketCalendarError(f"{context}: coverage 起止日期颠倒")
    kind = raw.get("kind", "exchange")
    if kind not in ("exchange", "benchmark"):
        raise MarketCalendarError(f"{context}: 不支持的市场类型 {kind!r}")
    weekly: dict[int, list[_SessionTemplate]] = {
        index: [] for index in range(7)
    }
    weekly_versions: tuple[
        tuple[date, dict[int, list[_SessionTemplate]]], ...
    ] = ()
    auction_times: tuple[_AuctionTemplate, ...] = ()
    auction_weekdays: frozenset[int] = frozenset()
    if kind == "benchmark":
        raw_auctions = raw.get("auction_times")
        if not isinstance(raw_auctions, list) or not raw_auctions:
            raise MarketCalendarError(f"{context}: benchmark 缺少 auction_times")
        parsed_auctions: list[_AuctionTemplate] = []
        for index, item in enumerate(raw_auctions):
            if not isinstance(item, dict):
                raise MarketCalendarError(
                    f"{context}.auction_times[{index}] 必须为对象"
                )
            auction_id = item.get("id")
            if not isinstance(auction_id, str) or not auction_id.strip():
                raise MarketCalendarError(
                    f"{context}.auction_times[{index}] 缺少 id"
                )
            label = item.get("label", auction_id)
            if not isinstance(label, str) or not label.strip():
                raise MarketCalendarError(
                    f"{context}.auction_times[{index}] label 无效"
                )
            minute = _parse_hhmm(item.get("time"))
            if any(a.auction_id == auction_id.strip() for a in parsed_auctions):
                raise MarketCalendarError(f"{context}: auction id 重复")
            parsed_auctions.append(
                _AuctionTemplate(auction_id.strip(), label.strip(), minute)
            )
        auction_times = tuple(parsed_auctions)
        raw_days = raw.get("auction_days", ["mon", "tue", "wed", "thu", "fri"])
        if (
            not isinstance(raw_days, list)
            or not raw_days
            or any(day not in WEEKDAY_KEYS for day in raw_days)
        ):
            raise MarketCalendarError(f"{context}: auction_days 无效")
        auction_weekdays = frozenset(WEEKDAY_KEYS.index(day) for day in raw_days)
    else:
        raw_weekly = raw.get("weekly")
        if not isinstance(raw_weekly, dict):
            raise MarketCalendarError(f"{context}: 缺少 weekly")
        weekly = _parse_weekly_template(raw_weekly, f"{context}.weekly")
        raw_versions = raw.get("schedule_versions", [])
        if not isinstance(raw_versions, list):
            raise MarketCalendarError(f"{context}: schedule_versions 必须为数组")
        parsed_versions: list[
            tuple[date, dict[int, list[_SessionTemplate]]]
        ] = []
        for index, item in enumerate(raw_versions):
            if not isinstance(item, dict):
                raise MarketCalendarError(
                    f"{context}.schedule_versions[{index}] 必须为对象"
                )
            effective_from = _parse_date(
                item.get("effective_from"),
                f"{context}.schedule_versions[{index}].effective_from",
            )
            if not (coverage_start <= effective_from <= coverage_end):
                raise MarketCalendarError(
                    f"{context}: schedule_versions 生效日期超出 coverage"
                )
            if any(existing == effective_from for existing, _ in parsed_versions):
                raise MarketCalendarError(
                    f"{context}: schedule_versions 生效日期重复"
                )
            parsed_versions.append(
                (
                    effective_from,
                    _parse_weekly_template(
                        item.get("weekly"),
                        f"{context}.schedule_versions[{index}].weekly",
                    ),
                )
            )
        weekly_versions = tuple(sorted(parsed_versions, key=lambda pair: pair[0]))
    raw_exceptions = raw.get("exceptions", {})
    if not isinstance(raw_exceptions, dict):
        raise MarketCalendarError(f"{context}: exceptions 必须为对象")
    exceptions: dict[date, dict[str, Any]] = {}
    for raw_day, item in raw_exceptions.items():
        day = _parse_date(raw_day, f"{context}.exceptions 日期")
        if not (coverage_start <= day <= coverage_end):
            raise MarketCalendarError(f"{context}: 例外日期超出 coverage：{raw_day}")
        if not isinstance(item, dict):
            raise MarketCalendarError(f"{context}.{raw_day} 例外必须为对象")
        name = item.get("name", "")
        if not isinstance(name, str):
            raise MarketCalendarError(f"{context}.{raw_day} name 无效")
        closed = item.get("closed", False)
        if not isinstance(closed, bool):
            raise MarketCalendarError(f"{context}.{raw_day} closed 必须为布尔值")
        if kind == "benchmark":
            session_ids = {auction.auction_id for auction in auction_times}
        else:
            session_ids = {
                session.session_id
                for session in _templates_for_date(
                    weekly, weekly_versions, day
                )
            }
        closed_sessions = item.get("closed_sessions", [])
        if not isinstance(closed_sessions, list) or any(
            not isinstance(value, str) for value in closed_sessions
        ):
            raise MarketCalendarError(f"{context}.{raw_day} closed_sessions 无效")
        if any(value not in session_ids for value in closed_sessions):
            raise MarketCalendarError(
                f"{context}.{raw_day} closed_sessions 引用了不存在的会话"
            )
        overrides = item.get("session_overrides", {})
        if not isinstance(overrides, dict):
            raise MarketCalendarError(f"{context}.{raw_day} session_overrides 无效")
        if kind == "benchmark" and overrides:
            raise MarketCalendarError(
                f"{context}.{raw_day}: benchmark 不支持 session_overrides"
            )
        for session_id, override in overrides.items():
            if session_id not in session_ids or not isinstance(override, dict):
                raise MarketCalendarError(
                    f"{context}.{raw_day} 会话覆盖无效：{session_id}"
                )
            if "closed" in override and not isinstance(override["closed"], bool):
                raise MarketCalendarError(f"{context}.{raw_day} 覆盖 closed 无效")
            for key in ("open", "close"):
                if key in override:
                    _parse_hhmm(override[key], allow_24=(key == "close"))
        exceptions[day] = {
            "name": name.strip(),
            "closed": closed,
            "closed_sessions": tuple(closed_sessions),
            "session_overrides": overrides,
        }
    source_urls = raw.get("source_urls", [])
    if not isinstance(source_urls, list) or any(
        not isinstance(url, str) for url in source_urls
    ):
        raise MarketCalendarError(f"{context}: source_urls 无效")
    notes = raw.get("notes", "")
    if not isinstance(notes, str):
        raise MarketCalendarError(f"{context}: notes 无效")
    display_order = raw.get("display_order", 100)
    if not isinstance(display_order, int) or isinstance(display_order, bool):
        raise MarketCalendarError(f"{context}: display_order 无效")
    return _Market(
        market_id=actual_id,
        name=name,
        exchange=exchange,
        country=country,
        kind=kind,
        timezone_name=timezone_name,
        tz_rule=tz_rule,
        standard_offset_minutes=int(standard_offset),
        dst_offset_minutes=int(dst_offset),
        coverage_start=coverage_start,
        coverage_end=coverage_end,
        updated_at=updated_at,
        source=source,
        source_urls=source_urls,
        notes=notes.strip(),
        display_order=display_order,
        weekly=weekly,
        exceptions=exceptions,
        weekly_versions=weekly_versions,
        auction_times=auction_times,
        auction_weekdays=auction_weekdays,
    )


def _windows_for_date(market: _Market, local_date: date) -> list[_SessionWindow]:
    if not (market.coverage_start <= local_date <= market.coverage_end):
        return []
    exception = market.exceptions.get(local_date, {})
    if exception.get("closed"):
        return []
    closed_sessions = set(exception.get("closed_sessions", ()))
    overrides = exception.get("session_overrides", {})
    windows: list[_SessionWindow] = []
    for template in _templates_for_date(
        market.weekly, market.weekly_versions, local_date
    ):
        if template.session_id in closed_sessions:
            continue
        override = overrides.get(template.session_id, {})
        if override.get("closed"):
            continue
        if "open" in override:
            open_minutes = _parse_hhmm(override["open"])
        elif (
            template.open_us_dst_minutes is not None
            and _us_dst_active_date(local_date)
        ):
            open_minutes = template.open_us_dst_minutes
        else:
            open_minutes = template.open_minutes
        if "close" in override:
            close_minutes = _parse_hhmm(override["close"], allow_24=True)
        elif (
            template.close_us_dst_minutes is not None
            and _us_dst_active_date(local_date)
        ):
            close_minutes = template.close_us_dst_minutes
        else:
            close_minutes = template.close_minutes
        if close_minutes == open_minutes:
            continue
        start_local = datetime.combine(local_date, time(0)) + timedelta(
            minutes=open_minutes
        )
        end_local = datetime.combine(local_date, time(0)) + timedelta(
            minutes=close_minutes
        )
        if close_minutes < open_minutes:
            end_local += timedelta(days=1)
        windows.append(
            _SessionWindow(
                session_id=template.session_id,
                label=template.label,
                start_utc=_local_to_utc(market, start_local),
                end_utc=_local_to_utc(market, end_local),
                source_date=local_date,
            )
        )
    return windows


def _to_utc(when: datetime | None) -> datetime:
    if when is None:
        return datetime.now(timezone.utc)
    if when.tzinfo is None:
        return when.replace(tzinfo=timezone.utc)
    return when.astimezone(timezone.utc)


def _market_info(market: _Market) -> dict[str, Any]:
    info: dict[str, Any] = {
        "id": market.market_id,
        "name": market.name,
        "exchange": market.exchange,
        "country": market.country,
        "kind": market.kind,
        "timezone": market.timezone_name,
        "timezone_rule": market.tz_rule,
        "coverage": [
            market.coverage_start.isoformat(),
            market.coverage_end.isoformat(),
        ],
        "updated_at": market.updated_at,
        "source": market.source,
        "source_urls": list(market.source_urls),
        "notes": market.notes,
        "exception_count": len(market.exceptions),
    }
    if market.kind == "benchmark":
        info["auction_times"] = [
            {
                "id": auction.auction_id,
                "label": auction.label,
                "time": f"{auction.minute // 60:02d}:{auction.minute % 60:02d}",
            }
            for auction in market.auction_times
        ]
        info["auction_days"] = [
            WEEKDAY_KEYS[index] for index in sorted(market.auction_weekdays)
        ]
    if market.weekly_versions:
        info["schedule_versions"] = [
            effective.isoformat()
            for effective, _weekly in market.weekly_versions
        ]
    return info


def list_markets() -> list[dict[str, Any]]:
    markets: list[tuple[int, str, _Market]] = []
    for market_id in _market_ids():
        try:
            market = _build_market(market_id)
        except MarketCalendarError:
            raise
        markets.append((market.display_order, market.market_id, market))
    markets.sort(key=lambda item: (item[0], item[1]))
    return [_market_info(market) for _order, _id, market in markets]


def market_info(market_id: str) -> dict[str, Any]:
    return _market_info(_build_market(market_id))


def _status_for(
    market: _Market, when_utc: datetime, *, now_scan_days: int = 21
) -> MarketStatus:
    local_dt = _utc_to_local(market, when_utc)
    local_date = local_dt.date()
    if local_date < market.coverage_start:
        return MarketStatus(
            market_id=market.market_id,
            name=market.name,
            exchange=market.exchange,
            country=market.country,
            kind=market.kind,
            timezone_name=market.timezone_name,
            local_datetime=local_dt,
            covered=False,
            status="unknown",
            coverage_start=market.coverage_start,
            coverage_end=market.coverage_end,
            source=market.source,
            updated_at=market.updated_at,
        )
    if local_date > market.coverage_end:
        return MarketStatus(
            market_id=market.market_id,
            name=market.name,
            exchange=market.exchange,
            country=market.country,
            kind=market.kind,
            timezone_name=market.timezone_name,
            local_datetime=local_dt,
            covered=False,
            status="expired",
            coverage_start=market.coverage_start,
            coverage_end=market.coverage_end,
            source=market.source,
            updated_at=market.updated_at,
        )
    if market.kind == "benchmark":
        exception = market.exceptions.get(local_date, {})
        closed_today = (
            bool(exception.get("closed"))
            or local_date.weekday() not in market.auction_weekdays
        )
        open_auction_ids = {
            auction.auction_id
            for auction in market.auction_times
            if auction.auction_id not in set(exception.get("closed_sessions", ()))
        }
        if not open_auction_ids:
            closed_today = True
        next_auction = _next_auction_after(market, when_utc, local_date)
        return MarketStatus(
            market_id=market.market_id,
            name=market.name,
            exchange=market.exchange,
            country=market.country,
            kind=market.kind,
            timezone_name=market.timezone_name,
            local_datetime=local_dt,
            covered=True,
            status="closed" if closed_today else "benchmark",
            session_label="" if closed_today else "场外基准定价（非交易所开闭市）",
            holiday_name=str(exception.get("name", "")),
            next_change=next_auction,
            coverage_start=market.coverage_start,
            coverage_end=market.coverage_end,
            source=market.source,
            updated_at=market.updated_at,
        )
    windows: list[_SessionWindow] = []
    for delta in (-1, 0, 1):
        windows.extend(_windows_for_date(market, local_date + timedelta(days=delta)))
    current = next(
        (
            window
            for window in windows
            if window.start_utc <= when_utc < window.end_utc
        ),
        None,
    )
    if current is not None:
        merged = _merge_contiguous_windows(windows)
        cluster = next(
            (
                window
                for window in merged
                if window.start_utc <= when_utc < window.end_utc
            ),
            current,
        )
        holiday_name = str(
            market.exceptions.get(current.source_date, {}).get("name", "")
        )
        return MarketStatus(
            market_id=market.market_id,
            name=market.name,
            exchange=market.exchange,
            country=market.country,
            kind=market.kind,
            timezone_name=market.timezone_name,
            local_datetime=local_dt,
            covered=True,
            status="open",
            session_id=current.session_id,
            session_label=current.label,
            session_date=current.source_date,
            holiday_name=holiday_name,
            next_change=cluster.end_utc,
            coverage_start=market.coverage_start,
            coverage_end=market.coverage_end,
            source=market.source,
            updated_at=market.updated_at,
        )
    next_start: datetime | None = None
    for delta in range(0, now_scan_days + 1):
        for window in _windows_for_date(market, local_date + timedelta(days=delta)):
            if window.start_utc > when_utc:
                if next_start is None or window.start_utc < next_start:
                    next_start = window.start_utc
        if next_start is not None:
            break
    exception = market.exceptions.get(local_date, {})
    return MarketStatus(
        market_id=market.market_id,
        name=market.name,
        exchange=market.exchange,
        country=market.country,
        kind=market.kind,
        timezone_name=market.timezone_name,
        local_datetime=local_dt,
        covered=True,
        status="closed",
        holiday_name=str(exception.get("name", "")),
        next_change=next_start,
        coverage_start=market.coverage_start,
        coverage_end=market.coverage_end,
        source=market.source,
        updated_at=market.updated_at,
    )


def _next_auction_after(
    market: _Market, when_utc: datetime, local_date: date, scan_days: int = 21
) -> datetime | None:
    for delta in range(0, scan_days + 1):
        day = local_date + timedelta(days=delta)
        if day > market.coverage_end:
            break
        if day.weekday() not in market.auction_weekdays:
            continue
        exception = market.exceptions.get(day, {})
        if exception.get("closed"):
            continue
        closed_sessions = set(exception.get("closed_sessions", ()))
        for auction in market.auction_times:
            if auction.auction_id in closed_sessions:
                continue
            start_local = datetime.combine(day, time(0)) + timedelta(
                minutes=auction.minute
            )
            start_utc = _local_to_utc(market, start_local)
            if start_utc > when_utc:
                return start_utc
    return None


def market_status(market_id: str, when: datetime | None = None) -> MarketStatus:
    """Return open/closed/unknown status at a UTC-aware time (naive means UTC)."""

    market = _build_market(market_id)
    return _status_for(market, _to_utc(when), now_scan_days=21)


def market_statuses(when: datetime | None = None) -> list[MarketStatus]:
    when_utc = _to_utc(when)
    result: list[tuple[int, str, MarketStatus]] = []
    for market_id in _market_ids():
        market = _build_market(market_id)
        result.append(
            (
                market.display_order,
                market.market_id,
                _status_for(market, when_utc, now_scan_days=21),
            )
        )
    result.sort(key=lambda item: (item[0], item[1]))
    return [status for _order, _id, status in result]


def is_market_open(market_id: str, when: datetime | None = None) -> bool:
    return market_status(market_id, when).is_open


def market_events(
    market_id: str, start: datetime, end: datetime
) -> list[MarketEvent]:
    """List exchange open/close events in [start, end), both UTC-aware."""

    start_utc = _to_utc(start)
    end_utc = _to_utc(end)
    if end_utc <= start_utc:
        return []
    market = _build_market(market_id)
    if market.kind != "exchange":
        return []
    first_date = _utc_to_local(market, start_utc).date() - timedelta(days=1)
    last_date = _utc_to_local(market, end_utc).date() + timedelta(days=1)
    windows: list[_SessionWindow] = []
    current = first_date
    while current <= last_date:
        windows.extend(_windows_for_date(market, current))
        current += timedelta(days=1)
    events: list[MarketEvent] = []
    for window in _merge_contiguous_windows(windows):
        if start_utc <= window.start_utc < end_utc:
            events.append(
                MarketEvent(
                    market_id=market.market_id,
                    market_name=market.name,
                    event_type="open",
                    time_utc=window.start_utc,
                    session_id=window.session_id,
                    session_label=window.label,
                )
            )
        if start_utc <= window.end_utc < end_utc:
            events.append(
                MarketEvent(
                    market_id=market.market_id,
                    market_name=market.name,
                    event_type="close",
                    time_utc=window.end_utc,
                    session_id=window.session_id,
                    session_label=window.label,
                )
            )
    events.sort(key=lambda event: (event.time_utc, event.market_id))
    return events


def market_coverage_status(
    market_id: str, today: date | None = None
) -> dict[str, Any]:
    market = _build_market(market_id)
    day = today or date.today()
    days_left = (market.coverage_end - day).days
    if day > market.coverage_end:
        level = "expired"
    elif days_left <= 30:
        level = "30d"
    elif days_left <= 90:
        level = "90d"
    else:
        level = "ok"
    return {
        "id": market.market_id,
        "name": market.name,
        "coverage_start": market.coverage_start.isoformat(),
        "coverage_end": market.coverage_end.isoformat(),
        "updated_at": market.updated_at,
        "days_left": days_left,
        "level": level,
    }


def market_coverage_warnings(
    today: date | None = None,
    market_ids: list[str] | tuple[str, ...] | None = None,
) -> list[dict[str, Any]]:
    ids = list(market_ids) if market_ids is not None else _market_ids()
    warnings: list[dict[str, Any]] = []
    for market_id in ids:
        try:
            status = market_coverage_status(market_id, today)
        except MarketCalendarError:
            continue
        if status["level"] != "ok":
            warnings.append(status)
    return warnings


def validate_market_calendars() -> list[str]:
    """Load and validate every market file, returning validated market ids."""

    ids: list[str] = []
    for market_id in _market_ids():
        _build_market(market_id)
        ids.append(market_id)
    return ids
