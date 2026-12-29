"""AU9999 行情抓取、解析与交易日时段映射。

数据源（按优先级自动降级）：
  1. 东方财富 push2 实时快照 + 分时接口（主通道，速度最快）
  2. 上海黄金交易所官网分时 + 新浪财经 gds_AU9999 快照（独立数据源；
     上金所分时节流刷新，新浪快照每次轮询）
  3. 东方财富 push2his 分钟 K 线（最后备用通道）
东方财富 push2 系列有 IP 级限流，短时高频轮询会被 TCP 直接断开，因此失败后
进入冷却期，期间完全不请求主通道。本模块不依赖 Qt，便于单独测试。
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from .trading_calendar import is_no_night_session, is_trading_holiday

log = logging.getLogger(__name__)

BEIJING_TZ = timezone(timedelta(hours=8))

# 一个交易日共 781 个分钟槽位：
#   20:00 — 次日 02:30  →  0 … 390   （391 个点）
#   09:00 — 15:30       →  391 … 780 （390 个点）
TOTAL_SLOTS = 781
NIGHT_END_SLOT = 390
DAY_START_SLOT = 391
LAST_SLOT = TOTAL_SLOTS - 1

# 统一走势图横轴（0..1）：
#   20:00–02:30 夜盘 0.00–0.40；02:30–09:00 休市带 0.40–0.50；
#   09:00–15:30 日盘 0.50–0.90；15:30–20:00 盘后休市带 0.90–1.00。
NIGHT_BAND_END = 0.40
MORNING_GAP_END = 0.50
DAY_BAND_END = 0.90


def unified_slot_x(slot: float) -> float:
    """把 781 槽交易日槽位映射到统一走势图的 0..1 横轴。"""

    if slot <= NIGHT_END_SLOT:
        return max(0.0, min(1.0, slot / float(NIGHT_END_SLOT))) * NIGHT_BAND_END
    return MORNING_GAP_END + max(
        0.0, min(1.0, (slot - DAY_START_SLOT) / float(LAST_SLOT - DAY_START_SLOT))
    ) * (DAY_BAND_END - MORNING_GAP_END)

QUOTE_URL = (
    "https://push2.eastmoney.com/api/qt/stock/get"
    "?secid=118.AU9999"
    "&fields=f43,f44,f45,f46,f47,f48,f57,f58,f60,f86,f169,f170,f171"
)
TRENDS_URL = (
    "https://push2.eastmoney.com/api/qt/stock/trends2/get"
    "?secid=118.AU9999"
    "&fields1=f1,f2,f3,f4,f5,f6,f7,f8,f9,f10,f11,f12,f13"
    "&fields2=f51,f53&ndays=1&iscr=0"
)
KLINE_URL = (
    "https://push2his.eastmoney.com/api/qt/stock/kline/get"
    "?secid=118.AU9999&klt=1&fqt=0&lmt=1000&end=20500101"
    "&fields1=f1,f2,f3,f4,f5,f6"
    "&fields2=f51,f52,f53,f54,f55,f56,f57,f58"
)
SGE_URLS = (
    "https://www.sge.com.cn/graph/quotations",
    "https://sge.com.cn/graph/quotations",
)
SINA_QUOTE_URL = "https://hq.sinajs.cn/list=gds_AU9999"
SINA_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
    ),
    "Referer": "https://finance.sina.com.cn/",
    "Accept": "*/*",
}
# 主源：上金所官网分时（走势）+ 新浪 gds_AU9999（实时价格/高低/昨收）。
# 东方财富的 push2/push2his 都有 IP 级限流，统一降级为备用。
PRIMARY_SOURCE = "上金所分时 + 新浪快照"
EASTMONEY_SOURCE = "东方财富 · AU9999"
KLINE_SOURCE = "东方财富 · 分钟线备用通道"
SGE_ONLY_SOURCE = "上金所官网 · 分时(延时)"
SINA_ONLY_SOURCE = "新浪财经 · 快照"
# 东财实测限流可持续 10 分钟以上；备用实时/分钟线失败后各自冷却 5 分钟再探测。
EASTMONEY_COOLDOWN_SECONDS = 300.0
KLINE_COOLDOWN_SECONDS = 300.0
# 上金所官网接口频控很严：分时序列最多每 120 秒刷新一次，失败时最多沿用缓存 10 分钟。
SGE_REFRESH_INTERVAL = 120.0
SGE_CACHE_TTL = 600.0
MAX_BACKOFF_SECONDS = 60.0
_eastmoney_blocked_until = 0.0
_kline_blocked_until = 0.0
_sge_cache: dict[str, Any] | None = None

REQUEST_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
    ),
    "Referer": "https://quote.eastmoney.com/",
    "Accept": "application/json,text/plain,*/*",
}
SGE_HEADERS = {
    "User-Agent": REQUEST_HEADERS["User-Agent"],
    "Referer": "https://www.sge.com.cn/",
    "Accept": "application/json,text/plain,*/*",
    "Cache-Control": "no-cache",
}


class MarketDataError(RuntimeError):
    """行情接口不可用或返回了无法识别的数据。"""


@dataclass(slots=True)
class Snapshot:
    """一次完整行情快照。价格单位均为人民币元/克。"""

    price: float
    prev_close: float
    open: float
    high: float
    low: float
    change: float
    change_pct: float
    quote_time: str  # 行情时间，北京时间 "YYYY-MM-DD HH:MM"
    fetched_at: float
    points: list[tuple[int, float, str]] = field(default_factory=list)
    source: str = EASTMONEY_SOURCE
    name: str = "黄金9999"

    def to_dict(self) -> dict[str, Any]:
        return {
            "price": self.price,
            "prev_close": self.prev_close,
            "open": self.open,
            "high": self.high,
            "low": self.low,
            "change": self.change,
            "change_pct": self.change_pct,
            "quote_time": self.quote_time,
            "fetched_at": self.fetched_at,
            "points": [[slot, price, ts] for slot, price, ts in self.points],
            "source": self.source,
            "name": self.name,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Snapshot":
        if not isinstance(data, dict):
            raise ValueError("snapshot 不是对象")
        raw_points = data.get("points") or []
        points: list[tuple[int, float, str]] = []
        for item in raw_points:
            if not isinstance(item, (list, tuple)) or len(item) != 3:
                continue
            slot, price, ts = item
            slot_i, price_f = int(slot), float(price)
            if 0 <= slot_i < TOTAL_SLOTS and price_f > 0:
                points.append((slot_i, price_f, str(ts)))
        points.sort(key=lambda p: p[0])
        price = float(data["price"])
        if not (price > 0):
            raise ValueError("snapshot 最新价无效")
        return cls(
            price=price,
            prev_close=float(data.get("prev_close") or price),
            open=float(data.get("open") or 0.0),
            high=float(data.get("high") or price),
            low=float(data.get("low") or price),
            change=float(data.get("change") or 0.0),
            change_pct=float(data.get("change_pct") or 0.0),
            quote_time=str(data.get("quote_time") or ""),
            fetched_at=float(data.get("fetched_at") or 0.0),
            points=points,
            source=str(data.get("source") or EASTMONEY_SOURCE),
            name=str(data.get("name") or "黄金9999"),
        )


# ---------------------------------------------------------------------------
# 时间与交易日
# ---------------------------------------------------------------------------

def now_beijing() -> datetime:
    return datetime.now(BEIJING_TZ)


def _as_beijing(dt: datetime | None) -> datetime:
    if dt is None:
        return now_beijing()
    if dt.tzinfo is None:
        return dt.replace(tzinfo=BEIJING_TZ)
    return dt.astimezone(BEIJING_TZ)


def market_session_open(dt: datetime | None = None) -> bool:
    """按上金所常规交易时钟与法定节假日日历判断是否处于交易时段。

    夜盘：周一至周五 20:00 — 次日 02:30（周五夜盘延续到周六 02:30）。
    日盘：周一至周五 09:00 — 15:30。
    2026–2027 年法定节假日与节前无夜市日按上金所公告休市；超出日历覆盖范围时，
    仍由行情新鲜度在 classify_market_state 中兜底。
    """

    d = _as_beijing(dt)
    day = d.date()
    minutes = d.hour * 60 + d.minute
    weekday = d.weekday()  # 周一=0 … 周日=6
    if is_trading_holiday(day):
        return False
    # 凌晨 00:00–02:30 属于前一自然日夜盘的延续；前一晚无夜市或前一日休市则不交易。
    if minutes <= 2 * 60 + 30:
        previous = day - timedelta(days=1)
        return (
            1 <= weekday <= 5
            and not is_trading_holiday(previous)
            and not is_no_night_session(previous)
        )
    if weekday <= 4:
        if 9 * 60 <= minutes <= 15 * 60 + 30:
            return True
        if minutes >= 20 * 60 and not is_no_night_session(day):
            return True
    return False


def _parse_quote_dt(quote_time: str) -> datetime | None:
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(quote_time, fmt).replace(tzinfo=BEIJING_TZ)
        except (TypeError, ValueError):
            continue
    return None


def classify_market_state(
    quote_time: str,
    now: datetime | None = None,
) -> str:
    """结合交易时钟与行情新鲜度返回 trading / waiting / closed。

    数据时间超过 5 分钟没有推进时视为休市，这样法定节假日也能显示正确。
    """

    now_dt = _as_beijing(now)
    if not market_session_open(now_dt):
        return "closed"
    quote_dt = _parse_quote_dt(quote_time)
    if quote_dt is not None:
        age = (now_dt - quote_dt).total_seconds()
        if -90 <= age <= 5 * 60:
            return "trading"
    minutes = now_dt.hour * 60 + now_dt.minute
    if 9 * 60 <= minutes <= 9 * 60 + 3 or 20 * 60 <= minutes <= 20 * 60 + 3:
        return "waiting"
    return "closed"


def session_slot(timestamp: str) -> int | None:
    """把分时时间映射到固定的 781 槽交易日横轴；非交易时段返回 None。"""

    if not isinstance(timestamp, str) or len(timestamp) < 16 or timestamp[10] != " ":
        return None
    try:
        hour = int(timestamp[11:13])
        minute = int(timestamp[14:16])
    except ValueError:
        return None
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    t = hour * 60 + minute
    if 20 * 60 <= t <= 23 * 60 + 59:
        return t - 20 * 60
    if 0 <= t <= 2 * 60 + 30:
        return 240 + t
    if 9 * 60 <= t <= 15 * 60 + 30:
        return min(LAST_SLOT, max(DAY_START_SLOT, 390 + (t - 9 * 60)))
    return None


# ---------------------------------------------------------------------------
# 解析
# ---------------------------------------------------------------------------

def _scaled(value: Any, divisor: float = 100.0) -> float | None:
    if value in (None, "", "-", "--"):
        return None
    try:
        result = float(value) / divisor
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    if result != result or result in (float("inf"), float("-inf")):
        return None
    return result


def parse_quote(payload: dict[str, Any]) -> dict[str, Any]:
    """解析东方财富快照。f43/f44/f45/f46/f60 等价格字段以分为单位。"""

    if not isinstance(payload, dict):
        raise MarketDataError("快照数据格式无效")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise MarketDataError("快照缺少 data 字段")
    code = str(data.get("f57") or "").strip().upper()
    if code and code != "AU9999":
        raise MarketDataError(f"行情代码不匹配：{code}")

    price = _scaled(data.get("f43"))
    if price is None or price <= 0:
        raise MarketDataError("快照最新价无效")
    prev_close = _scaled(data.get("f60")) or 0.0
    open_price = _scaled(data.get("f46")) or 0.0
    high = _scaled(data.get("f44")) or 0.0
    low = _scaled(data.get("f45")) or 0.0
    server_dt: str | None = None
    f86 = data.get("f86")
    if isinstance(f86, (int, float)) and f86 > 0:
        try:
            server_dt = datetime.fromtimestamp(f86, BEIJING_TZ).strftime("%Y-%m-%d %H:%M")
        except (OverflowError, OSError, ValueError):
            server_dt = None
    return {
        "name": str(data.get("f58") or "黄金9999").strip(),
        "code": "AU9999",
        "price": price,
        "prev_close": prev_close,
        "open": open_price,
        "high": high,
        "low": low,
        "server_time": server_dt,
    }


def parse_trends(payload: dict[str, Any]) -> list[tuple[int, float, str]]:
    """解析分时序列为 (交易日槽位, 价格, 原始时间)。"""

    if not isinstance(payload, dict):
        raise MarketDataError("分时数据格式无效")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise MarketDataError("分时缺少 data 字段")
    raw = data.get("trends")
    if not isinstance(raw, list):
        raise MarketDataError("分时缺少 trends 字段")

    out: list[tuple[int, float, str]] = []
    for line in raw:
        if not isinstance(line, str):
            continue
        parts = line.split(",")
        if len(parts) < 2:
            continue
        ts = parts[0].strip()
        try:
            price = float(parts[1])
        except ValueError:
            continue
        if not (price > 0) or price == float("inf"):
            continue
        slot = session_slot(ts)
        if slot is None:
            continue
        if out and slot < out[-1][0]:
            # 交易日切换（15:30 → 20:00）时，只保留新交易日的数据。
            if slot <= 5:
                out.clear()
            else:
                continue
        if out and slot == out[-1][0]:
            out[-1] = (slot, price, ts)
        else:
            out.append((slot, price, ts))
    return out


def _fmt_now_beijing(now: datetime | None = None) -> str:
    return _as_beijing(now).strftime("%Y-%m-%d %H:%M")


def build_snapshot(
    quote_payload: dict[str, Any],
    trends_payload: dict[str, Any] | None,
    *,
    now: datetime | None = None,
    fetched_at: float | None = None,
) -> Snapshot:
    """合并快照与分时，生成用于展示的 Snapshot。"""

    quote = parse_quote(quote_payload)
    points: list[tuple[int, float, str]] = []
    trend_error: Exception | None = None
    if trends_payload is not None:
        try:
            points = parse_trends(trends_payload)
        except MarketDataError as exc:
            trend_error = exc

    prices = [p for _, p, _ in points]
    price = quote["price"]
    trend_high = max(prices) if prices else price
    trend_low = min(prices) if prices else price

    high = quote["high"] if quote["high"] > 0 else trend_high
    low = quote["low"] if quote["low"] > 0 else trend_low
    # 快照与分时相互补全，避免极值字段缺失或短时滞后导致高/低失真。
    high = max(high, trend_high, price)
    low = min(low, trend_low, price)
    if low > high:
        low = high

    prev_close = quote["prev_close"] if quote["prev_close"] > 0 else quote["open"]
    if prev_close <= 0:
        prev_close = price
    change = price - prev_close
    change_pct = (change / prev_close * 100.0) if prev_close > 0 else 0.0

    quote_time = points[-1][2] if points else (quote.get("server_time") or _fmt_now_beijing(now))
    name = quote.get("name") or "黄金9999"
    if trend_error is not None:
        log.info("分时解析失败，仍展示快照: %s", trend_error)

    return Snapshot(
        price=price,
        prev_close=prev_close,
        open=quote["open"],
        high=high,
        low=low,
        change=change,
        change_pct=change_pct,
        quote_time=quote_time,
        fetched_at=fetched_at if fetched_at is not None else time.time(),
        points=points,
        source=EASTMONEY_SOURCE,
        name=name,
    )


def build_snapshot_from_kline(
    payload: dict[str, Any],
    *,
    now: datetime | None = None,
    fetched_at: float | None = None,
) -> Snapshot:
    """用 push2his 分钟 K 线构造完整快照（实时通道被限流时的备用通道）。

    K 线行格式：时间,开,收,高,低,量,额,…；只取最后一个交易日分组，避免把
    上一交易日的夜盘/日盘混入当日最高最低。最新价取最后一根分钟线的收盘价。
    """

    if not isinstance(payload, dict):
        raise MarketDataError("备用行情数据格式无效")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise MarketDataError("备用行情缺少 data 字段")
    code = str(data.get("code") or "").strip().upper()
    if code and code != "AU9999":
        raise MarketDataError(f"备用行情代码不匹配：{code}")
    raw_lines = data.get("klines")
    if not isinstance(raw_lines, list) or not raw_lines:
        raise MarketDataError("备用行情没有分钟线数据")

    # (slot, timestamp, open, close, high, low)
    bars: list[tuple[int, str, float, float, float, float]] = []
    for line in raw_lines:
        if not isinstance(line, str):
            continue
        parts = line.split(",")
        if len(parts) < 5:
            continue
        ts = parts[0].strip()
        slot = session_slot(ts)
        if slot is None:
            continue
        try:
            bar_open, bar_close, bar_high, bar_low = (float(parts[i]) for i in range(1, 5))
        except ValueError:
            continue
        if min(bar_open, bar_close, bar_high, bar_low) <= 0:
            continue
        if bar_high < bar_low:
            bar_high, bar_low = bar_low, bar_high
        bars.append((slot, ts, bar_open, bar_close, bar_high, bar_low))
    if not bars:
        raise MarketDataError("备用行情没有可用的 AU9999 分钟线")

    # 槽位从日盘末尾（约 780）跳回夜盘开头（0/1）时，视为进入下一个交易日分组。
    groups: list[list[tuple[int, str, float, float, float, float]]] = [[]]
    for bar in bars:
        if groups[-1] and bar[0] < groups[-1][-1][0]:
            groups.append([])
        groups[-1].append(bar)
    current = groups[-1]
    # 同一分钟出现多根时保留最后一根。
    dedup: dict[int, tuple[int, str, float, float, float, float]] = {}
    for bar in current:
        dedup[bar[0]] = bar
    current = [dedup[slot] for slot in sorted(dedup)]

    points = [(bar[0], bar[3], bar[1]) for bar in current]
    price = current[-1][3]
    open_price = current[0][2]
    high = max(max(bar[4] for bar in current), price)
    low = min(min(bar[5] for bar in current), price)

    prev_close = 0.0
    raw_prev = data.get("preKPrice")
    if isinstance(raw_prev, (int, float)) and not isinstance(raw_prev, bool) and raw_prev > 0:
        prev_close = float(raw_prev)
    if prev_close <= 0:
        if len(groups) >= 2 and groups[-2]:
            prev_close = groups[-2][-1][3]
        else:
            prev_close = open_price if open_price > 0 else price
    change = price - prev_close
    change_pct = (change / prev_close * 100.0) if prev_close > 0 else 0.0

    return Snapshot(
        price=price,
        prev_close=prev_close,
        open=open_price,
        high=high,
        low=low,
        change=change,
        change_pct=change_pct,
        quote_time=current[-1][1],
        fetched_at=fetched_at if fetched_at is not None else time.time(),
        points=points,
        source=KLINE_SOURCE,
        name=str(data.get("name") or "黄金9999"),
    )


def _parse_delay_datetime(delaystr: Any) -> datetime | None:
    if not isinstance(delaystr, str):
        return None
    match = re.search(
        r"(\d{4})年(\d{1,2})月(\d{1,2})日\s*(\d{1,2}):(\d{2})(?::(\d{2}))?",
        delaystr,
    )
    if not match:
        return None
    year, month, day, hour, minute, second = match.groups()
    try:
        return datetime(
            int(year), int(month), int(day), int(hour), int(minute), int(second or 0),
            tzinfo=BEIJING_TZ,
        )
    except ValueError:
        return None


def parse_sge_quotations(
    payload: dict[str, Any],
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """解析上金所官网 /graph/quotations 的 Au99.99 当日分时。

    times 固定为 20:00 → 次日 02:30、09:00 → 15:30 的 782 个时点；``now`` 之后
    的 data 是为对齐数组而填充的占位值（并非真实行情），必须按 now 截断。
    """

    if not isinstance(payload, dict):
        raise MarketDataError("上金所分时数据格式无效")
    heyue = str(payload.get("heyue") or "").strip()
    if heyue and heyue.replace(" ", "").upper() not in ("AU99.99", "AU9999"):
        raise MarketDataError(f"上金所分时合约不匹配：{heyue}")
    times, data = payload.get("times"), payload.get("data")
    if not isinstance(times, list) or not isinstance(data, list) or not times or len(times) != len(data):
        raise MarketDataError("上金所分时数据不完整")

    anchor_dt = _parse_delay_datetime(payload.get("delaystr")) or _as_beijing(now)
    now_str = str(payload.get("now") or "").strip()
    if not re.match(r"^\d{2}:\d{2}$", now_str) or not (
        0 <= int(now_str[:2]) <= 23 and 0 <= int(now_str[3:5]) <= 59
    ):
        now_str = anchor_dt.strftime("%H:%M")

    # 只取 now 及之前的有效点；精确匹配失败时，按交易槽位不超过 now 截断。
    cutoff = len(times) - 1
    try:
        cutoff = times.index(now_str)
    except ValueError:
        now_minutes = int(now_str[:2]) * 60 + int(now_str[3:5])
        now_slot = session_slot(f"{anchor_dt:%Y-%m-%d} {now_str}")
        if now_slot is not None:
            target_slot = now_slot
        elif now_minutes < 9 * 60:
            # 夜盘收盘后、日盘开盘前：只包含已结束的夜盘，不能带入未来日盘占位点。
            target_slot = 390
        else:
            # 日盘收盘后：当日全部交易时段均已结束。
            target_slot = LAST_SLOT
        valid_indices = []
        for i, raw_time in enumerate(times):
            slot = session_slot(f"{anchor_dt:%Y-%m-%d} {str(raw_time).strip()}")
            if slot is not None and slot <= target_slot:
                valid_indices.append(i)
        cutoff = max(valid_indices) if valid_indices else -1

    anchor_date = anchor_dt.date()
    now_hour, now_minute = int(now_str[:2]), int(now_str[3:5])
    if now_hour * 60 + now_minute >= 20 * 60:
        night_date = anchor_date
    else:
        night_date = anchor_date - timedelta(days=1)
        while night_date.weekday() >= 5:
            night_date -= timedelta(days=1)

    points: list[tuple[int, float, str]] = []
    for i in range(cutoff + 1):
        raw_time = str(times[i]).strip()
        if not re.match(r"^\d{2}:\d{2}$", raw_time):
            continue
        try:
            price = float(data[i])
        except (TypeError, ValueError):
            continue
        if not (price > 0) or price == float("inf"):
            continue
        hour = int(raw_time[:2])
        point_date = night_date if hour >= 20 else anchor_date
        ts = f"{point_date:%Y-%m-%d} {raw_time}"
        slot = session_slot(ts)
        if slot is None:
            continue
        if points and slot < points[-1][0]:
            continue
        if points and slot == points[-1][0]:
            points[-1] = (slot, price, ts)
        else:
            points.append((slot, price, ts))
    if not points:
        raise MarketDataError("上金所分时没有有效的 Au99.99 价格")

    price = points[-1][1]
    prev_close = 0.0
    for raw_value in data[: min(5, len(data))]:
        try:
            candidate = float(raw_value)
        except (TypeError, ValueError):
            continue
        if candidate > 0:
            prev_close = candidate
            break
    if prev_close <= 0:
        prev_close = price

    def positive_number(value: Any) -> float | None:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if number > 0 and number != float("inf") else None

    high = positive_number(payload.get("max")) or max(p[1] for p in points)
    low = positive_number(payload.get("min")) or min(p[1] for p in points)
    high = max(high, price, max(p[1] for p in points))
    low = min(low, price, min(p[1] for p in points))
    open_price = next((p[1] for p in points if p[0] >= DAY_START_SLOT), prev_close)

    return {
        "price": price,
        "prev_close": prev_close,
        "open": open_price,
        "high": high,
        "low": low,
        "quote_time": f"{anchor_date:%Y-%m-%d} {now_str}",
        "points": points,
    }


def parse_sina_gds_quote(text: str) -> dict[str, Any]:
    """解析新浪 gds_AU9999 快照（GBK 解码后的文本）。

    字段：0 最新价、4 最高、5 最低、6 时间、7 昨收、8 开盘、12 日期、13 名称。
    """

    if not isinstance(text, str):
        raise MarketDataError("新浪快照格式无效")
    match = re.search(r'hq_str_gds_AU9999="([^"]*)"', text)
    if not match:
        raise MarketDataError("新浪快照为空")
    fields = match.group(1).split(",")
    if len(fields) < 13:
        raise MarketDataError("新浪快照字段不足")

    def number(index: int) -> float:
        try:
            value = float(fields[index])
        except (TypeError, ValueError, IndexError):
            return 0.0
        return value if value > 0 and value != float("inf") else 0.0

    price = number(0)
    if price <= 0:
        raise MarketDataError("新浪快照最新价无效")
    date_text, time_text = fields[12].strip(), fields[6].strip()[:5]
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", date_text) or not re.match(r"^\d{2}:\d{2}$", time_text):
        raise MarketDataError("新浪快照时间无效")
    high = max(number(4), price)
    raw_low = number(5)
    low = min(raw_low, price) if raw_low > 0 else price
    return {
        "price": price,
        "prev_close": number(7) or price,
        "open": number(8) or price,
        "high": high,
        "low": low,
        "quote_time": f"{date_text} {time_text}",
    }


def _combine_sina_sge(
    sina: dict[str, Any] | None,
    sge: dict[str, Any] | None,
) -> Snapshot:
    """合并新浪快照（实时）与上金所官方分时（完整走势，约延迟 1–2 分钟）。"""

    if sina is None and sge is None:
        raise MarketDataError("备用行情源均不可用")

    if sina is None:
        assert sge is not None
        price = sge["price"]
        prev_close = sge["prev_close"] or price
        source = SGE_ONLY_SOURCE
        points = list(sge["points"])
        high, low, open_price = sge["high"], sge["low"], sge["open"]
        quote_time = sge["quote_time"]
    else:
        price = sina["price"]
        points = list(sge["points"]) if sge is not None else []
        same_session = True
        live_slot = session_slot(sina["quote_time"])
        if points and live_slot is not None:
            last_slot = points[-1][0]
            if (live_slot < 120 and last_slot > 650) or (last_slot - live_slot > 150):
                same_session = False
                points = []
        if points and live_slot is not None and same_session:
            last_slot = points[-1][0]
            if live_slot == last_slot:
                points[-1] = (live_slot, price, sina["quote_time"])
            elif live_slot > last_slot:
                points.append((live_slot, price, sina["quote_time"]))
        if not points:
            same_session = False
        prev_close = sina["prev_close"] if sina["prev_close"] > 0 else (
            sge["prev_close"] if (sge is not None and same_session) else price
        )
        open_price = sina["open"] if sina["open"] > 0 else (
            sge["open"] if (sge is not None and same_session) else price
        )
        # 最高/最低以新浪精确到分的成交快照为准；上金所官网的 max/min 是页面展示值，
        # 可能被取整（实测最低显示 777，而快照与分钟线的最低为 777.81）。
        high, low = max(sina["high"], price), min(sina["low"], price)
        if sge is not None and same_session:
            source = PRIMARY_SOURCE
        else:
            source = SINA_ONLY_SOURCE
        quote_time = sina["quote_time"]

    if prev_close <= 0:
        prev_close = price
    high = max(high, price)
    low = min(low, price)
    if low > high:
        low = high
    change = price - prev_close
    change_pct = (change / prev_close * 100.0) if prev_close > 0 else 0.0
    return Snapshot(
        price=price,
        prev_close=prev_close,
        open=open_price,
        high=high,
        low=low,
        change=change,
        change_pct=change_pct,
        quote_time=quote_time,
        fetched_at=time.time(),
        points=points,
        source=source,
        name="黄金9999",
    )


# ---------------------------------------------------------------------------
# 网络
# ---------------------------------------------------------------------------

def _fetch_text(
    url: str,
    headers: dict[str, str] | None = None,
    timeout: float = 10.0,
    encoding: str = "utf-8",
) -> str:
    request = urllib.request.Request(url, headers=headers or REQUEST_HEADERS)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as exc:
        raise MarketDataError("无法连接行情服务器") from exc
    try:
        return raw.decode(encoding)
    except UnicodeDecodeError:
        try:
            return raw.decode("gbk", errors="replace")
        except Exception as exc:  # noqa: BLE001
            raise MarketDataError("行情服务器返回了无法解析的文本") from exc


def _fetch_json(
    url: str,
    timeout: float = 10.0,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    text = _fetch_text(url, headers, timeout, "utf-8")
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise MarketDataError("行情服务器返回了无法解析的数据") from exc
    if not isinstance(payload, dict):
        raise MarketDataError("行情数据格式无效")
    return payload


def _fetch_eastmoney_snapshot(timeout: float = 10.0) -> Snapshot:
    """备用实时源：并发请求东方财富 push2 快照与分时序列。"""

    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="goldpulse-http") as pool:
        quote_future = pool.submit(_fetch_json, QUOTE_URL, timeout)
        trends_future = pool.submit(_fetch_json, TRENDS_URL, timeout)
        quote_payload = quote_future.result()
        trends_payload = trends_future.result()
    return build_snapshot(quote_payload, trends_payload)


def _fetch_kline_snapshot(timeout: float = 10.0) -> Snapshot:
    """备用源二：东方财富 push2his 分钟 K 线。"""

    return build_snapshot_from_kline(_fetch_json(KLINE_URL, timeout))


def _fetch_sina_quote(timeout: float = 10.0) -> dict[str, Any]:
    return parse_sina_gds_quote(_fetch_text(SINA_QUOTE_URL, SINA_HEADERS, timeout, "gbk"))


def _fetch_sge_series(timeout: float = 10.0) -> dict[str, Any]:
    """上金所官网 Au99.99 当日分时；120 秒内复用内存缓存，失败时最多沿用 10 分钟。"""

    global _sge_cache
    now = time.monotonic()
    cache = _sge_cache
    if cache is not None and now - cache["fetched_monotonic"] < SGE_REFRESH_INTERVAL:
        return cache["data"]

    last_error: MarketDataError | None = None
    data: dict[str, Any] | None = None
    for base in SGE_URLS:
        url = f"{base}?ts={int(time.time() * 1000)}"
        try:
            data = parse_sge_quotations(_fetch_json(url, timeout, headers=SGE_HEADERS))
            break
        except MarketDataError as exc:
            last_error = exc
    if data is None:
        if cache is not None and now - cache["fetched_monotonic"] < SGE_CACHE_TTL:
            log.info("上金所官网分时刷新失败，沿用最近缓存: %s", last_error)
            return cache["data"]
        raise last_error or MarketDataError("上金所官网分时暂不可用")

    _sge_cache = {"data": data, "fetched_monotonic": time.monotonic()}
    return data


def _fetch_sge_sina_snapshot(timeout: float = 10.0) -> Snapshot:
    """独立于东方财富的组合源：新浪实时快照 + 上金所官网当日分时。"""

    sina: dict[str, Any] | None = None
    sge: dict[str, Any] | None = None
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="goldpulse-alt") as pool:
        sina_future = pool.submit(_fetch_sina_quote, timeout)
        sge_future = pool.submit(_fetch_sge_series, timeout)
        try:
            sina = sina_future.result()
        except MarketDataError as exc:
            log.info("新浪 gds_AU9999 快照不可用: %s", exc)
        try:
            sge = sge_future.result()
        except MarketDataError as exc:
            log.info("上金所官网分时不可用: %s", exc)
    if sina is None and sge is None:
        raise MarketDataError("上金所/新浪行情源均不可用")
    return _combine_sina_sge(sina, sge)


def reset_market_state() -> None:
    """清空限流冷却与上金所分时缓存（测试/自检用）。"""

    global _eastmoney_blocked_until, _kline_blocked_until, _sge_cache
    _eastmoney_blocked_until = 0.0
    _kline_blocked_until = 0.0
    _sge_cache = None


def fetch_snapshot(timeout: float = 10.0) -> Snapshot:
    """获取 AU9999 快照。

    优先级：
      1. 主源：上金所官网分时 + 新浪 gds_AU9999 快照（稳定，不经过东方财富）
      2. 备用一：东方财富 push2 实时（失败后冷却 5 分钟）
      3. 备用二：东方财富 push2his 分钟线（失败后冷却 5 分钟）
      4. 仅新浪快照（没有分时走势时仍能显示价格与最高/最低）
    正常运行时只访问主源（新浪每 10 秒、上金所官网每 120 秒），不会给东方财富
    带来持续轮询压力；只有主源缺失分时或不可用时才尝试东方财富。
    """

    global _eastmoney_blocked_until, _kline_blocked_until
    fallback_snapshot: Snapshot | None = None
    try:
        primary_snapshot = _fetch_sge_sina_snapshot(timeout)
    except MarketDataError as exc:
        primary_snapshot = None
        log.info("主源（上金所官网分时 + 新浪快照）不可用: %s", exc)
    if primary_snapshot is not None and primary_snapshot.source != SINA_ONLY_SOURCE:
        return primary_snapshot
    # 仅新浪快照可用时先记为兜底结果；若备用源能补全分时走势则优先使用备用源。
    fallback_snapshot = primary_snapshot

    if time.monotonic() >= _eastmoney_blocked_until:
        try:
            snapshot = _fetch_eastmoney_snapshot(timeout)
        except MarketDataError as exc:
            _eastmoney_blocked_until = time.monotonic() + EASTMONEY_COOLDOWN_SECONDS
            log.warning(
                "备用实时源（东方财富）不可用（可能被限流），%.0f 秒后再试: %s",
                EASTMONEY_COOLDOWN_SECONDS,
                exc,
            )
        else:
            _eastmoney_blocked_until = 0.0
            return snapshot

    if time.monotonic() >= _kline_blocked_until:
        try:
            kline_snapshot = _fetch_kline_snapshot(timeout)
        except MarketDataError as exc:
            _kline_blocked_until = time.monotonic() + KLINE_COOLDOWN_SECONDS
            log.warning("备用分钟线源（东方财富）不可用: %s", exc)
        else:
            _kline_blocked_until = 0.0
            return kline_snapshot

    if fallback_snapshot is not None:
        return fallback_snapshot
    raise MarketDataError("行情接口暂时不可用（各行情源均失败）")


# ---------------------------------------------------------------------------
# 轮询线程
# ---------------------------------------------------------------------------

class MarketFeed:
    """后台轮询线程；通过 Qt 信号桥把结果送回主线程。"""

    def __init__(self, bridge: Any, interval: float = 10.0, reference_enabled: bool = False) -> None:
        self._bridge = bridge
        self._interval = float(interval)
        self._reference_enabled = bool(reference_enabled)
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._paused = False
        self._thread: threading.Thread | None = None
        self._failures = 0

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(
            target=self._run,
            name="goldpulse-feed",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def refresh_now(self) -> None:
        self._wake.set()

    def set_interval(self, seconds: int | float) -> None:
        self._interval = max(1.0, float(seconds))
        self._wake.set()

    def set_paused(self, paused: bool) -> None:
        self._paused = bool(paused)
        if not self._paused:
            self._wake.set()

    def set_reference_enabled(self, enabled: bool) -> None:
        self._reference_enabled = bool(enabled)
        self._wake.set()

    def _wait(self, seconds: float) -> bool:
        """等待指定秒数；被唤醒或停止时返回 True。"""

        self._wake.wait(seconds)
        self._wake.clear()
        return self._stop.is_set() or self._paused

    def _retry_delay(self) -> float:
        """全部通道都失败时指数退避：interval × 2^(n-1)，封顶 60 秒。"""

        if self._failures <= 0:
            return self._interval
        return min(MAX_BACKOFF_SECONDS, self._interval * (2 ** min(self._failures - 1, 4)))

    def _run(self) -> None:
        while not self._stop.is_set():
            if self._paused:
                self._wake.wait(0.3)
                self._wake.clear()
                continue
            self._wake.clear()
            try:
                self._bridge.fetch_started.emit()
                snapshot = fetch_snapshot()
            except Exception as exc:  # noqa: BLE001 - 线程不能因单次失败而退出
                log.warning("行情获取失败: %s", exc)
                self._failures = min(self._failures + 1, 5)
                if not self._stop.is_set():
                    self._bridge.fetch_failed.emit(str(exc) or "行情获取失败")
            else:
                self._failures = 0
                if not self._stop.is_set():
                    self._bridge.snapshot_ready.emit(snapshot)
            if self._reference_enabled and not self._stop.is_set():
                try:
                    from .reference import fetch_international_reference

                    reference = fetch_international_reference(timeout=8.0)
                except Exception as exc:  # noqa: BLE001 - 参考源失败不影响主行情
                    log.info("国际金参考获取失败: %s", exc)
                    if not self._stop.is_set():
                        self._bridge.reference_failed.emit(str(exc) or "国际金参考获取失败")
                else:
                    if not self._stop.is_set():
                        self._bridge.reference_ready.emit(reference)
            if self._stop.is_set():
                break
            # 等待刷新间隔（连续失败时指数退避）；refresh_now / 间隔变更 / 暂停都会立即唤醒。
            self._wait(self._retry_delay())
