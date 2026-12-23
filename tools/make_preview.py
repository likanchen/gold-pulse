"""生成文档用预览图（真实行情优先，其次读缓存，最后用示例数据）。

运行：python tools/make_preview.py
输出：preview/goldpulse-card.png、preview/goldpulse-ghost.png
      preview/card@2x.png、preview/ghost@2x.png
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image, ImageColor, ImageDraw, ImageFilter  # noqa: E402
from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtGui import QImage, QPainter  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from goldpulse import theme  # noqa: E402
from goldpulse.market import (  # noqa: E402
    BEIJING_TZ,
    DAY_BAND_END,
    MORNING_GAP_END,
    NIGHT_BAND_END,
    Snapshot,
    classify_market_state,
    fetch_snapshot,
    market_session_open,
)
from goldpulse.reference import (  # noqa: E402
    DEFAULT_BAND_YUAN,
    UnifiedChartData,
    build_reference_estimate,
    fetch_international_reference,
    fetch_reference_history,
)
from goldpulse.settings import Settings  # noqa: E402
from goldpulse.window import OverlayWindow  # noqa: E402


def sample_snapshot() -> Snapshot:
    """网络不可用时的展示样例，数据形状与真实接口一致。"""
    from goldpulse.market import build_snapshot

    now = datetime.now(BEIJING_TZ)
    trends = []
    slots = list(range(0, 391)) + list(range(391, 781))
    price = 789.58
    for i, slot in enumerate(slots):
        drift = -0.12 * i / 60.0 + (i % 17 - 8) * 0.06 + (3.2 if 20 <= i <= 24 else 0)
        if i > 630:
            drift += (i - 630) * 0.006
        price = max(778.0, min(793.0, 789.0 + drift))
        if slot < 391:
            stamp = f"{now.strftime('%Y-%m-%d')} 20:{slot:02d}" if slot < 60 else f"2026-12-21 {20 + slot // 60:02d}:{slot % 60:02d}"
        else:
            minutes = 9 * 60 + (slot - 391) + 1
            stamp = f"{now.strftime('%Y-%m-%d')} {minutes // 60:02d}:{minutes % 60:02d}"
        trends.append(f"{stamp},{price:.2f}")
    quote = {
        "data": {
            "f43": int(778.20 * 100),
            "f44": 79300,
            "f45": 77800,
            "f46": 78749,
            "f57": "AU9999",
            "f58": "黄金9999",
            "f60": 78958,
        }
    }
    return build_snapshot(quote, {"data": {"trends": trends}})


def load_snapshot() -> Snapshot:
    try:
        return fetch_snapshot()
    except Exception as exc:  # noqa: BLE001
        print(f"实时行情不可用（{exc}），尝试读取缓存")
    for candidate in (
        ROOT / ".run-home" / "last_snapshot.json",
        Path.home() / "AppData" / "Roaming" / "GoldPulse" / "last_snapshot.json",
    ):
        try:
            return Snapshot.from_dict(json.loads(candidate.read_text(encoding="utf-8")))
        except Exception:  # noqa: BLE001
            continue
    print("使用内置示例数据")
    return sample_snapshot()


def gradient_background(size: tuple[int, int], top: str, middle: str, bottom: str, blobs) -> Image.Image:
    w, h = size
    # 用 3 像素高的色带做平滑线性插值，避免分段拼接产生横向接缝。
    strip = Image.new("RGB", (1, 3))
    strip.putpixel((0, 0), ImageColor.getrgb(top))
    strip.putpixel((0, 1), ImageColor.getrgb(middle))
    strip.putpixel((0, 2), ImageColor.getrgb(bottom))
    bg = strip.resize((w, h), Image.Resampling.BILINEAR).convert("RGBA")

    glow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(glow)
    for cx, cy, radius, color in blobs:
        draw.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), fill=color)
    glow = glow.filter(ImageFilter.GaussianBlur(90))
    bg.alpha_composite(glow)
    return bg


def render_widget(window: OverlayWindow, scale: int = 2) -> Image.Image:
    image = QImage(window.width() * scale, window.height() * scale, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.scale(scale, scale)
    window.render(painter, QPoint(0, 0), window.rect(), window.RenderFlag.DrawChildren)
    painter.end()
    target = ROOT / "preview" / "_tmp_render.png"
    image.save(str(target))
    rendered = Image.open(target).convert("RGBA")
    target.unlink(missing_ok=True)
    return rendered


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv[:1])
    theme.apply_app_theme(app)
    preview = ROOT / "preview"
    preview.mkdir(exist_ok=True)
    snap = load_snapshot()
    state = classify_market_state(snap.quote_time)
    # 文档图固定展示“交易中”的呼吸端点；若在休市时生成，仅影响这一张图。
    display_state = "trading" if snap.points else state
    synced_at = datetime.now(BEIJING_TZ).strftime("%H:%M:%S")

    normal = OverlayWindow(Settings())
    normal.card.apply_snapshot(snap, display_state, "down", synced_at)
    normal.card.layout().activate()
    normal.ensurePolished()
    card_img = render_widget(normal)
    card_img.save(preview / "card@2x.png")

    normal.card.chart._hover_index = int(len(snap.points) * 0.72) if snap.points else -1
    normal.card.chart.update()
    hover_img = render_widget(normal)
    hover_img.save(preview / "hover@2x.png")

    ghost = OverlayWindow(Settings(display_mode="minimal", minimal_alpha=0.0))
    ghost.set_ghost_mode(True)
    ghost.card.apply_snapshot(snap, display_state, "down", synced_at)
    ghost.card.layout().activate()
    ghost.ensurePolished()
    ghost_img = render_widget(ghost)
    ghost_img.save(preview / "ghost@2x.png")

    # 卡片展示图：深蓝壁纸 + 卡片。
    card_bg = gradient_background(
        (1000, 840),
        "#17314b",
        "#2f5f86",
        "#7a9fbd",
        [
            (760, 100, 330, (245, 208, 140, 90)),
            (150, 760, 360, (40, 150, 210, 90)),
            (120, 160, 220, (110, 160, 230, 70)),
        ],
    )
    card_bg.alpha_composite(card_img, ((1000 - card_img.width) // 2, 72))
    card_bg.convert("RGB").save(preview / "goldpulse-card.png")

    # 全透明展示图：浅色天空壁纸 + 仅数字与折线。
    ghost_bg = gradient_background(
        (1000, 400),
        "#dce8f5",
        "#adc4dd",
        "#7e9fbe",
        [
            (180, 90, 300, (255, 241, 210, 150)),
            (850, 350, 320, (58, 112, 158, 110)),
            (780, 70, 220, (255, 255, 255, 90)),
        ],
    )
    ghost_bg.alpha_composite(ghost_img, ((1000 - ghost_img.width) // 2, (400 - ghost_img.height) // 2))
    ghost_bg.convert("RGB").save(preview / "goldpulse-ghost.png")

    # 休市估算展示图：用实时伦敦金 + 离岸人民币 + 当前 AU9999 溢价构造示例。
    try:
        reference = fetch_international_reference()
        premium = snap.price - reference.intl_cny_g
        if abs(premium) > 100:
            premium = 0.0
        ref_dt = datetime.fromtimestamp(reference.fetched_at, BEIJING_TZ)
        base = reference.intl_cny_g + premium
        points = []
        # 优先用和正式功能相同的分钟历史回补，让预览图展示真实走势。
        try:
            start_dt = datetime.strptime(snap.quote_time[:16], "%Y-%m-%d %H:%M").replace(
                tzinfo=BEIJING_TZ
            ) + timedelta(minutes=1)
            history = fetch_reference_history(start_dt, ref_dt + timedelta(minutes=1), premium)
        except Exception:  # noqa: BLE001
            history = []
        if len(history) >= 2:
            points = [(i, round(value, 2), ts) for i, (ts, value) in enumerate(history)]
        else:
            count = 24
            for i in range(count):
                stamp = (ref_dt - timedelta(minutes=count - 1 - i)).strftime("%Y-%m-%d %H:%M")
                value = base + ((i % 5) - 2) * 0.05 + i * 0.012
                points.append((i, round(value, 2), stamp))
        anchor = datetime.strptime(snap.quote_time[:16], "%Y-%m-%d %H:%M").replace(
            tzinfo=BEIJING_TZ
        ) + timedelta(minutes=1)
        probe = anchor.replace(second=0, microsecond=0) + timedelta(minutes=1)
        next_open = None
        for _ in range(21 * 24 * 60):
            if market_session_open(probe):
                next_open = probe
                break
            probe += timedelta(minutes=1)
        now = datetime.now(BEIJING_TZ)
        gap_end = max(next_open or (anchor + timedelta(hours=6)), now)
        anchor_minutes = anchor.hour * 60 + anchor.minute
        band_morning = 150 < anchor_minutes < 540
        x_start, x_end = (
            (NIGHT_BAND_END, MORNING_GAP_END) if band_morning else (DAY_BAND_END, 1.0)
        )
        gap_total = max(1.0, (gap_end - anchor).total_seconds())
        estimate_x_points = []
        for _idx, value, ts in points:
            dt = datetime.strptime(ts[:16], "%Y-%m-%d %H:%M").replace(tzinfo=BEIJING_TZ)
            fraction = max(0.0, min(1.0, (dt - anchor).total_seconds() / gap_total))
            estimate_x_points.append((x_start + fraction * (x_end - x_start), value, ts))
        chart_data = UnifiedChartData(
            session_points=list(snap.points),
            session_high=snap.high,
            session_low=snap.low,
            prev_close=snap.prev_close,
            estimate_x_points=estimate_x_points,
        )
        estimate = build_reference_estimate(
            reference, premium, points, DEFAULT_BAND_YUAN, chart=chart_data
        )
        estimate_window = OverlayWindow(Settings())
        estimate_window.card.set_refresh_seconds(30)  # 休市时的有效轮询间隔
        estimate_window.card.apply_estimate(estimate)
        estimate_window.card.layout().activate()
        estimate_window.ensurePolished()
        estimate_img = render_widget(estimate_window)
        estimate_img.save(preview / "estimate@2x.png")
        estimate_bg = gradient_background(
            (1000, 840),
            "#1a2733",
            "#334c62",
            "#7c92a8",
            [
                (760, 110, 320, (240, 196, 118, 95)),
                (150, 750, 340, (54, 155, 185, 85)),
            ],
        )
        estimate_bg.alpha_composite(estimate_img, ((1000 - estimate_img.width) // 2, 72))
        estimate_bg.convert("RGB").save(preview / "goldpulse-estimate.png")
    except Exception as exc:  # noqa: BLE001
        print(f"休市估算预览生成失败（不影响其他图片）：{exc}")
    print("已生成 preview/goldpulse-card.png、preview/goldpulse-ghost.png、preview/goldpulse-estimate.png 及 2x 原图")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
