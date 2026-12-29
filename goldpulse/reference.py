"""休市参考：伦敦金现 × 离岸人民币折算，并用动态国内溢价做积存金参考。"""

from __future__ import annotations

import logging
import json
import math
import re
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from .market import (
    BEIJING_TZ,
    REQUEST_HEADERS,
    SINA_HEADERS,
    MarketDataError,
    _fetch_text,
    now_beijing,
)

log = logging.getLogger(__name__)

# 金衡盎司 → 克（定义值）。不要使用常衡盎司 28.3495。
TROY_OUNCE_GRAMS = 31.1034768
REFERENCE_URL = "https://hq.sinajs.cn/list=hf_XAU,fx_susdcnh"
REFERENCE_SOURCE = "伦敦金现 × 离岸人民币"
SINA_REFERENCE_PROVIDER = "sina"
BACKUP_PROVIDER_EASTMONEY = "backup_goldapi_eastmoney"
BACKUP_PROVIDER_TENCENT = "backup_goldapi_tencent"
BACKUP_PROVIDER_ER = "backup_goldapi_er"
REFERENCE_PROVIDER_LABELS = {
    SINA_REFERENCE_PROVIDER: "新浪",
    BACKUP_PROVIDER_EASTMONEY: "备用源 gold-api + 东方财富",
    BACKUP_PROVIDER_TENCENT: "备用源 gold-api + 腾讯 USD/CNY（在岸）",
    BACKUP_PROVIDER_ER: "备用源 gold-api + open.er-api",
}
PLAIN_HEADERS = {
    "User-Agent": REQUEST_HEADERS["User-Agent"],
    "Accept": "*/*",
}
GOLD_API_URL = "https://api.gold-api.com/price/XAU"
EM_CNH_URL = (
    "https://push2.eastmoney.com/api/qt/stock/get"
    "?secid=133.USDCNH&fields=f43,f44,f45,f46,f57,f58,f60,f86"
)
ER_API_URL = "https://open.er-api.com/v6/latest/USD"
TENCENT_FX_URL = "https://qt.gtimg.cn/q=whUSDCNY"
EM_XAU_TRENDS_URL = (
    "https://push2.eastmoney.com/api/qt/stock/trends2/get"
    "?secid=122.XAU&fields1=f1,f2,f3,f4,f5,f6,f7,f8,f9,f10,f11,f12,f13"
    "&fields2=f51,f53&ndays=1"
)
EM_CNH_TRENDS_URL = (
    "https://push2.eastmoney.com/api/qt/stock/trends2/get"
    "?secid=133.USDCNH&fields1=f1,f2,f3,f4,f5,f6,f7,f8,f9,f10,f11,f12,f13"
    "&fields2=f51,f53&ndays=1"
)
GOLD_MINLINE_URL = (
    "https://stock2.finance.sina.com.cn/futures/api/jsonp.php/var%20t=/"
    "GlobalFuturesService.getGlobalFuturesMinLine?symbol=XAU"
)
CNH_MINLINE_URL = (
    "https://vip.stock.finance.sina.com.cn/forex/api/jsonp.php/"
    "var%20_fx_susdcnh=/NewForexService.getMinKline"
    "?symbol=fx_susdcnh&scale=1&datalen=1000"
)
GC_MINLINE_URL = (
    "https://stock2.finance.sina.com.cn/futures/api/jsonp.php/var%20t=/"
    "GlobalFuturesService.getGlobalFuturesMinLine?symbol=GC"
)
CNY_MINLINE_URL = (
    "https://vip.stock.finance.sina.com.cn/forex/api/jsonp.php/"
    "var%20_fx_susdcny=/NewForexService.getMinKline"
    "?symbol=fx_susdcny&scale=1&datalen=1000"
)
# 参考区间半宽（元/克）：覆盖银行买卖点差/手续费差异，仅作估算缓冲。
DEFAULT_BAND_YUAN = 4.0
PREMIUM_WINDOW = 180
MAX_PREMIUM_ABS = 100.0
# 溢价样本有效期：超过 24 小时的样本不再参与估算（开盘后只沿用当日/隔夜有效样本）。
PREMIUM_TTL_SECONDS = 24 * 3600
# 开盘后前 10 分钟为跳空观察期：样本仍记录，但有其他有效样本时不参与中位数。
PREMIUM_WARMUP_MINUTES = 10
MIN_BUCKET_SAMPLES = 3
# 溢价波动较大时，参考区间最多在基础带宽上再放宽 4 元/克。
MAX_DYNAMIC_BAND_EXTRA = 4.0
# 报价新鲜度阈值：超过阈值就在页脚提示并加宽参考区间。
STALE_XAU_SECONDS = 10 * 60
STALE_FX_SECONDS = 30 * 60
SEVERE_XAU_SECONDS = 30 * 60
SEVERE_FX_SECONDS = 12 * 3600
STALE_BAND_EXTRA_MODERATE = 2.0
STALE_BAND_EXTRA_SEVERE = 4.0


@dataclass(frozen=True, slots=True)
class ReferenceProduct:
    """积存金参考品种：基础区间和可选溢价修正（估算缓冲，非银行官方点差）。"""

    key: str
    label: str
    band: float
    bias: float = 0.0
    spread: float = 0.0
    custom: bool = False


REFERENCE_PRODUCTS: dict[str, ReferenceProduct] = {
    "generic": ReferenceProduct("generic", "通用积存金", 4.0, 0.0, 4.0),
    "icbc": ReferenceProduct("icbc", "工行积存金", 5.0, 0.0, 5.0),
    "czb": ReferenceProduct("czb", "浙商积存金", 5.0, 0.0, 5.0),
}
DEFAULT_REFERENCE_PRODUCT = "generic"


def _bounded_float(raw: Any, low: float, high: float) -> float | None:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    value = float(raw)
    if not math.isfinite(value):
        return None
    return round(min(high, max(low, value)), 2)


def get_reference_product(
    key: str | None, overrides: dict[str, Any] | None = None
) -> ReferenceProduct:
    """品种预设；overrides[key] 可覆盖 spread / bias / band（仍限制在合理范围）。"""

    base = REFERENCE_PRODUCTS.get(
        key or DEFAULT_REFERENCE_PRODUCT, REFERENCE_PRODUCTS[DEFAULT_REFERENCE_PRODUCT]
    )
    raw = overrides.get(base.key) if isinstance(overrides, dict) else None
    if not isinstance(raw, dict):
        return base
    spread = _bounded_float(raw.get("spread"), 0.0, 50.0)
    bias = _bounded_float(raw.get("bias"), -50.0, 50.0)
    band = _bounded_float(raw.get("band"), 0.5, 30.0)
    if spread is None and bias is None and band is None:
        return base
    return replace(
        base,
        spread=base.spread if spread is None else spread,
        bias=base.bias if bias is None else bias,
        band=base.band if band is None else band,
        custom=True,
    )


def _positive(raw: Any) -> float | None:
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value) or value <= 0:
        return None
    return value


def _quote_timestamp(date_text: str, clock_text: str) -> str | None:
    date_text = date_text.strip()
    clock_text = clock_text.strip()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", date_text):
        return None
    if not re.match(r"^\d{2}:\d{2}:\d{2}$", clock_text):
        return None
    return f"{date_text} {clock_text}"


@dataclass(slots=True)
class IntlReference:
    """伦敦金现（USD/金衡盎司）与离岸人民币（CNY/USD）的买卖盘快照。"""

    xau_bid: float
    xau_ask: float
    cnh_bid: float
    cnh_ask: float
    xau_time: str
    fx_time: str
    fetched_at: float
    provider: str = SINA_REFERENCE_PROVIDER

    @property
    def xau_usd(self) -> float:
        return (self.xau_bid + self.xau_ask) / 2.0

    @property
    def usdcnh(self) -> float:
        return (self.cnh_bid + self.cnh_ask) / 2.0

    @property
    def intl_cny_g(self) -> float:
        return self.xau_usd * self.usdcnh / TROY_OUNCE_GRAMS

    @property
    def ref_time(self) -> str:
        return max(self.xau_time, self.fx_time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "xau_bid": self.xau_bid,
            "xau_ask": self.xau_ask,
            "cnh_bid": self.cnh_bid,
            "cnh_ask": self.cnh_ask,
            "xau_time": self.xau_time,
            "fx_time": self.fx_time,
            "fetched_at": self.fetched_at,
            "provider": self.provider,
        }

    @classmethod
    def from_dict(cls, data: Any) -> "IntlReference":
        if not isinstance(data, dict):
            raise ValueError("reference 不是对象")
        ref = cls(
            xau_bid=float(data["xau_bid"]),
            xau_ask=float(data["xau_ask"]),
            cnh_bid=float(data["cnh_bid"]),
            cnh_ask=float(data["cnh_ask"]),
            xau_time=str(data["xau_time"]),
            fx_time=str(data["fx_time"]),
            fetched_at=float(data.get("fetched_at") or 0.0),
            provider=str(data.get("provider") or SINA_REFERENCE_PROVIDER),
        )
        if min(ref.xau_bid, ref.xau_ask, ref.cnh_bid, ref.cnh_ask) <= 0:
            raise ValueError("reference 价格无效")
        return ref


def parse_sina_reference(text: str, *, fetched_at: float | None = None) -> IntlReference:
    """解析新浪 hf_XAU（伦敦金现）与 fx_susdcnh（离岸人民币）的 GBK 响应。"""

    if not isinstance(text, str):
        raise MarketDataError("国际金参考数据格式无效")
    quotes = dict(re.findall(r'var hq_str_([A-Za-z0-9_]+)="([^"]*)"', text))
    xau_raw = quotes.get("hf_XAU")
    cnh_raw = quotes.get("fx_susdcnh")
    if not xau_raw or not cnh_raw:
        raise MarketDataError("伦敦金或离岸人民币报价缺失")
    xf = xau_raw.split(",")
    cf = cnh_raw.split(",")
    if len(xf) < 14 or len(cf) < 18:
        raise MarketDataError("国际金参考报价字段不足")

    xau_last = _positive(xf[0])
    xau_bid = _positive(xf[2])
    xau_ask = _positive(xf[3])
    if xau_bid is None or xau_ask is None:
        if xau_last is None:
            raise MarketDataError("伦敦金报价无效")
        xau_bid = xau_ask = xau_last
    if xau_bid > xau_ask:
        xau_bid, xau_ask = xau_ask, xau_bid

    cnh_bid = _positive(cf[1])
    cnh_ask = _positive(cf[2])
    cnh_last = _positive(cf[8])
    if cnh_bid is None or cnh_ask is None:
        if cnh_last is None:
            raise MarketDataError("离岸人民币报价无效")
        cnh_bid = cnh_ask = cnh_last
    if cnh_bid > cnh_ask:
        cnh_bid, cnh_ask = cnh_ask, cnh_bid
    if not (3.0 < (cnh_bid + cnh_ask) / 2.0 < 20.0):
        raise MarketDataError("离岸人民币汇率超出合理范围")

    xau_time = _quote_timestamp(xf[12], xf[6])
    if xau_time is None:
        raise MarketDataError("伦敦金报价时间无效")
    fx_date = cf[17] if len(cf) > 17 and cf[17].strip() else now_beijing().strftime("%Y-%m-%d")
    fx_time = _quote_timestamp(fx_date, cf[0])
    if fx_time is None:
        raise MarketDataError("离岸人民币报价时间无效")

    return IntlReference(
        xau_bid=xau_bid,
        xau_ask=xau_ask,
        cnh_bid=cnh_bid,
        cnh_ask=cnh_ask,
        xau_time=xau_time,
        fx_time=fx_time,
        fetched_at=fetched_at if fetched_at is not None else time.time(),
    )


def fetch_international_reference(timeout: float = 8.0) -> IntlReference:
    """优先新浪实时；失败时切换备用源（gold-api + 东方财富，再退到 open.er-api）。"""

    primary_error: Exception | None = None
    try:
        text = _fetch_text(REFERENCE_URL, SINA_HEADERS, timeout, "gbk")
        return parse_sina_reference(text)
    except Exception as exc:  # noqa: BLE001 - 任何主源故障都切换备用
        primary_error = exc
        log.info("新浪国际金参考不可用，尝试备用源: %s", exc)
    try:
        reference = fetch_backup_international_reference(timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        raise MarketDataError(
            f"国际金参考全部不可用（新浪：{primary_error}；备用：{exc}）"
        ) from exc
    log.info(
        "国际金参考已切换备用源 provider=%s xau=%.2f usdcnh=%.4f",
        reference.provider,
        reference.xau_usd,
        reference.usdcnh,
    )
    return reference


def reference_source_label(provider: str) -> str:
    label = REFERENCE_PROVIDER_LABELS.get(provider)
    return f"{label} · {REFERENCE_SOURCE}" if label else REFERENCE_SOURCE


def quote_timestamp_epoch(stamp: str | None) -> float | None:
    if not isinstance(stamp, str) or not stamp.strip():
        return None
    try:
        dt = datetime.strptime(stamp.strip()[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    return dt.replace(tzinfo=BEIJING_TZ).timestamp()


def quote_age_seconds(stamp: str | None, *, now: float | None = None) -> float | None:
    epoch = quote_timestamp_epoch(stamp)
    if epoch is None:
        return None
    current = time.time() if now is None else float(now)
    return max(0.0, current - epoch)


def quote_ages(
    reference: IntlReference, *, now: float | None = None
) -> tuple[float | None, float | None]:
    """返回（伦敦金年龄秒，汇率年龄秒）；缺失时间戳时用 fetched_at 估算。"""

    current = time.time() if now is None else float(now)
    fallback = max(0.0, current - float(reference.fetched_at))
    xau = quote_age_seconds(reference.xau_time, now=current)
    fx = quote_age_seconds(reference.fx_time, now=current)
    return fallback if xau is None else xau, fallback if fx is None else fx


def _age_vs_fetched(stamp: str, fetched_at: float) -> float:
    age = quote_age_seconds(stamp, now=fetched_at)
    return 0.0 if age is None else age


def stale_band_extra(xau_age: float | None, fx_age: float | None) -> float:
    """报价陈旧时额外加宽参考区间，避免过旧汇率给出过窄的错误区间。"""

    xau = 0.0 if xau_age is None else max(0.0, float(xau_age))
    fx = 0.0 if fx_age is None else max(0.0, float(fx_age))
    if xau > SEVERE_XAU_SECONDS or fx > SEVERE_FX_SECONDS:
        return STALE_BAND_EXTRA_SEVERE
    if xau > STALE_XAU_SECONDS or fx > STALE_FX_SECONDS:
        return STALE_BAND_EXTRA_MODERATE
    return 0.0


def quote_warnings(xau_age: float | None, fx_age: float | None) -> tuple[str, ...]:
    warnings: list[str] = []
    if xau_age is not None and xau_age > STALE_XAU_SECONDS:
        warnings.append("金价延迟")
    if fx_age is not None and fx_age > STALE_FX_SECONDS:
        warnings.append("汇率延迟")
    return tuple(warnings)


def warning_summary(warnings: Iterable[str]) -> str:
    items = [str(item) for item in warnings if item]
    if not items:
        return ""
    if "金价延迟" in items and "汇率延迟" in items:
        return "报价延迟"
    return items[0]


def format_quote_age(age: float | None) -> str:
    if age is None:
        return "未知"
    seconds = max(0, int(round(age)))
    if seconds < 60:
        return f"{seconds} 秒前"
    if seconds < 3600:
        return f"{seconds // 60} 分钟前"
    if seconds < 86400:
        hours, rem = divmod(seconds, 3600)
        return f"{hours} 小时 {rem // 60} 分前"
    days, rem = divmod(seconds, 86400)
    return f"{days} 天 {rem // 3600} 小时前"


def _epoch_to_beijing(raw: Any) -> str | None:
    try:
        stamp = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(stamp) or stamp <= 0:
        return None
    # 兼容毫秒时间戳
    if stamp > 1e12:
        stamp /= 1000.0
    try:
        return datetime.fromtimestamp(stamp, BEIJING_TZ).strftime("%Y-%m-%d %H:%M:%S")
    except (OverflowError, OSError, ValueError):
        return None


def _iso_to_beijing(raw: Any) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    try:
        return dt.astimezone(BEIJING_TZ).strftime("%Y-%m-%d %H:%M:%S")
    except (OverflowError, OSError, ValueError):
        return None


def parse_gold_api(text: str, *, fetched_at: float | None = None) -> tuple[float, str]:
    """解析 gold-api 的 XAU/USD 单点报价（无买卖盘，按单一价格当作中间价）。"""

    try:
        payload = json.loads(text)
    except (TypeError, json.JSONDecodeError) as exc:
        raise MarketDataError("备用伦敦金报价解析失败") from exc
    if not isinstance(payload, dict):
        raise MarketDataError("备用伦敦金报价格式无效")
    price = _positive(payload.get("price"))
    if price is None or not (100.0 < price < 100000.0):
        raise MarketDataError("备用伦敦金报价无效")
    stamp = _iso_to_beijing(payload.get("updatedAt")) or _epoch_to_beijing(
        time.time() if fetched_at is None else fetched_at
    )
    if stamp is None:
        raise MarketDataError("备用伦敦金报价时间无效")
    return price, stamp


def parse_eastmoney_cnh(text: str, *, fetched_at: float | None = None) -> tuple[float, str]:
    """解析东方财富 USDCNH 快照（f43 现价，四位小数放大 10000，f86 为时间戳）。"""

    try:
        payload = json.loads(text)
    except (TypeError, json.JSONDecodeError) as exc:
        raise MarketDataError("备用离岸人民币报价解析失败") from exc
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        raise MarketDataError("备用离岸人民币报价格式无效")
    raw = _positive(data.get("f43"))
    rate = raw / 10000.0 if raw is not None else None
    if rate is None or not (3.0 < rate < 20.0):
        raise MarketDataError("备用离岸人民币报价无效")
    fetch_stamp = time.time() if fetched_at is None else fetched_at
    stamp = _epoch_to_beijing(data.get("f86")) or _epoch_to_beijing(fetch_stamp)
    if stamp is None:
        raise MarketDataError("备用离岸人民币报价时间无效")
    return rate, stamp


def parse_er_api(text: str, *, fetched_at: float | None = None) -> tuple[float, str]:
    """解析 open.er-api 的美元汇率；优先 CNH，其次在岸 CNY（日频备选）。"""

    try:
        payload = json.loads(text)
    except (TypeError, json.JSONDecodeError) as exc:
        raise MarketDataError("备用汇率数据解析失败") from exc
    rates = payload.get("rates") if isinstance(payload, dict) else None
    if not isinstance(rates, dict):
        raise MarketDataError("备用汇率数据格式无效")
    rate = _positive(rates.get("CNH")) or _positive(rates.get("CNY"))
    if rate is None or not (3.0 < rate < 20.0):
        raise MarketDataError("备用汇率数据无效")
    fetch_stamp = time.time() if fetched_at is None else fetched_at
    stamp = _epoch_to_beijing(payload.get("time_last_update_unix")) or _epoch_to_beijing(
        fetch_stamp
    )
    if stamp is None:
        raise MarketDataError("备用汇率时间无效")
    return rate, stamp


def parse_tencent_fx(text: str, *, fetched_at: float | None = None) -> tuple[float, str]:
    """解析腾讯实时外汇 USD/CNY（在岸）行情；作为汇率实时备用源。"""

    match = re.search(r'v_whUSDCNY="([^"]*)"', text or "")
    if not match:
        raise MarketDataError("腾讯汇率报价格式无效")
    fields = match.group(1).split("~")
    if len(fields) < 7:
        raise MarketDataError("腾讯汇率报价字段不足")
    rate = _positive(fields[3])
    if rate is None or not (3.0 < rate < 20.0):
        raise MarketDataError("腾讯汇率报价无效")
    stamp: str | None = None
    raw_stamp = fields[5].strip()
    if re.match(r"^\d{14}$", raw_stamp):
        try:
            dt = datetime.strptime(raw_stamp, "%Y%m%d%H%M%S").replace(tzinfo=BEIJING_TZ)
            stamp = dt.strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            stamp = None
    if stamp is None:
        fetch_stamp = time.time() if fetched_at is None else fetched_at
        stamp = datetime.fromtimestamp(fetch_stamp, BEIJING_TZ).strftime("%Y-%m-%d %H:%M:%S")
    return rate, stamp


def _fetch_backup_gold(timeout: float) -> tuple[float, str]:
    return parse_gold_api(_fetch_text(GOLD_API_URL, PLAIN_HEADERS, timeout, "utf-8"))


def _fetch_backup_eastmoney_cnh(timeout: float) -> tuple[float, str]:
    return parse_eastmoney_cnh(_fetch_text(EM_CNH_URL, PLAIN_HEADERS, timeout, "utf-8"))


def _fetch_backup_tencent_fx(timeout: float) -> tuple[float, str]:
    return parse_tencent_fx(_fetch_text(TENCENT_FX_URL, PLAIN_HEADERS, timeout, "gbk"))


def _fetch_backup_er_fx(timeout: float) -> tuple[float, str]:
    return parse_er_api(_fetch_text(ER_API_URL, PLAIN_HEADERS, timeout, "utf-8"))


def fetch_backup_international_reference(timeout: float = 8.0) -> IntlReference:
    """备用源：gold-api 伦敦金 + 实时汇率（东财 CNH → 腾讯 CNY）→ open.er-api。"""

    with ThreadPoolExecutor(
        max_workers=4, thread_name_prefix="goldpulse-refbackup"
    ) as pool:
        gold_request = pool.submit(_fetch_backup_gold, timeout)
        em_request = pool.submit(_fetch_backup_eastmoney_cnh, timeout)
        tencent_request = pool.submit(_fetch_backup_tencent_fx, timeout)
        er_request = pool.submit(_fetch_backup_er_fx, timeout)
        xau, xau_time = gold_request.result()
        try:
            rate, fx_time = em_request.result()
            provider = BACKUP_PROVIDER_EASTMONEY
        except Exception as em_error:  # noqa: BLE001 - 东财失败再退到 er-api
            try:
                rate, fx_time = tencent_request.result()
                provider = BACKUP_PROVIDER_TENCENT
            except Exception as tencent_error:  # noqa: BLE001
                try:
                    rate, fx_time = er_request.result()
                    provider = BACKUP_PROVIDER_ER
                except Exception as er_error:  # noqa: BLE001
                    raise MarketDataError(
                        "备用汇率不可用"
                        f"（东方财富：{em_error}；腾讯：{tencent_error}；open.er-api：{er_error}）"
                    ) from er_error
    return IntlReference(
        xau_bid=xau,
        xau_ask=xau,
        cnh_bid=rate,
        cnh_ask=rate,
        xau_time=xau_time,
        fx_time=fx_time,
        fetched_at=time.time(),
        provider=provider,
    )


def _jsonp_payload(text: str) -> Any:
    """从新浪 JSONP 响应中取出 JSON 主体（对象或数组）。"""

    if not isinstance(text, str):
        raise MarketDataError("历史分时数据格式无效")
    start = text.find("({")
    if start == -1:
        start = text.find("([")
    if start == -1:
        raise MarketDataError("历史分时响应不是 JSONP 格式")
    end = text.rfind(")")
    if end <= start:
        raise MarketDataError("历史分时响应不完整")
    raw = text[start + 1 : end].strip().rstrip(";").strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise MarketDataError("历史分时 JSON 解析失败") from exc


_MINUTE_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$")


def parse_gold_minline(text: str) -> list[tuple[str, float]]:
    """解析新浪全球期货伦敦金分时（minLine_1d，价格取每行第 2 列）。"""

    payload = _jsonp_payload(text)
    rows: Any = None
    if isinstance(payload, dict):
        rows = payload.get("minLine_1d")
        if not isinstance(rows, list):
            for value in payload.values():
                if isinstance(value, list) and value:
                    rows = value
                    break
    elif isinstance(payload, list):
        rows = payload
    if not isinstance(rows, list) or not rows:
        raise MarketDataError("伦敦金历史分时为空")

    out: dict[str, float] = {}
    for row in rows:
        if not isinstance(row, list) or len(row) < 2:
            continue
        price = _positive(row[1])
        if price is None:
            continue
        stamp: str | None = None
        for field in reversed(row):
            if isinstance(field, str):
                candidate = field.strip()[:16]
                if _MINUTE_TS_RE.match(candidate):
                    stamp = candidate
                    break
        if stamp is None and len(row) > 4:
            date_text = str(row[0]).strip()
            time_text = str(row[4]).strip()[:5]
            if re.match(r"^\d{4}-\d{2}-\d{2}$", date_text) and re.match(r"^\d{2}:\d{2}$", time_text):
                stamp = f"{date_text} {time_text}"
        if stamp is not None:
            out[stamp] = price
    if not out:
        raise MarketDataError("伦敦金历史分时没有有效点")
    return sorted(out.items())


def parse_cnh_minline(text: str) -> list[tuple[str, float]]:
    """解析新浪离岸人民币 1 分钟 K 线，取每根 K 线的收盘价。"""

    payload = _jsonp_payload(text)
    if not isinstance(payload, list) or not payload:
        raise MarketDataError("离岸人民币历史分时为空")
    out: dict[str, float] = {}
    for item in payload:
        if not isinstance(item, dict):
            continue
        stamp = str(item.get("d") or "").strip()[:16]
        if not _MINUTE_TS_RE.match(stamp):
            continue
        price = _positive(item.get("c")) or _positive(item.get("o"))
        if price is not None:
            out[stamp] = price
    if not out:
        raise MarketDataError("离岸人民币历史分时没有有效点")
    return sorted(out.items())


def _fetch_gold_minline(timeout: float = 10.0) -> list[tuple[str, float]]:
    return parse_gold_minline(_fetch_text(GOLD_MINLINE_URL, SINA_HEADERS, timeout, "utf-8"))


def _fetch_cnh_minline(timeout: float = 10.0) -> list[tuple[str, float]]:
    return parse_cnh_minline(_fetch_text(CNH_MINLINE_URL, SINA_HEADERS, timeout, "utf-8"))


def _fetch_gc_minline(timeout: float = 10.0) -> list[tuple[str, float]]:
    return parse_gold_minline(_fetch_text(GC_MINLINE_URL, SINA_HEADERS, timeout, "utf-8"))


def _fetch_cny_minline(timeout: float = 10.0) -> list[tuple[str, float]]:
    return parse_cnh_minline(_fetch_text(CNY_MINLINE_URL, SINA_HEADERS, timeout, "utf-8"))


HISTORY_PROVIDER_LABELS = {
    "sina": "新浪分时",
    "eastmoney": "东方财富分时（备用）",
    "sina_futures": "新浪备用（COMEX 期金 × 在岸人民币）",
    "cache": "本地缓存",
}


def parse_eastmoney_trends(
    text: str, *, min_value: float = 0.0, max_value: float = 1e12
) -> list[tuple[str, float]]:
    """解析东方财富 trends2 分时（f51 分钟时间戳，f53 价格）为分钟点。"""

    try:
        payload = json.loads(text)
    except (TypeError, json.JSONDecodeError) as exc:
        raise MarketDataError("东方财富备用分时解析失败") from exc
    data = payload.get("data") if isinstance(payload, dict) else None
    trends = data.get("trends") if isinstance(data, dict) else None
    if not isinstance(trends, list) or not trends:
        raise MarketDataError("东方财富备用分时为空")
    out: dict[str, float] = {}
    for item in trends:
        if not isinstance(item, str) or "," not in item:
            continue
        stamp, raw_price = item.split(",", 1)
        stamp = stamp.strip()[:16]
        if not _MINUTE_TS_RE.match(stamp):
            continue
        price = _positive(raw_price)
        if price is not None and min_value < price < max_value:
            out[stamp] = price
    if not out:
        raise MarketDataError("东方财富备用分时没有有效点")
    return sorted(out.items())


def _fetch_eastmoney_gold_trends(timeout: float = 10.0) -> list[tuple[str, float]]:
    return parse_eastmoney_trends(
        _fetch_text(EM_XAU_TRENDS_URL, PLAIN_HEADERS, timeout, "utf-8"),
        min_value=100.0,
        max_value=100000.0,
    )


def _fetch_eastmoney_cnh_trends(timeout: float = 10.0) -> list[tuple[str, float]]:
    return parse_eastmoney_trends(
        _fetch_text(EM_CNH_TRENDS_URL, PLAIN_HEADERS, timeout, "utf-8"),
        min_value=3.0,
        max_value=20.0,
    )


def fetch_backup_reference_history(
    start: datetime,
    end: datetime,
    premium: float | None = None,
    timeout: float = 10.0,
) -> list[tuple[str, float]]:
    """备用历史源：东方财富 122.XAU 与 133.USDCNH 分时，按分钟对齐。"""

    with ThreadPoolExecutor(
        max_workers=2, thread_name_prefix="goldpulse-refhist-backup"
    ) as pool:
        gold_future = pool.submit(_fetch_eastmoney_gold_trends, timeout)
        cnh_future = pool.submit(_fetch_eastmoney_cnh_trends, timeout)
        gold_points = gold_future.result()
        cnh_points = cnh_future.result()
    points = build_reference_history(gold_points, cnh_points, start, end, premium)
    if not points:
        raise MarketDataError("东方财富备用历史没有有效对齐点")
    return points


def fetch_sina_futures_history(
    start: datetime,
    end: datetime,
    premium: float | None = None,
    timeout: float = 10.0,
    *,
    spot_xau_usd: float | None = None,
) -> list[tuple[str, float]]:
    """第二备用历史源：新浪 COMEX 期金 GC + 在岸 USD/CNY。

    期金相对伦敦金现存在基差；若提供当前现货价，按历史最后一个期金点
    与现货的比率做一次性校准，避免把期货升水当成参考溢价。
    """

    with ThreadPoolExecutor(
        max_workers=2, thread_name_prefix="goldpulse-refhist-futures"
    ) as pool:
        gold_future = pool.submit(_fetch_gc_minline, timeout)
        cny_future = pool.submit(_fetch_cny_minline, timeout)
        gold_points = gold_future.result()
        cny_points = cny_future.result()
    if spot_xau_usd and gold_points:
        last_gold = _positive(gold_points[-1][1])
        spot = _positive(spot_xau_usd)
        if last_gold is not None and spot is not None:
            ratio = spot / last_gold
            if 0.75 <= ratio <= 1.25:
                gold_points = [(ts, value * ratio) for ts, value in gold_points]
    points = build_reference_history(gold_points, cny_points, start, end, premium)
    if not points:
        raise MarketDataError("新浪备用历史没有有效对齐点")
    return points


def build_reference_history(
    gold_points: Iterable[tuple[str, float]],
    cnh_points: Iterable[tuple[str, float]],
    start: datetime,
    end: datetime,
    premium: float | None = None,
) -> list[tuple[str, float]]:
    """按分钟对齐伦敦金历史分时与离岸人民币 K 线，生成休市参考历史序列。"""

    def to_map(points: Iterable[tuple[str, float]]) -> dict[datetime, float]:
        result: dict[datetime, float] = {}
        for ts, price in points:
            try:
                dt = datetime.strptime(ts, "%Y-%m-%d %H:%M").replace(tzinfo=BEIJING_TZ)
            except (TypeError, ValueError):
                continue
            value = _positive(price)
            if value is not None:
                result[dt] = value
        return result

    gold_map, cnh_map = to_map(gold_points), to_map(cnh_points)
    if not gold_map or not cnh_map:
        return []
    start_min = start.astimezone(BEIJING_TZ).replace(second=0, microsecond=0)
    end_min = end.astimezone(BEIJING_TZ).replace(second=0, microsecond=0)
    if end_min < start_min:
        return []
    premium_value = 0.0 if premium is None else float(premium)
    minutes = sorted(set(gold_map) | set(cnh_map))
    out: list[tuple[str, float]] = []
    last_gold: float | None = None
    last_cnh: float | None = None
    gold_stamp: datetime | None = None
    cnh_stamp: datetime | None = None
    for minute in minutes:
        if minute in gold_map:
            last_gold, gold_stamp = gold_map[minute], minute
        if minute in cnh_map:
            last_cnh, cnh_stamp = cnh_map[minute], minute
        if last_gold is None or last_cnh is None or gold_stamp is None or cnh_stamp is None:
            continue
        if minute - gold_stamp > timedelta(minutes=3) or minute - cnh_stamp > timedelta(minutes=3):
            continue
        if minute < start_min or minute > end_min:
            continue
        value = last_gold * last_cnh / TROY_OUNCE_GRAMS + premium_value
        out.append((minute.strftime("%Y-%m-%d %H:%M"), value))
    return out


def fetch_reference_history(
    start: datetime,
    end: datetime,
    premium: float | None = None,
    timeout: float = 10.0,
) -> list[tuple[str, float]]:
    """优先新浪，失败或为空时切东方财富备用分时。"""

    points, _provider = fetch_reference_history_provider(start, end, premium, timeout)
    return points


def fetch_reference_history_provider(
    start: datetime,
    end: datetime,
    premium: float | None = None,
    timeout: float = 10.0,
    *,
    spot_xau_usd: float | None = None,
) -> tuple[list[tuple[str, float]], str]:
    """返回（历史点，数据源 mark）；新浪 → 东方财富 → 新浪 GC/CNY 三级回退。"""

    primary_error: Exception | None = None
    try:
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="goldpulse-refhist") as pool:
            gold_future = pool.submit(_fetch_gold_minline, timeout)
            cnh_future = pool.submit(_fetch_cnh_minline, timeout)
            gold_points = gold_future.result()
            cnh_points = cnh_future.result()
        points = build_reference_history(gold_points, cnh_points, start, end, premium)
        if points:
            return points, "sina"
        primary_error = MarketDataError("新浪历史分时没有对齐点")
    except Exception as exc:  # noqa: BLE001 - 任何主历史源失败都切备用
        primary_error = exc
        log.info("新浪历史回补不可用，尝试东方财富备用历史源: %s", exc)
    try:
        points = fetch_backup_reference_history(start, end, premium, timeout)
    except Exception as backup_error:  # noqa: BLE001
        try:
            points = fetch_sina_futures_history(
                start, end, premium, timeout, spot_xau_usd=spot_xau_usd
            )
        except Exception as futures_error:  # noqa: BLE001
            raise MarketDataError(
                "休市历史回补全部不可用"
                f"（新浪：{primary_error}；东方财富：{backup_error}；新浪备用：{futures_error}）"
            ) from futures_error
        log.info("休市历史回补已切换新浪期金/在岸人民币备用源 points=%d", len(points))
        return points, "sina_futures"
    log.info("休市历史回补已切换东方财富备用源 points=%d", len(points))
    return points, "eastmoney"


PREMIUM_BUCKETS = ("day", "night", "other")


def _minutes_of_day(ts: float) -> int:
    try:
        dt = datetime.fromtimestamp(ts, BEIJING_TZ)
    except (OverflowError, OSError, ValueError):
        return -1
    return dt.hour * 60 + dt.minute


def premium_bucket(ts: float) -> str:
    """按北京时间把样本归入日盘、夜盘或其他时段。"""

    minutes = _minutes_of_day(ts)
    if minutes < 0:
        return "other"
    if 9 * 60 <= minutes <= 15 * 60 + 30:
        return "day"
    if minutes >= 20 * 60 or minutes <= 2 * 60 + 30:
        return "night"
    return "other"


def in_premium_warmup(ts: float) -> bool:
    """日盘/夜盘开盘后的前 10 分钟视为跳空观察期。"""

    minutes = _minutes_of_day(ts)
    if minutes < 0:
        return False
    return (9 * 60 <= minutes < 9 * 60 + PREMIUM_WARMUP_MINUTES) or (
        20 * 60 <= minutes < 20 * 60 + PREMIUM_WARMUP_MINUTES
    )


class PremiumTracker:
    """保存 AU9999 − 国际金人民币价的样本，用分时段中位数表示当前国内溢价。

    - 样本按北京时间分为 day / night / other 三个桶，每个桶各自保留最近
      ``window`` 个样本；
    - 超过 ``ttl_seconds`` 的样本自动失效；
    - 计算时优先使用当前时段；当前时段无样本时退回最近一个有样本的时段；
    - 开盘前 10 分钟的样本仅在无其他有效样本时兜底，避免跳空瞬间扭曲中位数；
    - ``stats()`` 同时返回中位数与稳健离散度（1.4826 × MAD），供动态区间使用。
    """

    def __init__(
        self,
        samples: Iterable[Any] | None = None,
        window: int = PREMIUM_WINDOW,
        ttl_seconds: int = PREMIUM_TTL_SECONDS,
    ) -> None:
        self._window = max(1, int(window))
        self._ttl = max(0, int(ttl_seconds))
        self._buckets: dict[str, list[tuple[float, float]]] = {
            key: [] for key in PREMIUM_BUCKETS
        }
        if samples:
            for item in samples:
                try:
                    ts, value = float(item[0]), float(item[1])
                except (TypeError, ValueError, IndexError):
                    continue
                if self._valid(ts, value):
                    self._buckets[premium_bucket(ts)].append((ts, value))
            for key in PREMIUM_BUCKETS:
                self._trim(key)

    @staticmethod
    def _valid(ts: float, value: float) -> bool:
        return (
            math.isfinite(ts)
            and math.isfinite(value)
            and 946_684_800 <= ts <= 4_102_444_800
            and abs(value) <= MAX_PREMIUM_ABS
        )

    def _trim(self, key: str) -> None:
        bucket = self._buckets[key]
        if len(bucket) > self._window:
            self._buckets[key] = bucket[-self._window :]

    def _prune(self, now: float) -> None:
        if self._ttl <= 0:
            return
        cutoff = now - self._ttl
        for key in PREMIUM_BUCKETS:
            bucket = self._buckets[key]
            if bucket:
                self._buckets[key] = [item for item in bucket if item[0] >= cutoff]

    def add(self, premium: float, ts: float | None = None) -> bool:
        value = float(premium)
        stamp = time.time() if ts is None else float(ts)
        if not self._valid(stamp, value):
            return False
        key = premium_bucket(stamp)
        self._buckets[key].append((stamp, value))
        self._trim(key)
        return True

    def _all_valid(self, now: float) -> list[tuple[float, float]]:
        self._prune(now)
        items: list[tuple[float, float]] = []
        for key in PREMIUM_BUCKETS:
            items.extend(self._buckets[key])
        items.sort(key=lambda item: item[0])
        return items

    def stats(self, now: float | None = None) -> tuple[float | None, float | None, int]:
        """返回 (溢价中位数, 稳健离散度, 有效样本总数)。"""

        current = time.time() if now is None else float(now)
        all_items = self._all_valid(current)
        if not all_items:
            return None, None, 0
        current_bucket = premium_bucket(current)
        candidates = self._buckets.get(current_bucket) or []
        if not candidates:
            non_empty = [
                (max(item[0] for item in bucket), key)
                for key, bucket in self._buckets.items()
                if bucket
            ]
            if non_empty:
                candidates = self._buckets[max(non_empty)[1]]
        if len(candidates) < MIN_BUCKET_SAMPLES:
            chosen_values = [value for _, value in all_items]
        else:
            mature = [value for ts, value in candidates if not in_premium_warmup(ts)]
            if mature:
                chosen_values = mature
            else:
                mature_other = []
                for key in PREMIUM_BUCKETS:
                    bucket = self._buckets.get(key) or []
                    values = [
                        (ts, value)
                        for ts, value in bucket
                        if not in_premium_warmup(ts)
                    ]
                    if values:
                        mature_other.append(
                            (max(ts for ts, _ in values), [value for _, value in values])
                        )
                if mature_other:
                    chosen_values = max(mature_other, key=lambda item: item[0])[1]
                else:
                    # 所有有效桶都只有观察期样本时，才用当前时段兜底。
                    chosen_values = [value for _, value in candidates]
        median = float(statistics.median(chosen_values))
        deviation = float(
            statistics.median(abs(value - median) for value in chosen_values)
        )
        return median, 1.4826 * deviation, len(all_items)

    def median(self, now: float | None = None) -> float | None:
        return self.stats(now)[0]

    def dispersion(self, now: float | None = None) -> float | None:
        return self.stats(now)[1]

    def to_list(self, now: float | None = None) -> list[list[float]]:
        current = time.time() if now is None else float(now)
        return [[ts, value] for ts, value in self._all_valid(current)]

    def __len__(self) -> int:
        return len(self._all_valid(time.time()))


def effective_band(base_band: float, dispersion: float | None) -> float:
    """基础区间 + 按溢价离散度自动放宽（最多 +MAX_DYNAMIC_BAND_EXTRA）。"""

    base = max(0.0, float(base_band))
    if dispersion is None or not math.isfinite(float(dispersion)):
        return round(base, 1)
    extra = min(MAX_DYNAMIC_BAND_EXTRA, max(0.0, 1.5 * float(dispersion)))
    return round(base + extra, 1)


@dataclass(slots=True)
class UnifiedChartData:
    """统一交易日走势图的数据：AU9999 实盘段 + 休市带里的估算段。"""

    session_points: list[tuple[int, float, str]]
    session_high: float | None
    session_low: float | None
    prev_close: float
    estimate_x_points: list[tuple[float, float, str]]


@dataclass(slots=True)
class ReferenceEstimate:
    """交给界面展示的休市参考估值（非银行成交价）。"""

    price: float
    low: float
    high: float
    premium: float | None
    calibrated: bool
    points: list[tuple[int, float, str]]
    ref_time: str
    xau_usd: float
    usdcnh: float
    band: float = DEFAULT_BAND_YUAN
    source: str = REFERENCE_SOURCE
    chart: UnifiedChartData | None = None
    reason: str = "closed"
    product: str = DEFAULT_REFERENCE_PRODUCT
    product_label: str = "通用积存金"
    band_base: float = DEFAULT_BAND_YUAN
    dispersion: float | None = None
    provider: str = SINA_REFERENCE_PROVIDER
    backfill: str = "done"
    xau_time: str = ""
    fx_time: str = ""
    spread: float = 0.0
    buy_price: float = 0.0
    sell_price: float = 0.0
    bias: float = 0.0
    xau_age_seconds: float | None = None
    fx_age_seconds: float | None = None
    warnings: tuple[str, ...] = ()
    stale_extra: float = 0.0
    history_provider: str = ""
    recent_view: bool = False
    connect_estimate: bool = True
    product_custom: bool = False


def build_reference_estimate(
    reference: IntlReference,
    premium: float | None,
    points: Iterable[tuple[int, float, str]],
    band: float = DEFAULT_BAND_YUAN,
    chart: UnifiedChartData | None = None,
    *,
    reason: str = "closed",
    product: str = DEFAULT_REFERENCE_PRODUCT,
    dispersion: float | None = None,
    backfill: str = "done",
    xau_age_seconds: float | None = None,
    fx_age_seconds: float | None = None,
    spread: float | None = None,
    bias: float | None = None,
    history_provider: str = "",
    recent_view: bool = False,
    connect_estimate: bool = True,
    product_custom: bool | None = None,
) -> ReferenceEstimate:
    info = get_reference_product(product)
    eff_bias = info.bias if bias is None else max(-50.0, min(50.0, float(bias)))
    eff_spread = info.spread if spread is None else max(0.0, min(50.0, float(spread)))
    base = reference.intl_cny_g + (0.0 if premium is None else float(premium)) + eff_bias
    if xau_age_seconds is None:
        xau_age_seconds = _age_vs_fetched(reference.xau_time, reference.fetched_at)
    if fx_age_seconds is None:
        fx_age_seconds = _age_vs_fetched(reference.fx_time, reference.fetched_at)
    warnings = quote_warnings(xau_age_seconds, fx_age_seconds)
    stale_extra = stale_band_extra(xau_age_seconds, fx_age_seconds)
    half_width = round(effective_band(band, dispersion) + stale_extra, 1)
    return ReferenceEstimate(
        price=base,
        low=max(0.01, base - half_width),
        high=base + half_width,
        premium=premium,
        calibrated=premium is not None,
        points=sorted(list(points), key=lambda p: p[0]),
        ref_time=reference.ref_time,
        xau_usd=reference.xau_usd,
        usdcnh=reference.usdcnh,
        band=half_width,
        source=reference_source_label(reference.provider),
        chart=chart,
        reason=reason,
        product=info.key,
        product_label=info.label,
        band_base=round(max(0.0, float(band)), 1),
        dispersion=dispersion,
        provider=reference.provider,
        backfill=backfill,
        xau_time=reference.xau_time,
        fx_time=reference.fx_time,
        spread=eff_spread,
        buy_price=base + eff_spread / 2.0,
        sell_price=max(0.01, base - eff_spread / 2.0),
        bias=eff_bias,
        xau_age_seconds=xau_age_seconds,
        fx_age_seconds=fx_age_seconds,
        warnings=warnings,
        stale_extra=stale_extra,
        history_provider=history_provider,
        recent_view=recent_view,
        connect_estimate=connect_estimate,
        product_custom=info.custom if product_custom is None else bool(product_custom),
    )
