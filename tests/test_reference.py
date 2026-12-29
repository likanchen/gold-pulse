from __future__ import annotations

import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from goldpulse.market import MarketDataError  # noqa: E402
from goldpulse.reference import (  # noqa: E402
    BACKUP_PROVIDER_EASTMONEY,
    BACKUP_PROVIDER_ER,
    BACKUP_PROVIDER_TENCENT,
    BEIJING_TZ,
    HISTORY_PROVIDER_LABELS,
    PREMIUM_TTL_SECONDS,
    REFERENCE_PRODUCTS,
    IntlReference,
    PremiumTracker,
    TROY_OUNCE_GRAMS,
    build_reference_history,
    build_reference_estimate,
    effective_band,
    fetch_backup_reference_history,
    fetch_international_reference,
    fetch_reference_history_provider,
    fetch_sina_futures_history,
    format_quote_age,
    get_reference_product,
    in_premium_warmup,
    parse_eastmoney_trends,
    parse_eastmoney_cnh,
    parse_er_api,
    parse_gold_api,
    parse_cnh_minline,
    parse_gold_minline,
    parse_sina_reference,
    parse_tencent_fx,
    premium_bucket,
    quote_ages,
    quote_warnings,
    reference_source_label,
    stale_band_extra,
    warning_summary,
)

SINA_REFERENCE_TEXT = (
    'var hq_str_hf_XAU="3594.26,3618.680,3594.26,3594.61,3629.84,3588.97,'
    '15:53:00,3618.68,3620.14,0,0,0,2026-12-22,伦敦金（现货黄金）";\n'
    'var hq_str_fx_susdcnh="15:53:20,6.714000,6.714300,6.709000,88,6.709000,'
    '6.715900,6.707100,6.714000,离岸人民币（香港）,0.070000,0.005000,0.001312,,'
    '6.995700,6.642700,,2026-12-22";'
)

GOLD_MINLINE_TEXT = (
    "/*<script>location.href='//sina.com';</script>*/ var t=("
    '{"minLine_1d":['
    '["2026-12-22","3618.680","LIFFE","","07:00","3620.180","0","0","3619.865","2026-12-22 07:00:00"],'
    '["07:01","3620.000","0","0","3620.100","2026-12-22 07:01:00"],'
    '["15:30","3600.000","0","0","3610.000","2026-12-22 15:30:00"],'
    '["16:00","3590.000","0","0","3600.000","2026-12-22 16:00:00"]'
    "]});"
)

CNH_MINLINE_TEXT = (
    "/*<script>location.href='//sina.com';</script>*/ var _fx_susdcnh=(["
    '{"d":"2026-12-22 15:29:00","o":"6.700000","l":"6.700000","h":"6.700000","c":"6.700000"},'
    '{"d":"2026-12-22 15:30:00","o":"6.710000","l":"6.710000","h":"6.710000","c":"6.710000"},'
    '{"d":"2026-12-22 16:00:00","o":"6.720000","l":"6.720000","h":"6.720000","c":"6.720000"}'
    "]);"
)

GOLD_API_TEXT = (
    '{"currency":"USD","currencySymbol":"$","exchangeRate":1.0,"name":"Gold",'
    '"price":3600.360107,"symbol":"XAU","updatedAt":"2026-12-23T01:29:37Z",'
    '"updatedAtReadable":"a few seconds ago"}'
)
EM_CNH_TEXT = (
    '{"rc":0,"rt":4,"data":{"f43":67113,"f44":67116,"f45":67088,"f46":67107,'
    '"f57":"USDCNH","f58":"美元兑离岸人民币","f60":67110,"f86":1797989450}}'
)
ER_API_TEXT = (
    '{"result":"success","time_last_update_utc":"Wed, 23 Dec 2026 00:02:31 +0000",'
    '"time_last_update_unix":1797984151,"base_code":"USD",'
    '"rates":{"USD":1,"CNH":6.708731,"CNY":6.712404}}'
)
TENCENT_FX_TEXT = (
    'v_whUSDCNY="310~美元人民币~USDCNY~6.7087~0~20261223140619~6.7065~6.7070~'
    '6.7090~6.7042~6.7087~6.7090~0.0022~0.03~-0.02~0.52~0.61~0.13~-3.98~7.0290~6.6449~2026-12-23";'
)
EM_XAU_TRENDS_TEXT = (
    '{"rc":0,"data":{"code":"XAU","trends":["2026-12-22 15:29,3601.10",'
    '"2026-12-22 15:30,3600.00","2026-12-22 16:00,3590.00"]}}'
)
EM_CNH_TRENDS_TEXT = (
    '{"rc":0,"data":{"code":"USDCNH","trends":["2026-12-22 15:29,6.7000",'
    '"2026-12-22 15:30,6.7100","2026-12-22 16:00,6.7200"]}}'
)


class ReferenceParseTests(unittest.TestCase):
    def test_troy_ounce_constant(self):
        self.assertEqual(TROY_OUNCE_GRAMS, 31.1034768)

    def test_parse_sina_reference_uses_bid_ask_mid(self):
        ref = parse_sina_reference(SINA_REFERENCE_TEXT, fetched_at=123.0)
        self.assertAlmostEqual(ref.xau_bid, 3594.26)
        self.assertAlmostEqual(ref.xau_ask, 3594.61)
        self.assertAlmostEqual(ref.cnh_bid, 6.7140)
        self.assertAlmostEqual(ref.cnh_ask, 6.7143)
        self.assertAlmostEqual(ref.xau_usd, (3594.26 + 3594.61) / 2.0)
        self.assertAlmostEqual(ref.usdcnh, (6.7140 + 6.7143) / 2.0)
        self.assertAlmostEqual(
            ref.intl_cny_g,
            ref.xau_usd * ref.usdcnh / 31.1034768,
            places=12,
        )
        self.assertEqual(ref.xau_time, "2026-12-22 15:53:00")
        self.assertEqual(ref.fx_time, "2026-12-22 15:53:20")
        self.assertEqual(ref.ref_time, "2026-12-22 15:53:20")
        self.assertEqual(ref.fetched_at, 123.0)

    def test_parse_rejects_missing_or_insane_quotes(self):
        with self.assertRaises(MarketDataError):
            parse_sina_reference("")
        with self.assertRaises(MarketDataError):
            parse_sina_reference('var hq_str_hf_XAU="3594.26,0,3594.26,3594.61,3629.84,3588.97,15:53:00,3618.68,3620.14,0,0,0,2026-12-22,x";')
        broken_cnh = SINA_REFERENCE_TEXT.replace("6.714000,6.714300", "0,0").replace(
            "6.714000,离岸人民币", "0,离岸人民币"
        )
        with self.assertRaises(MarketDataError):
            parse_sina_reference(broken_cnh)
        absurd_fx = SINA_REFERENCE_TEXT.replace("6.714000,6.714300", "90.0,90.1")
        with self.assertRaises(MarketDataError):
            parse_sina_reference(absurd_fx)

    def test_reference_roundtrip(self):
        ref = parse_sina_reference(SINA_REFERENCE_TEXT, fetched_at=456.0)
        restored = IntlReference.from_dict(ref.to_dict())
        self.assertAlmostEqual(restored.intl_cny_g, ref.intl_cny_g, places=12)
        self.assertEqual(restored.ref_time, ref.ref_time)
        self.assertEqual(restored.fetched_at, 456.0)
        self.assertEqual(restored.provider, "sina")
        old_payload = ref.to_dict()
        old_payload.pop("provider")
        self.assertEqual(IntlReference.from_dict(old_payload).provider, "sina")


class BackupReferenceTests(unittest.TestCase):
    def test_parse_gold_api(self):
        price, stamp = parse_gold_api(GOLD_API_TEXT, fetched_at=1.0)
        self.assertAlmostEqual(price, 3600.360107)
        self.assertEqual(stamp, "2026-12-23 09:29:37")
        with self.assertRaises(MarketDataError):
            parse_gold_api("not-json")
        with self.assertRaises(MarketDataError):
            parse_gold_api('{"price":0,"updatedAt":"2026-12-23T01:29:37Z"}')

    def test_parse_eastmoney_cnh(self):
        rate, stamp = parse_eastmoney_cnh(EM_CNH_TEXT, fetched_at=1.0)
        self.assertAlmostEqual(rate, 6.7113)
        expected = datetime.fromtimestamp(1797989450, BEIJING_TZ).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
        self.assertEqual(stamp, expected)
        with self.assertRaises(MarketDataError):
            parse_eastmoney_cnh('{"data":null}')
        with self.assertRaises(MarketDataError):
            parse_eastmoney_cnh('{"data":{"f43":0,"f86":1}}')
        # 缺少 f86 时退回抓取时间
        no_ts = EM_CNH_TEXT.replace('"f86":1797989450', '"f86":0')
        _rate, fallback_stamp = parse_eastmoney_cnh(no_ts, fetched_at=100.0)
        self.assertEqual(
            fallback_stamp,
            datetime.fromtimestamp(100.0, BEIJING_TZ).strftime("%Y-%m-%d %H:%M:%S"),
        )

    def test_parse_er_api_prefers_cnh(self):
        rate, stamp = parse_er_api(ER_API_TEXT, fetched_at=1.0)
        self.assertAlmostEqual(rate, 6.708731)
        expected = datetime.fromtimestamp(1797984151, BEIJING_TZ).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
        self.assertEqual(stamp, expected)
        cny_only = ER_API_TEXT.replace('"CNH":6.708731,', "")
        rate_cny, _ = parse_er_api(cny_only, fetched_at=1.0)
        self.assertAlmostEqual(rate_cny, 6.712404)
        with self.assertRaises(MarketDataError):
            parse_er_api('{"rates":{}}')

    def test_parse_tencent_fx_offsets_and_gbk(self):
        rate, stamp = parse_tencent_fx(TENCENT_FX_TEXT, fetched_at=1.0)
        self.assertAlmostEqual(rate, 6.7087)
        self.assertEqual(stamp, "2026-12-23 14:06:19")
        no_ts = TENCENT_FX_TEXT.replace("20261223140619", "bad")
        _rate, fallback = parse_tencent_fx(no_ts, fetched_at=1.0)
        self.assertEqual(
            fallback,
            datetime.fromtimestamp(1.0, BEIJING_TZ).strftime("%Y-%m-%d %H:%M:%S"),
        )
        with self.assertRaises(MarketDataError):
            parse_tencent_fx("v_pv_none_match=\"1\";")
        with self.assertRaises(MarketDataError):
            parse_tencent_fx('v_whUSDCNY="310~x~USDCNY~900~0~20261223140619";')

    def test_fetch_prefers_sina_and_falls_back_to_backup(self):
        def fake(url, headers=None, timeout=10.0, encoding="utf-8"):
            if "sinajs.cn" in url:
                return SINA_REFERENCE_TEXT
            raise AssertionError(f"primary ok but fetched {url}")

        with patch("goldpulse.reference._fetch_text", side_effect=fake):
            ref = fetch_international_reference(timeout=1.0)
        self.assertEqual(ref.provider, "sina")

        calls = []

        def backup(url, headers=None, timeout=10.0, encoding="utf-8"):
            calls.append(url)
            if "sinajs.cn" in url:
                raise MarketDataError("sina down")
            if "gold-api.com" in url:
                return GOLD_API_TEXT
            if "eastmoney.com" in url:
                return EM_CNH_TEXT
            if "qt.gtimg.cn" in url:
                return TENCENT_FX_TEXT
            if "er-api.com" in url:
                raise MarketDataError("er down")
            raise AssertionError(url)

        with patch("goldpulse.reference._fetch_text", side_effect=backup):
            ref = fetch_international_reference(timeout=1.0)
        self.assertEqual(ref.provider, BACKUP_PROVIDER_EASTMONEY)
        self.assertAlmostEqual(ref.xau_usd, 3600.360107)
        self.assertAlmostEqual(ref.usdcnh, 6.7113)
        self.assertEqual(ref.xau_time, "2026-12-23 09:29:37")
        self.assertEqual(len(calls), 5)  # 新浪 + gold-api + 东财 + 腾讯 + er-api（并发探测）

        def tencent_backup(url, headers=None, timeout=10.0, encoding="utf-8"):
            if "sinajs.cn" in url:
                raise MarketDataError("sina down")
            if "gold-api.com" in url:
                return GOLD_API_TEXT
            if "eastmoney.com" in url:
                raise MarketDataError("eastmoney down")
            if "qt.gtimg.cn" in url:
                return TENCENT_FX_TEXT
            if "er-api.com" in url:
                return ER_API_TEXT
            raise AssertionError(url)

        with patch("goldpulse.reference._fetch_text", side_effect=tencent_backup):
            ref = fetch_international_reference(timeout=1.0)
        self.assertEqual(ref.provider, BACKUP_PROVIDER_TENCENT)
        self.assertAlmostEqual(ref.usdcnh, 6.7087)
        self.assertEqual(ref.fx_time, "2026-12-23 14:06:19")
        self.assertIn("腾讯", reference_source_label(ref.provider))

        def er_backup(url, headers=None, timeout=10.0, encoding="utf-8"):
            if "sinajs.cn" in url:
                raise MarketDataError("sina down")
            if "gold-api.com" in url:
                return GOLD_API_TEXT
            if "eastmoney.com" in url:
                raise MarketDataError("eastmoney down")
            if "qt.gtimg.cn" in url:
                raise MarketDataError("tencent down")
            if "er-api.com" in url:
                return ER_API_TEXT
            raise AssertionError(url)

        with patch("goldpulse.reference._fetch_text", side_effect=er_backup):
            ref = fetch_international_reference(timeout=1.0)
        self.assertEqual(ref.provider, BACKUP_PROVIDER_ER)
        self.assertAlmostEqual(ref.usdcnh, 6.708731)
        self.assertIn("备用源", reference_source_label(ref.provider))

    def test_fetch_all_fx_backups_fail_reports_error(self):
        def backup(url, headers=None, timeout=10.0, encoding="utf-8"):
            if "sinajs.cn" in url:
                raise MarketDataError("sina down")
            if "gold-api.com" in url:
                return GOLD_API_TEXT
            raise MarketDataError("fx down")

        with patch("goldpulse.reference._fetch_text", side_effect=backup):
            with self.assertRaises(MarketDataError) as ctx:
                fetch_international_reference(timeout=1.0)
        self.assertIn("备用汇率不可用", str(ctx.exception))

    def test_fetch_reports_error_when_all_sources_fail(self):
        with patch(
            "goldpulse.reference._fetch_text",
            side_effect=MarketDataError("network down"),
        ):
            with self.assertRaises(MarketDataError) as ctx:
                fetch_international_reference(timeout=1.0)
        self.assertIn("全部不可用", str(ctx.exception))

    def test_parse_eastmoney_trends_and_history_provider_fallback(self):
        points = parse_eastmoney_trends(
            EM_XAU_TRENDS_TEXT, min_value=100.0, max_value=100000.0
        )
        self.assertEqual(
            points,
            [
                ("2026-12-22 15:29", 3601.10),
                ("2026-12-22 15:30", 3600.00),
                ("2026-12-22 16:00", 3590.00),
            ],
        )
        with self.assertRaises(MarketDataError):
            parse_eastmoney_trends('{"data":{"trends":[]}}')

        start = datetime(2026, 12, 22, 15, 29, tzinfo=BEIJING_TZ)
        end = datetime(2026, 12, 22, 16, 0, tzinfo=BEIJING_TZ)
        with patch(
            "goldpulse.reference._fetch_eastmoney_gold_trends", return_value=points
        ), patch(
            "goldpulse.reference._fetch_eastmoney_cnh_trends",
            return_value=[
                ("2026-12-22 15:30", 6.71),
                ("2026-12-22 16:00", 6.72),
            ],
        ):
            backup_points = fetch_backup_reference_history(start, end, 0.0)
        self.assertEqual([ts for ts, _ in backup_points], ["2026-12-22 15:30", "2026-12-22 16:00"])
        self.assertEqual(HISTORY_PROVIDER_LABELS["eastmoney"], "东方财富分时（备用）")

        with patch(
            "goldpulse.reference._fetch_gold_minline", side_effect=MarketDataError("sina down")
        ), patch(
            "goldpulse.reference._fetch_cnh_minline", return_value=[("2026-12-22 15:30", 6.71)]
        ), patch(
            "goldpulse.reference.fetch_backup_reference_history",
            return_value=[("2026-12-22 15:30", 777.0)],
        ):
            points_out, provider = fetch_reference_history_provider(start, end, 0.0, timeout=1.0)
        self.assertEqual(provider, "eastmoney")
        self.assertEqual(points_out, [("2026-12-22 15:30", 777.0)])

        with patch(
            "goldpulse.reference._fetch_gold_minline",
            return_value=[("2026-12-22 15:30", 3600.0)],
        ), patch(
            "goldpulse.reference._fetch_cnh_minline",
            return_value=[("2026-12-22 15:30", 6.71)],
        ):
            points_out, provider = fetch_reference_history_provider(start, end, 0.0, timeout=1.0)
        self.assertEqual(provider, "sina")
        self.assertEqual(len(points_out), 1)

        with patch(
            "goldpulse.reference._fetch_gold_minline", side_effect=MarketDataError("sina down")
        ), patch(
            "goldpulse.reference._fetch_cnh_minline", return_value=[("2026-12-22 15:30", 6.71)]
        ), patch(
            "goldpulse.reference.fetch_backup_reference_history",
            side_effect=MarketDataError("eastmoney down"),
        ), patch(
            "goldpulse.reference.fetch_sina_futures_history",
            return_value=[("2026-12-22 15:30", 777.0)],
        ) as futures_source:
            points_out, provider = fetch_reference_history_provider(
                start, end, 0.0, timeout=1.0, spot_xau_usd=3600.0
            )
        self.assertEqual(provider, "sina_futures")
        self.assertEqual(points_out, [("2026-12-22 15:30", 777.0)])
        self.assertEqual(futures_source.call_args.kwargs["spot_xau_usd"], 3600.0)
        self.assertEqual(HISTORY_PROVIDER_LABELS["sina_futures"], "新浪备用（COMEX 期金 × 在岸人民币）")

    def test_sina_futures_history_calibrates_futures_basis(self):
        start = datetime(2026, 12, 22, 15, 30, tzinfo=BEIJING_TZ)
        end = datetime(2026, 12, 22, 16, 0, tzinfo=BEIJING_TZ)
        with patch(
            "goldpulse.reference._fetch_gc_minline",
            return_value=[("2026-12-22 15:30", 3600.0), ("2026-12-22 16:00", 3610.0)],
        ), patch(
            "goldpulse.reference._fetch_cny_minline",
            return_value=[("2026-12-22 15:30", 6.71), ("2026-12-22 16:00", 6.72)],
        ):
            points = fetch_sina_futures_history(start, end, 0.0, timeout=1.0, spot_xau_usd=3636.0)
        ratio = 3636.0 / 3610.0
        self.assertEqual([ts for ts, _ in points], ["2026-12-22 15:30", "2026-12-22 16:00"])
        self.assertAlmostEqual(
            points[0][1], 3600.0 * ratio * 6.71 / TROY_OUNCE_GRAMS, places=8
        )
        self.assertAlmostEqual(
            points[1][1], 3610.0 * ratio * 6.72 / TROY_OUNCE_GRAMS, places=8
        )

    def test_quote_ages_warnings_stale_band_and_age_format(self):
        ref = parse_sina_reference(SINA_REFERENCE_TEXT, fetched_at=1.0)
        self.assertEqual(quote_warnings(0, 0), ())
        self.assertEqual(stale_band_extra(0, 0), 0.0)
        self.assertEqual(quote_warnings(601, 0), ("金价延迟",))
        self.assertEqual(quote_warnings(0, 1801), ("汇率延迟",))
        self.assertEqual(quote_warnings(2000, 2000), ("金价延迟", "汇率延迟"))
        self.assertEqual(warning_summary(("金价延迟", "汇率延迟")), "报价延迟")
        self.assertEqual(stale_band_extra(601, 0), 2.0)
        self.assertEqual(stale_band_extra(0, 1801), 2.0)
        self.assertEqual(stale_band_extra(2000, 0), 4.0)
        self.assertEqual(stale_band_extra(0, 13 * 3600), 4.0)
        self.assertEqual(format_quote_age(12), "12 秒前")
        self.assertEqual(format_quote_age(125), "2 分钟前")
        self.assertEqual(format_quote_age(2 * 3600 + 600), "2 小时 10 分前")
        self.assertEqual(format_quote_age(26 * 3600), "1 天 2 小时前")
        self.assertEqual(format_quote_age(None), "未知")

        now = datetime(2026, 12, 22, 15, 58, 20, tzinfo=BEIJING_TZ).timestamp()
        xau_age, fx_age = quote_ages(ref, now=now)
        self.assertAlmostEqual(xau_age, 320.0, places=3)
        self.assertAlmostEqual(fx_age, 300.0, places=3)
        no_stamp = IntlReference(
            xau_bid=1,
            xau_ask=1,
            cnh_bid=1,
            cnh_ask=1,
            xau_time="",
            fx_time="bad",
            fetched_at=now - 100,
        )
        self.assertEqual(quote_ages(no_stamp, now=now), (100.0, 100.0))

    def test_build_estimate_buy_sell_params_and_stale_widening(self):
        ref = parse_sina_reference(SINA_REFERENCE_TEXT, fetched_at=1.0)
        est = build_reference_estimate(
            ref,
            2.0,
            [(0, 778.0, "2026-12-22 15:31")],
            band=4.0,
            xau_age_seconds=0.0,
            fx_age_seconds=0.0,
        )
        self.assertEqual(est.spread, 4.0)
        self.assertAlmostEqual(est.buy_price, est.price + 2.0)
        self.assertAlmostEqual(est.sell_price, est.price - 2.0)
        self.assertEqual(est.warnings, ())
        self.assertEqual(est.stale_extra, 0.0)

        stale = build_reference_estimate(
            ref,
            2.0,
            [],
            band=4.0,
            xau_age_seconds=601.0,
            fx_age_seconds=0.0,
        )
        self.assertEqual(stale.warnings, ("金价延迟",))
        self.assertEqual(stale.stale_extra, 2.0)
        self.assertAlmostEqual(stale.band, 6.0)
        self.assertAlmostEqual(stale.high - stale.price, 6.0)

        severe = build_reference_estimate(
            ref,
            2.0,
            [],
            band=4.0,
            xau_age_seconds=2000.0,
            fx_age_seconds=0.0,
        )
        self.assertEqual(severe.stale_extra, 4.0)
        self.assertAlmostEqual(severe.band, 8.0)

        custom = build_reference_estimate(
            ref,
            2.0,
            [],
            band=7.0,
            product="icbc",
            dispersion=0.0,
            spread=10.0,
            bias=2.0,
            product_custom=True,
            history_provider="eastmoney",
            recent_view=True,
            connect_estimate=False,
        )
        self.assertEqual(custom.product, "icbc")
        self.assertEqual(custom.spread, 10.0)
        self.assertEqual(custom.bias, 2.0)
        self.assertTrue(custom.product_custom)
        self.assertAlmostEqual(custom.price, ref.intl_cny_g + 4.0)
        self.assertAlmostEqual(custom.buy_price, custom.price + 5.0)
        self.assertAlmostEqual(custom.sell_price, custom.price - 5.0)
        self.assertAlmostEqual(custom.high - custom.price, 7.0)
        self.assertEqual(custom.history_provider, "eastmoney")
        self.assertTrue(custom.recent_view)
        self.assertFalse(custom.connect_estimate)

    def test_reference_product_overrides_are_sanitized(self):
        base = REFERENCE_PRODUCTS["icbc"]
        resolved = get_reference_product(
            "icbc", {"icbc": {"spread": 9.0, "bias": -1.5, "band": 6.5, "junk": 4}}
        )
        self.assertTrue(resolved.custom)
        self.assertEqual((resolved.spread, resolved.bias, resolved.band), (9.0, -1.5, 6.5))
        self.assertEqual(base.spread, 5.0)
        clamped = get_reference_product(
            "generic", {"generic": {"spread": -5, "bias": 999, "band": 0.1}}
        )
        self.assertEqual((clamped.spread, clamped.bias, clamped.band), (0.0, 50.0, 0.5))
        ignored = get_reference_product("generic", {"unknown": {"spread": 9.0}})
        self.assertFalse(ignored.custom)
        partial = get_reference_product("czb", {"czb": {"bias": 1.25}})
        self.assertEqual((partial.spread, partial.bias, partial.band), (5.0, 1.25, 5.0))
        self.assertFalse(get_reference_product("czb", {"czb": {"spread": "bad"}}).custom)


class PremiumTrackerTests(unittest.TestCase):
    @staticmethod
    def _ts(hour: int, minute: int = 0, day: int = 22) -> float:
        return datetime(2026, 12, day, hour, minute, tzinfo=BEIJING_TZ).timestamp()

    def test_median_window_and_outlier_guard(self):
        now = self._ts(15, 0)
        tracker = PremiumTracker(window=3)
        self.assertIsNone(tracker.median(now=now))
        self.assertFalse(tracker.add(float("nan")))
        self.assertFalse(tracker.add(1.0, float("nan")))
        self.assertFalse(tracker.add(1000.0))  # 超出合理范围，丢弃
        self.assertTrue(tracker.add(3.0, now - 40))
        self.assertTrue(tracker.add(5.0, now - 30))
        self.assertTrue(tracker.add(1.0, now - 20))
        self.assertAlmostEqual(tracker.median(now=now), 3.0)
        self.assertTrue(tracker.add(7.0, now - 10))
        # 只保留最近 3 个样本：5, 1, 7 → 中位数 5
        self.assertEqual(len(tracker.to_list(now=now)), 3)
        self.assertAlmostEqual(tracker.median(now=now), 5.0)
        self.assertEqual(
            tracker.to_list(now=now), [[now - 30, 5.0], [now - 20, 1.0], [now - 10, 7.0]]
        )

    def test_restore_from_samples(self):
        now = self._ts(15, 0)
        tracker = PremiumTracker(
            [[now - 30, 2.0], [now - 20, 4.0], ["bad", 1.0], [now - 10, 6.0]]
        )
        self.assertAlmostEqual(tracker.median(now=now), 4.0)
        self.assertEqual(len(tracker.to_list(now=now)), 3)

    def test_ttl_discards_old_samples(self):
        now = self._ts(15, 0)
        tracker = PremiumTracker(window=10)
        old = now - PREMIUM_TTL_SECONDS - 60
        self.assertTrue(tracker.add(9.0, old))
        self.assertTrue(tracker.add(2.0, now - 60))
        self.assertAlmostEqual(tracker.median(now=now), 2.0)
        self.assertEqual(tracker.to_list(now=now), [[now - 60, 2.0]])
        # 再过 23 小时多，剩余样本也过期。
        future = now - 60 + PREMIUM_TTL_SECONDS + 1
        self.assertIsNone(tracker.median(now=future))
        self.assertEqual(tracker.to_list(now=future), [])

    def test_session_bucket_preference_and_fallback(self):
        self.assertEqual(premium_bucket(self._ts(10, 0)), "day")
        self.assertEqual(premium_bucket(self._ts(21, 0)), "night")
        self.assertEqual(premium_bucket(self._ts(2, 0)), "night")
        self.assertEqual(premium_bucket(self._ts(16, 0)), "other")

        tracker = PremiumTracker(window=10)
        # 前一晚夜盘溢价 ~7，当天日盘溢价 ~2。
        for minute in (30, 45, 50):
            tracker.add(7.0, self._ts(21, minute, day=21))
        for minute in (10, 20, 30):
            tracker.add(2.0, self._ts(10, minute))

        day_now = self._ts(10, 40)
        self.assertAlmostEqual(tracker.median(now=day_now), 2.0)
        night_now = self._ts(21, 55, day=21)
        self.assertAlmostEqual(tracker.median(now=night_now), 7.0)
        # 收盘后（other 桶为空）退回最近有样本的时段；最近样本是当天日盘。
        closed_now = self._ts(16, 0)
        self.assertAlmostEqual(tracker.median(now=closed_now), 2.0)

    def test_warmup_samples_are_preferred_against_only_when_mature_exists(self):
        self.assertTrue(in_premium_warmup(self._ts(9, 5)))
        self.assertTrue(in_premium_warmup(self._ts(20, 9)))
        self.assertFalse(in_premium_warmup(self._ts(9, 10)))
        self.assertFalse(in_premium_warmup(self._ts(15, 0)))

        now = self._ts(10, 0)
        tracker = PremiumTracker(window=10)
        # 开盘跳空样本：50 / 52，随后回落到 2 / 4。
        for minute, value in ((2, 50.0), (5, 52.0), (15, 2.0), (20, 4.0)):
            self.assertTrue(tracker.add(value, self._ts(9, minute)))
        self.assertAlmostEqual(tracker.median(now=now), 3.0)

        # 只有观察期样本时，兜底使用，避免刚开盘一直“待校准”。
        only_warmup = PremiumTracker(window=10)
        for minute, value in ((2, 50.0), (5, 52.0), (8, 54.0)):
            only_warmup.add(value, self._ts(9, minute))
        self.assertAlmostEqual(only_warmup.median(now=now), 52.0)

    def test_current_bucket_warmup_does_not_hide_mature_other_bucket(self):
        tracker = PremiumTracker(window=10)
        for minute, value in ((10, 2.0), (20, 3.0), (30, 4.0)):
            tracker.add(value, self._ts(21, minute, day=22))
        for minute, value in ((2, 50.0), (5, 52.0), (8, 54.0)):
            tracker.add(value, self._ts(9, minute, day=23))
        self.assertAlmostEqual(tracker.median(now=self._ts(9, 5, day=23)), 3.0)

    def test_invalid_timestamps_are_rejected_without_raising(self):
        tracker = PremiumTracker()
        self.assertFalse(tracker.add(1.0, 1798517918948.0))
        self.assertFalse(tracker.add(1.0, float("inf")))
        self.assertIsNone(tracker.median())
        restored = PremiumTracker([[1798517918948.0, 1.0]])
        self.assertIsNone(restored.median())

    def test_stats_returns_robust_dispersion(self):
        now = self._ts(15, 0)
        tracker = PremiumTracker(window=10)
        for offset, value in enumerate((2.0, 2.1, 2.0, 2.2, 2.1, 2.0)):
            tracker.add(value, now - 60 + offset)
        median, sigma, count = tracker.stats(now=now)
        self.assertAlmostEqual(median, 2.05)
        self.assertGreaterEqual(sigma, 0.0)
        self.assertLess(sigma, 0.3)
        self.assertEqual(count, 6)


class EstimateBuildTests(unittest.TestCase):
    def setUp(self):
        self.ref = parse_sina_reference(SINA_REFERENCE_TEXT, fetched_at=100.0)

    def test_calibrated_estimate_with_band(self):
        points = [(1, 778.0, "2026-12-22 15:32"), (0, 777.5, "2026-12-22 15:31")]
        est = build_reference_estimate(self.ref, 2.8, points)
        self.assertAlmostEqual(est.price, self.ref.intl_cny_g + 2.8)
        self.assertAlmostEqual(est.low, est.price - 4.0)
        self.assertAlmostEqual(est.high, est.price + 4.0)
        self.assertAlmostEqual(est.premium, 2.8)
        self.assertTrue(est.calibrated)
        self.assertEqual([p[0] for p in est.points], [0, 1])
        self.assertEqual(est.ref_time, self.ref.ref_time)
        self.assertAlmostEqual(est.xau_usd, self.ref.xau_usd)
        self.assertAlmostEqual(est.usdcnh, self.ref.usdcnh)

    def test_uncalibrated_estimate_uses_zero_premium(self):
        est = build_reference_estimate(self.ref, None, [], band=2.5)
        self.assertAlmostEqual(est.price, self.ref.intl_cny_g)
        self.assertIsNone(est.premium)
        self.assertFalse(est.calibrated)
        self.assertAlmostEqual(est.low, est.price - 2.5)
        self.assertAlmostEqual(est.high, est.price + 2.5)

    def test_dynamic_band_uses_dispersion_and_caps_extra(self):
        self.assertAlmostEqual(effective_band(4.0, None), 4.0)
        self.assertAlmostEqual(effective_band(4.0, 0.0), 4.0)
        self.assertAlmostEqual(effective_band(4.0, -2.0), 4.0)
        self.assertAlmostEqual(effective_band(4.0, 1.0), 5.5)
        self.assertAlmostEqual(effective_band(5.0, 10.0), 9.0)
        self.assertAlmostEqual(effective_band(4.0, float("nan")), 4.0)
        est = build_reference_estimate(self.ref, 2.0, [], band=4.0, dispersion=1.0)
        self.assertAlmostEqual(est.band, 5.5)
        self.assertAlmostEqual(est.band_base, 4.0)
        self.assertAlmostEqual(est.low, est.price - 5.5)
        self.assertAlmostEqual(est.high, est.price + 5.5)
        self.assertAlmostEqual(est.dispersion, 1.0)

    def test_reference_products_and_reason(self):
        self.assertEqual(get_reference_product(None).key, "generic")
        self.assertEqual(get_reference_product("unknown").key, "generic")
        icbc = get_reference_product("icbc")
        self.assertEqual(icbc.label, "工行积存金")
        self.assertAlmostEqual(icbc.band, 5.0)
        czb = get_reference_product("czb")
        self.assertEqual(czb.label, "浙商积存金")
        est = build_reference_estimate(
            self.ref, 2.0, [], band=icbc.band, reason="delayed", product="icbc"
        )
        self.assertEqual(est.reason, "delayed")
        self.assertEqual(est.product, "icbc")
        self.assertEqual(est.product_label, "工行积存金")
        self.assertAlmostEqual(est.band, 5.0)
        self.assertAlmostEqual(est.price, self.ref.intl_cny_g + 2.0)


class HistoryTests(unittest.TestCase):
    def test_parse_gold_minline(self):
        points = parse_gold_minline(GOLD_MINLINE_TEXT)
        self.assertEqual(
            points,
            [
                ("2026-12-22 07:00", 3618.68),
                ("2026-12-22 07:01", 3620.0),
                ("2026-12-22 15:30", 3600.0),
                ("2026-12-22 16:00", 3590.0),
            ],
        )

    def test_parse_cnh_minline(self):
        points = parse_cnh_minline(CNH_MINLINE_TEXT)
        self.assertEqual(
            points,
            [
                ("2026-12-22 15:29", 6.70),
                ("2026-12-22 15:30", 6.71),
                ("2026-12-22 16:00", 6.72),
            ],
        )

    def test_parse_history_rejects_invalid_payloads(self):
        for parser in (parse_gold_minline, parse_cnh_minline):
            with self.assertRaises(MarketDataError):
                parser("")
            with self.assertRaises(MarketDataError):
                parser("var t=([]);")
            with self.assertRaises(MarketDataError):
                parser("var t=({not-json});")

    def test_build_reference_history_aligns_by_minute_and_range(self):
        gold = parse_gold_minline(GOLD_MINLINE_TEXT)
        cnh = parse_cnh_minline(CNH_MINLINE_TEXT)
        start = datetime(2026, 12, 22, 15, 30, tzinfo=BEIJING_TZ)
        end = datetime(2026, 12, 22, 16, 0, tzinfo=BEIJING_TZ)
        points = build_reference_history(gold, cnh, start, end, premium=2.0)
        self.assertEqual([ts for ts, _ in points], ["2026-12-22 15:30", "2026-12-22 16:00"])
        self.assertAlmostEqual(
            points[0][1], 3600.0 * 6.71 / TROY_OUNCE_GRAMS + 2.0, places=9
        )
        self.assertAlmostEqual(
            points[1][1], 3590.0 * 6.72 / TROY_OUNCE_GRAMS + 2.0, places=9
        )
        # 只取到 15:31 时，会沿用 15:30 的最新伦敦金和汇率，而不是补出 15:31 的假数据。
        shorter = build_reference_history(
            gold,
            cnh,
            start,
            datetime(2026, 12, 22, 15, 31, tzinfo=BEIJING_TZ),
            premium=2.0,
        )
        self.assertEqual([ts for ts, _ in shorter], ["2026-12-22 15:30"])

    def test_build_reference_history_empty_or_reversed(self):
        start = datetime(2026, 12, 22, 16, 0, tzinfo=BEIJING_TZ)
        end = datetime(2026, 12, 22, 15, 30, tzinfo=BEIJING_TZ)
        self.assertEqual(build_reference_history([], [], start, end), [])
        self.assertEqual(
            build_reference_history(parse_gold_minline(GOLD_MINLINE_TEXT), [], start, end),
            [],
        )
        self.assertEqual(
            build_reference_history(
                parse_gold_minline(GOLD_MINLINE_TEXT),
                parse_cnh_minline(CNH_MINLINE_TEXT),
                start,
                end,
            ),
            [],
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
