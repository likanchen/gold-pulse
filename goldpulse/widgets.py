"""悬浮窗的全部自绘组件。"""

from __future__ import annotations

import bisect
import math
from typing import Iterable

from PySide6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QPointF,
    QRectF,
    Qt,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetricsF,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from . import MAX_UI_SCALE, MIN_UI_SCALE, theme
from .market import (
    DAY_BAND_END,
    MORNING_GAP_END,
    NIGHT_BAND_END,
    PRIMARY_SOURCE,
    Snapshot,
    unified_slot_x,
)
from .reference import (
    HISTORY_PROVIDER_LABELS,
    TROY_OUNCE_GRAMS,
    ReferenceEstimate,
    format_quote_age,
    warning_summary,
)
from .market_status_ui import MarketStatusStrip

CARD_W = 376
CARD_H = 354
MARKET_STRIP_EXTRA = 34
CARD_H_NO_MARKET = CARD_H - MARKET_STRIP_EXTRA
GHOST_W = 300
GHOST_H = 152
GHOST_STRIP_EXTRA = 26
GHOST_H_NO_MARKET = GHOST_H - GHOST_STRIP_EXTRA
SHADOW_MARGIN = 14
WINDOW_W = CARD_W + SHADOW_MARGIN * 2
WINDOW_H = CARD_H + SHADOW_MARGIN * 2
# 界面缩放到 85% 以下时精简时间轴次要刻度，避免小尺寸下文字拥挤。
COMPACT_AXIS_SCALE = 0.85


def _rounded_path(rect: QRectF, radius: float) -> QPainterPath:
    path = QPainterPath()
    path.addRoundedRect(rect, radius, radius)
    return path


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _px(value: float, scale: float) -> int:
    return max(1, int(round(value * scale)))


# 全透明模式下没有底色托底，所有文字/折线都加一层深色投影保证可读性。
_SHADOW_OFFSETS = ((0.0, 1.2), (1.0, 0.5), (-1.0, 0.4))


def _draw_text_point(p: QPainter, x: float, y: float, text: str, color: QColor) -> None:
    p.setPen(QColor(0, 0, 0, 135))
    for dx, dy in _SHADOW_OFFSETS:
        p.drawText(QPointF(x + dx, y + dy), text)
    p.setPen(color)
    p.drawText(QPointF(x, y), text)


def _draw_text_rect(p: QPainter, rect: QRectF, flags, text: str, color: QColor) -> None:
    p.setPen(QColor(0, 0, 0, 135))
    for dx, dy in _SHADOW_OFFSETS:
        p.drawText(rect.translated(dx, dy), flags, text)
    p.setPen(color)
    p.drawText(rect, flags, text)


def _paint_arrow(p: QPainter, cx: float, cy: float, direction: str, color: QColor) -> None:
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(color)
    if direction == "up":
        p.drawPolygon(
            QPolygonF([QPointF(cx, cy - 3.7), QPointF(cx - 4.1, cy + 3.2), QPointF(cx + 4.1, cy + 3.2)])
        )
    elif direction == "down":
        p.drawPolygon(
            QPolygonF([QPointF(cx, cy + 3.7), QPointF(cx - 4.1, cy - 3.2), QPointF(cx + 4.1, cy - 3.2)])
        )
    else:
        p.drawRoundedRect(QRectF(cx - 4.0, cy - 1.0, 8.0, 2.0), 1.0, 1.0)


def _paint_range_triangle(p: QPainter, cx: float, cy: float, up: bool, color: QColor) -> None:
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(color)
    if up:
        p.drawPolygon(
            QPolygonF([QPointF(cx, cy - 3.1), QPointF(cx - 3.6, cy + 2.8), QPointF(cx + 3.6, cy + 2.8)])
        )
    else:
        p.drawPolygon(
            QPolygonF([QPointF(cx, cy + 3.1), QPointF(cx - 3.6, cy - 2.8), QPointF(cx + 3.6, cy - 2.8)])
        )


# ===========================================================================
# 按钮与徽章
# ===========================================================================

class IconButton(QWidget):
    """自绘的 28×28 图标按钮：refresh / menu。"""

    clicked = Signal()

    def __init__(self, kind: str, tooltip: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.kind = kind
        self._hover = False
        self._down = False
        self._angle = 0.0
        self._scale = 1.0
        self.setFixedSize(28, 28)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(tooltip)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._spin = QVariantAnimation(self)
        self._spin.setStartValue(0.0)
        self._spin.setEndValue(360.0)
        self._spin.setDuration(780)
        self._spin.setLoopCount(-1)
        self._spin.setEasingCurve(QEasingCurve.Type.Linear)
        self._spin.valueChanged.connect(self._set_angle)

    def _set_angle(self, value: float) -> None:
        self._angle = float(value)
        self.update()

    def set_ui_scale(self, scale: float) -> None:
        self._scale = max(MIN_UI_SCALE, min(MAX_UI_SCALE, float(scale)))
        size = _px(28, self._scale)
        self.setFixedSize(size, size)
        self.update()

    def set_spinning(self, spinning: bool) -> None:
        if spinning:
            if self.kind == "refresh" and self._spin.state() != QAbstractAnimation.State.Running:
                self._spin.start()
        else:
            self._spin.stop()
            self._angle = 0.0
            self.update()

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover = False
        self._down = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._down = True
            self.update()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._down:
            self._down = False
            inside = QRectF(self.rect()).contains(event.position())
            self.update()
            if inside:
                self.clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.scale(self._scale, self._scale)
        logical_w = self.width() / self._scale
        logical_h = self.height() / self._scale
        circle = QRectF(1.0, 1.0, logical_w - 2.0, logical_h - 2.0)
        if self._down or self._hover:
            amount = 30 if self._down else 15
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 255, 255, amount))
            p.drawEllipse(circle)

        icon_color = theme.mix(theme.TEXT_SOFT, theme.TEXT, 0.65 if (self._hover or self._down) else 0.2)
        pen = QPen(icon_color, 1.65)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.translate(logical_w / 2.0, logical_h / 2.0)

        if self.kind == "refresh":
            p.save()
            p.rotate(self._angle)
            radius = 5.3
            rect = QRectF(-radius, -radius, radius * 2, radius * 2)
            path = QPainterPath()
            path.arcMoveTo(rect, 60)
            path.arcTo(rect, 60, 272)
            p.drawPath(path)

            end_deg = math.radians(60 + 272)
            ex = radius * math.cos(end_deg)
            ey = -radius * math.sin(end_deg)
            # 圆弧逆时针行进到终点时的切线方向与径向外法线。
            tx, ty = -math.sin(end_deg), -math.cos(end_deg)
            nx, ny = math.cos(end_deg), -math.sin(end_deg)
            tip = QPointF(ex + tx * 2.5, ey + ty * 2.5)
            b1 = QPointF(ex - tx * 2.2 + nx * 2.8, ey - ty * 2.2 + ny * 2.8)
            b2 = QPointF(ex - tx * 2.2 - nx * 2.8, ey - ty * 2.2 - ny * 2.8)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(icon_color)
            p.drawPolygon(QPolygonF([tip, b1, b2]))
            p.restore()
        elif self.kind == "menu":
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(icon_color)
            for dx in (-4.4, 0.0, 4.4):
                p.drawEllipse(QPointF(dx, 0.0), 1.45, 1.45)
        p.end()


class CoinBadge(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._scale = 1.0
        self.setFixedSize(30, 30)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def set_ui_scale(self, scale: float) -> None:
        self._scale = max(MIN_UI_SCALE, min(MAX_UI_SCALE, float(scale)))
        size = _px(30, self._scale)
        self.setFixedSize(size, size)
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        p.scale(self._scale, self._scale)
        center = QPointF(15.0, 15.0)
        halo = QRadialGradient(center, 15.0)
        halo.setColorAt(0.0, QColor(231, 191, 107, 65))
        halo.setColorAt(0.72, QColor(231, 191, 107, 20))
        halo.setColorAt(1.0, QColor(231, 191, 107, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(halo))
        p.drawEllipse(center, 15.0, 15.0)

        coin = QRectF(3.0, 3.0, 24.0, 24.0)
        grad = QLinearGradient(5, 3, 26, 28)
        grad.setColorAt(0.0, QColor("#FAE2A5"))
        grad.setColorAt(0.45, QColor("#E8BF6D"))
        grad.setColorAt(1.0, QColor("#B48338"))
        p.setBrush(QBrush(grad))
        p.setPen(QPen(QColor(255, 240, 200, 70), 1.0))
        p.drawEllipse(coin)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(64, 42, 10, 60), 1.0))
        p.drawEllipse(coin.adjusted(2.4, 2.4, -2.4, -2.4))
        p.setFont(theme.num_font(11, QFont.Weight.Bold))
        p.setPen(QColor("#1E1A11"))
        p.drawText(QRectF(3, 2, 24, 24), Qt.AlignmentFlag.AlignCenter, "Au")
        p.end()


class StatusPill(QWidget):
    STATUS_META = {
        "trading": ("交易中", theme.LIVE),
        "waiting": ("等待开盘", theme.WAIT),
        "closed": ("休市", theme.TEXT_SOFT),
        "offline": ("连接中断", theme.OFFLINE),
        "loading": ("连接中", theme.TEXT_SOFT),
        "estimate": ("参考估算", theme.GOLD),
        "estimate_delayed": ("延迟估算", theme.OFFLINE),
    }
    TOOLTIPS = {
        "trading": "交易中 · 行情实时更新",
        "waiting": "等待开盘 · 即将开始交易",
        "closed": "当前休市 · 展示最近一笔行情",
        "offline": "行情连接中断 · 正在自动重试",
        "loading": "正在连接行情服务器",
        "estimate": "休市参考估算 · 伦敦金现 × 离岸人民币 + 国内溢价（非银行成交价）",
        "estimate_delayed": "行情延迟参考估算 · AU9999 未更新，改用伦敦金现 × 离岸人民币 + 国内溢价（非银行成交价）",
    }

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._state = "loading"
        self._pulse = 0.0
        self._label = "连接中"
        self._accent = theme.TEXT_SOFT
        self._scale = 1.0
        self._logical_width = 58
        self.setFixedHeight(24)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._apply_state()

    def _apply_state(self) -> None:
        self._label, self._accent = self.STATUS_META.get(self._state, self.STATUS_META["loading"])
        self._text_font = theme.ui_font(10.5, QFont.Weight.Medium)
        fm = QFontMetricsF(self._text_font)
        width = math.ceil(9 + 8 + 5 + fm.horizontalAdvance(self._label) + 10)
        self._logical_width = max(58, width)
        self.setFixedWidth(_px(self._logical_width, self._scale))
        self.setToolTip(self.TOOLTIPS.get(self._state, ""))
        self.update()

    def set_ui_scale(self, scale: float) -> None:
        self._scale = max(MIN_UI_SCALE, min(MAX_UI_SCALE, float(scale)))
        self.setFixedHeight(_px(24, self._scale))
        self.setFixedWidth(_px(self._logical_width, self._scale))
        self.update()

    def set_state(self, state: str) -> None:
        if state not in self.STATUS_META:
            state = "loading"
        if state != self._state:
            self._state = state
            self._apply_state()

    def set_pulse(self, pulse: float) -> None:
        if self._state == "trading":
            self._pulse = pulse
            self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.scale(self._scale, self._scale)
        logical_w = self.width() / self._scale
        logical_h = self.height() / self._scale
        rect = QRectF(0.5, 0.5, logical_w - 1.0, logical_h - 1.0)
        accent = theme.color(self._accent)
        p.setPen(QPen(theme.alpha(accent, 52), 1.0))
        p.setBrush(theme.alpha(accent, 21))
        p.drawRoundedRect(rect, rect.height() / 2.0, rect.height() / 2.0)

        cx = 13.5
        cy = rect.center().y()
        if self._state == "trading":
            ring_radius = 2.8 + self._pulse * 4.6
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(theme.alpha(accent, 85 * (1.0 - self._pulse)))
            p.drawEllipse(QPointF(cx, cy), ring_radius, ring_radius)
        if self._state == "loading":
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(theme.alpha(accent, 200), 1.4))
            p.drawEllipse(QPointF(cx, cy), 2.8, 2.8)
        else:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(accent)
            p.drawEllipse(QPointF(cx, cy), 2.7, 2.7)

        p.setFont(self._text_font)
        text_color = theme.mix(accent, theme.TEXT, 0.38) if self._state in ("trading", "waiting") else theme.TEXT_SOFT
        p.setPen(text_color)
        text_rect = QRectF(21, 0, logical_w - 22, logical_h)
        p.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self._label)
        p.end()


# ===========================================================================
# 价格主视觉
# ===========================================================================

class PriceDisplay(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(64)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._price: float | None = None
        self._change = 0.0
        self._change_pct = 0.0
        self._prev_close = 0.0
        self._flash = 0.0
        self._ghost = False
        self._scale = 1.0
        self._estimate_mode = False
        self._premium: float | None = None
        self._estimate_backup = False
        self._estimate_warn = False
        self._buy_price: float | None = None
        self._sell_price: float | None = None
        self._tick_color = theme.UP
        self._flash_anim = QVariantAnimation(self)
        self._flash_anim.setStartValue(1.0)
        self._flash_anim.setEndValue(0.0)
        self._flash_anim.setDuration(1000)
        self._flash_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._flash_anim.valueChanged.connect(self._on_flash)

    def _on_flash(self, value: float) -> None:
        self._flash = float(value)
        self.update()

    def set_ghost(self, ghost: bool) -> None:
        self._ghost = bool(ghost)
        self._update_height()
        self.update()

    def _update_height(self) -> None:
        self.setFixedHeight(_px(42 if self._ghost else 64, self._scale))

    def set_ui_scale(self, scale: float) -> None:
        self._scale = max(MIN_UI_SCALE, min(MAX_UI_SCALE, float(scale)))
        self._update_height()
        self.update()

    def set_data(
        self,
        price: float | None,
        change: float = 0.0,
        change_pct: float = 0.0,
        prev_close: float = 0.0,
        tick_dir: str | None = None,
    ) -> None:
        had_price = self._price is not None
        price_changed = had_price and price is not None and abs(price - (self._price or 0.0)) > 0.0005
        self._estimate_mode = False
        self._premium = None
        self._estimate_backup = False
        self._estimate_warn = False
        self._buy_price = None
        self._sell_price = None
        self._price = price
        self._change = change
        self._change_pct = change_pct
        self._prev_close = prev_close
        if tick_dir in ("up", "down"):
            self._tick_color = theme.UP if tick_dir == "up" else theme.DOWN
        if had_price and price_changed and tick_dir in ("up", "down"):
            self._flash_anim.stop()
            self._flash = 1.0
            self._flash_anim.start()
        self.update()

    def set_estimate(
        self,
        price: float,
        premium: float | None = None,
        calibrated: bool = True,
        backup: bool = False,
        buy_price: float | None = None,
        sell_price: float | None = None,
        warn: bool = False,
    ) -> None:
        self._price = float(price)
        self._change = 0.0
        self._change_pct = 0.0
        self._prev_close = 0.0
        self._estimate_mode = True
        self._premium = premium if calibrated else None
        self._estimate_backup = bool(backup)
        self._estimate_warn = bool(warn)
        self._buy_price = None if buy_price is None else float(buy_price)
        self._sell_price = None if sell_price is None else float(sell_price)
        self._flash_anim.stop()
        self._flash = 0.0
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        p.scale(self._scale, self._scale)
        width = float(self.width()) / self._scale
        ghost = self._ghost

        if ghost:
            # 全透明紧凑排版：数字、箭头、间距一起缩小，约为卡片模式的 70%。
            num_px, prefix_px, unit_px, chip_px = 34.0, 16.0, 9.5, 10.5
            prefix_gap, unit_gap = 2.0, 4.0
            prefix_drop, baseline_top = 1.0, 1.0
            chip_h, chip_y = 22.0, 6.0
            arrow_cx_off, text_x_off, change_gap, chip_trail = 7.8, 14.5, 6.0, 1.0
            arrow_scale = 0.74
        else:
            num_px, prefix_px, unit_px, chip_px = 46.0, 21.0, 11.0, 13.5
            prefix_gap, unit_gap = 3.0, 6.0
            prefix_drop, baseline_top = 2.0, 2.0
            chip_h, chip_y = 28.0, 5.0
            arrow_cx_off, text_x_off, change_gap, chip_trail = 13.5, 22.0, 7.0, 11.0
            arrow_scale = 1.0

        if self._price is None:
            num_font = theme.num_font(num_px, QFont.Weight.DemiBold, 0.3)
            prefix_font = theme.ui_font(prefix_px, QFont.Weight.Medium)
            fm = QFontMetricsF(num_font)
            baseline = baseline_top + fm.ascent()
            p.setFont(prefix_font)
            prefix_w = QFontMetricsF(prefix_font).horizontalAdvance("¥")
            if ghost:
                _draw_text_point(p, 0.0, baseline - prefix_drop, "¥", theme.color(theme.GOLD_BRIGHT))
                p.setFont(num_font)
                _draw_text_point(p, prefix_w + prefix_gap + 2.0, baseline, "--", theme.alpha(theme.TEXT, 230))
            else:
                p.setPen(theme.alpha(theme.GOLD, 180))
                p.drawText(QPointF(0.0, baseline - prefix_drop), "¥")
                p.setFont(num_font)
                p.setPen(theme.alpha(theme.TEXT_MUTED, 180))
                p.drawText(QPointF(prefix_w + 5.0, baseline), "--")
                p.setFont(theme.ui_font(10.5, QFont.Weight.Medium))
                p.setPen(theme.alpha(theme.TEXT_MUTED, 190))
                p.drawText(
                    QRectF(width - 130, 0, 130, 64),
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                    "等待行情",
                )
            p.end()
            return

        num_font = theme.num_font(num_px, QFont.Weight.DemiBold, 0.3)
        prefix_font = theme.ui_font(prefix_px, QFont.Weight.Medium)
        unit_font = theme.ui_font(unit_px, QFont.Weight.Medium)
        chip_font = theme.num_font(chip_px, QFont.Weight.DemiBold, 0.2)
        small_font = theme.ui_font(10, QFont.Weight.Medium)

        fm_num = QFontMetricsF(num_font)
        fm_prefix = QFontMetricsF(prefix_font)
        fm_chip = QFontMetricsF(chip_font)
        baseline = baseline_top + fm_num.ascent()
        num_text = f"{self._price:.2f}"
        num_w = fm_num.horizontalAdvance(num_text)
        prefix_w = fm_prefix.horizontalAdvance("¥")
        x_num = prefix_w + prefix_gap
        unit_text = "元/克"
        unit_x = x_num + num_w + unit_gap

        change_color = theme.color(theme.price_color(self._change))
        direction = "up" if self._change > 1e-9 else ("down" if self._change < -1e-9 else "flat")
        change_text = theme.format_change(self._change)
        pct_text = theme.format_pct(self._change_pct)
        change_w = fm_chip.horizontalAdvance(change_text)
        pct_w = fm_chip.horizontalAdvance(pct_text)
        chip_w = text_x_off + change_w + change_gap + pct_w + chip_trail
        if not ghost:
            chip_w = max(104.0, chip_w)
        chip_x = width - chip_w

        # 价格变动时，在主数字背后闪一下红/绿柔光。
        if not ghost and self._flash > 0.003:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(theme.alpha(self._tick_color, 36 * self._flash))
            p.drawRoundedRect(
                QRectF(x_num - 7.0, baseline - fm_num.ascent() - 2.0, num_w + 14.0, fm_num.height() + 4.0),
                10.0,
                10.0,
            )

        p.setFont(prefix_font)
        prefix_color = theme.color(theme.GOLD_BRIGHT if (ghost or self._flash > 0.45) else theme.GOLD)
        if ghost:
            _draw_text_point(p, 0.0, baseline - prefix_drop, "¥", prefix_color)
        else:
            p.setPen(prefix_color)
            p.drawText(QPointF(0.0, baseline - prefix_drop), "¥")

        p.setFont(num_font)
        normal_color = theme.color("#F7E7C5" if self._estimate_mode else theme.TEXT)
        tick_color = theme.color(self._tick_color)
        text_color = theme.mix(normal_color, tick_color, self._flash * 0.92)
        if ghost:
            _draw_text_point(p, x_num, baseline, num_text, text_color)
        else:
            p.setPen(text_color)
            p.drawText(QPointF(x_num, baseline), num_text)

        p.setFont(unit_font)
        if ghost:
            _draw_text_point(p, unit_x, baseline - prefix_drop, unit_text, theme.alpha(theme.TEXT, 232))
        else:
            p.setPen(theme.alpha(theme.TEXT_SOFT, 235))
            p.drawText(QPointF(unit_x, baseline - prefix_drop), unit_text)

        if self._estimate_mode:
            badge_font = theme.ui_font(10.5 if ghost else 11.5, QFont.Weight.Medium)
            fm_badge = QFontMetricsF(badge_font)
            badge_text = "估算·备用" if self._estimate_backup else "估算"
            badge_w = fm_badge.horizontalAdvance(badge_text)
            if ghost:
                # 全透明模式也画明显胶囊：报价陈旧/备用时用警示色区分。
                accent = theme.OFFLINE if self._estimate_warn else theme.GOLD_BRIGHT
                pill_w = badge_w + 14.0
                pill_rect = QRectF(width - pill_w, chip_y, pill_w, chip_h - 2.0)
                p.setPen(QPen(theme.alpha(accent, 150), 1.0))
                p.setBrush(theme.alpha(accent, 34))
                p.drawRoundedRect(pill_rect, (chip_h - 2.0) / 2.0, (chip_h - 2.0) / 2.0)
                _draw_text_rect(
                    p,
                    pill_rect,
                    Qt.AlignmentFlag.AlignCenter,
                    badge_text,
                    theme.alpha(accent, 255),
                )
            else:
                accent = theme.OFFLINE if self._estimate_warn else theme.GOLD
                accent_text = theme.OFFLINE if self._estimate_warn else theme.GOLD_BRIGHT
                pill_w = max(52.0, badge_w + 24.0)
                pill_rect = QRectF(width - pill_w, chip_y, pill_w, chip_h)
                p.setPen(QPen(theme.alpha(accent, 80), 1.0))
                p.setBrush(theme.alpha(accent, 24))
                p.drawRoundedRect(pill_rect, chip_h / 2.0, chip_h / 2.0)
                p.setFont(badge_font)
                p.setPen(theme.color(accent_text))
                p.drawText(pill_rect, Qt.AlignmentFlag.AlignCenter, badge_text)
                p.setFont(small_font)
                if self._buy_price is not None and self._sell_price is not None:
                    sub_text = f"买 {self._buy_price:.2f} · 卖 {self._sell_price:.2f}"
                    p.setPen(
                        theme.alpha(theme.OFFLINE if self._estimate_warn else theme.TEXT_MUTED, 240)
                    )
                else:
                    sub_text = (
                        f"溢价 {self._premium:+.2f} 元/克"
                        if self._premium is not None
                        else "溢价待校准"
                    )
                    p.setPen(theme.alpha(theme.TEXT_MUTED, 240))
                p.drawText(
                    QRectF(width - 190.0, chip_y + chip_h + 3.0, 190.0, 16.0),
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                    sub_text,
                )
            p.end()
            return

        # 涨跌胶囊（全透明模式只保留箭头与数字）
        if not ghost:
            chip_rect = QRectF(chip_x, chip_y, chip_w, chip_h)
            p.setPen(QPen(theme.alpha(change_color, 62), 1.0))
            p.setBrush(theme.alpha(change_color, 28))
            p.drawRoundedRect(chip_rect, chip_h / 2.0, chip_h / 2.0)
        cx = chip_x + arrow_cx_off
        cy = chip_y + chip_h / 2.0
        if ghost:
            for dx, dy in ((0.0, 1.3), (1.0, 0.6)):
                p.save()
                p.translate(cx + dx, cy + dy)
                p.scale(arrow_scale, arrow_scale)
                _paint_arrow(p, 0.0, 0.0, direction, QColor(0, 0, 0, 145))
                p.restore()
            p.save()
            p.translate(cx, cy)
            p.scale(arrow_scale, arrow_scale)
            _paint_arrow(p, 0.0, 0.0, direction, change_color)
            p.restore()
        else:
            _paint_arrow(p, cx, cy, direction, change_color)

        p.setFont(chip_font)
        align = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft
        change_rect = QRectF(chip_x + text_x_off, chip_y, change_w + 3.0, chip_h)
        pct_rect = QRectF(chip_x + text_x_off + change_w + change_gap, chip_y, pct_w + 4.0, chip_h)
        if ghost:
            ghost_change = theme.mix(change_color, "#FFFFFF", 0.22)
            _draw_text_rect(p, change_rect, align, change_text, ghost_change)
            _draw_text_rect(p, pct_rect, align, pct_text, ghost_change)
        else:
            p.setPen(theme.mix(change_color, theme.TEXT, 0.12))
            p.drawText(change_rect, align, change_text)
            p.drawText(pct_rect, align, pct_text)

            p.setFont(small_font)
            p.setPen(theme.alpha(theme.TEXT_MUTED, 240))
            prev_text = f"昨收 {self._prev_close:.2f}" if self._prev_close > 0 else "昨收 --"
            p.drawText(
                QRectF(width - 130.0, chip_y + chip_h + 3.0, 130.0, 16.0),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                prev_text,
            )
        p.end()


# ===========================================================================
# 交易日最高 / 最低
# ===========================================================================

class RangePanel(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(60)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._high: float | None = None
        self._low: float | None = None
        self._price: float | None = None
        self._ghost = False
        self._scale = 1.0
        self._label_high = "交易日最高"
        self._label_low = "交易日最低"
        self._short_high = "最高"
        self._short_low = "最低"
        self._label_estimate = False

    def set_data(self, high: float | None, low: float | None, price: float | None) -> None:
        self._high, self._low, self._price = high, low, price
        self.update()

    def set_labels(
        self,
        high_label: str = "交易日最高",
        low_label: str = "交易日最低",
        short_high: str = "最高",
        short_low: str = "最低",
        estimate: bool = False,
    ) -> None:
        self._label_high, self._label_low = high_label, low_label
        self._short_high, self._short_low = short_high, short_low
        self._label_estimate = bool(estimate)
        self.update()

    def set_ghost(self, ghost: bool) -> None:
        self._ghost = bool(ghost)
        self._update_height()
        self.update()

    def _update_height(self) -> None:
        self.setFixedHeight(_px(18 if self._ghost else 60, self._scale))

    def set_ui_scale(self, scale: float) -> None:
        self._scale = max(MIN_UI_SCALE, min(MAX_UI_SCALE, float(scale)))
        self._update_height()
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        p.scale(self._scale, self._scale)
        w, h = float(self.width()) / self._scale, float(self.height()) / self._scale

        if self._ghost:
            cy = h / 2.0
            label_font = theme.ui_font(9, QFont.Weight.Medium)
            value_font = theme.num_font(12.5, QFont.Weight.DemiBold, 0.15)
            fm_label = QFontMetricsF(label_font)
            align = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
            triangle_scale = 0.76

            def draw_side(x0: float, up: bool, label: str, label_color: QColor, value: str) -> None:
                tx = x0 + 2.4
                for dx, dy in ((0.0, 1.3), (1.0, 0.6)):
                    p.save()
                    p.translate(tx + dx, cy + dy)
                    p.scale(triangle_scale, triangle_scale)
                    _paint_range_triangle(p, 0.0, 0.0, up, QColor(0, 0, 0, 145))
                    p.restore()
                p.save()
                p.translate(tx, cy)
                p.scale(triangle_scale, triangle_scale)
                _paint_range_triangle(p, 0.0, 0.0, up, theme.mix(label_color, theme.TEXT, 0.12))
                p.restore()
                text_x = x0 + 8.5
                label_w = fm_label.horizontalAdvance(label)
                p.setFont(label_font)
                _draw_text_rect(
                    p,
                    QRectF(text_x, 0.0, label_w + 4.0, h),
                    align,
                    label,
                    label_color,
                )
                value_x = text_x + label_w + 3.5
                p.setFont(value_font)
                _draw_text_rect(
                    p,
                    QRectF(value_x, 0.0, 90.0, h),
                    align,
                    value,
                    theme.color("#FBF4E6"),
                )

            draw_side(
                4.0,
                True,
                self._short_high,
                theme.mix(theme.GOLD_BRIGHT, theme.TEXT, 0.10)
                if self._label_estimate
                else theme.mix(theme.UP, theme.TEXT, 0.28),
                theme.format_price(self._high),
            )
            draw_side(
                w / 2.0 + 6.0,
                False,
                self._short_low,
                theme.mix(theme.GOLD, theme.TEXT, 0.10)
                if self._label_estimate
                else theme.mix(theme.DOWN, theme.TEXT, 0.28),
                theme.format_price(self._low),
            )
            p.end()
            return

        body = QRectF(0.5, 0.5, w - 1.0, h - 1.0)
        grad = QLinearGradient(0.0, 0.0, 0.0, h)
        grad.setColorAt(0.0, QColor(255, 255, 255, 11))
        grad.setColorAt(1.0, QColor(255, 255, 255, 4))
        p.setPen(QPen(QColor(255, 255, 255, 11), 1.0))
        p.setBrush(QBrush(grad))
        p.drawRoundedRect(body, 13.0, 13.0)

        # 中线分隔
        p.setPen(QPen(QColor(255, 255, 255, 12), 1.0))
        p.drawLine(QPointF(w / 2.0, 11.0), QPointF(w / 2.0, 36.0))

        label_font = theme.ui_font(10, QFont.Weight.Medium)
        value_font = theme.num_font(18.5, QFont.Weight.DemiBold, 0.2)
        p.setFont(label_font)

        left_x = 14.0
        right_x = w / 2.0 + 13.0

        # 最高标签 + 上三角（红）
        up_base = theme.GOLD_BRIGHT if self._label_estimate else theme.UP
        up_color = theme.alpha(up_base, 238)
        cy = 17.0
        _paint_range_triangle(p, left_x + 3.2, cy, True, up_color)
        p.setPen(theme.mix(up_base, theme.TEXT_SOFT, 0.26))
        p.drawText(
            QRectF(left_x + 11.0, 8.0, 140.0, 17.0),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            self._label_high,
        )

        # 最低标签 + 下三角（绿）
        down_base = theme.GOLD if self._label_estimate else theme.DOWN
        down_color = theme.alpha(down_base, 238)
        _paint_range_triangle(p, right_x + 3.2, cy, False, down_color)
        p.setPen(theme.mix(down_base, theme.TEXT_SOFT, 0.26))
        p.drawText(
            QRectF(right_x + 11.0, 8.0, 140.0, 17.0),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            self._label_low,
        )

        p.setFont(value_font)
        p.setPen(theme.color(theme.TEXT))
        p.drawText(
            QRectF(left_x, 22.0, 145.0, 25.0),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            theme.format_price(self._high),
        )
        p.drawText(
            QRectF(right_x, 22.0, 145.0, 25.0),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            theme.format_price(self._low),
        )

        # 价格区间轨道：绿（低）→ 金 → 红（高）
        track_x = left_x
        track_w = w - left_x * 2.0
        track_y = 50.0
        track_h = 4.0
        track_rect = QRectF(track_x, track_y - track_h / 2.0, track_w, track_h)
        track = _rounded_path(track_rect, track_h / 2.0)
        track_grad = QLinearGradient(track_x, 0.0, track_x + track_w, 0.0)
        track_grad.setColorAt(0.0, theme.alpha(theme.DOWN, 155))
        track_grad.setColorAt(0.5, theme.alpha(theme.GOLD, 125))
        track_grad.setColorAt(1.0, theme.alpha(theme.UP, 155))
        p.fillPath(track, QBrush(track_grad))

        if (
            self._price is not None
            and self._low is not None
            and self._high is not None
            and self._high >= self._low
        ):
            span = self._high - self._low
            fraction = 0.5 if span <= 1e-9 else _clamp((self._price - self._low) / span, 0.0, 1.0)
            marker_x = track_x + track_w * fraction
            marker_y = track_y
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(theme.alpha(theme.GOLD_BRIGHT, 52))
            p.drawEllipse(QPointF(marker_x, marker_y), 7.2, 7.2)
            p.setBrush(QColor("#FBEFD3"))
            p.setPen(QPen(QColor(22, 25, 24, 180), 1.2))
            p.drawEllipse(QPointF(marker_x, marker_y), 3.2, 3.2)
        p.end()


# ===========================================================================
# 分时折线
# ===========================================================================

class PriceChart(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(100)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self._points: list[tuple[int, float, str]] = []
        self._slots: list[int] = []
        self._low = 0.0
        self._high = 1.0
        self._day_high: float | None = None
        self._day_low: float | None = None
        self._prev_close = 0.0
        self._axis_mode = "unified"
        self._view_mode = "live"
        self._estimate_start_index = 0
        self._estimate_connected = True
        self._x_min = 0.0
        self._x_max = 1.0
        self._state = "loading"
        self._pulse = 0.0
        self._hover_index = -1
        self._ghost = False
        self._scale = 1.0
        self._sync_flash = 0.0
        self._sync_anim = QVariantAnimation(self)
        self._sync_anim.setStartValue(1.0)
        self._sync_anim.setEndValue(0.0)
        self._sync_anim.setDuration(800)
        self._sync_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._sync_anim.valueChanged.connect(self._on_sync_flash)

    # ---- 数据 -------------------------------------------------------------
    def set_data(
        self,
        points: Iterable[tuple[int, float, str]],
        high: float | None,
        low: float | None,
        prev_close: float,
        state: str,
    ) -> None:
        raw = sorted(list(points), key=lambda item: item[0])
        pts = [(unified_slot_x(slot), price, ts) for slot, price, ts in raw]
        self._points = pts
        self._slots = [p[0] for p in pts]
        self._axis_mode = "unified"
        self._view_mode = "live"
        self._estimate_start_index = len(pts)
        self._estimate_connected = True
        self._x_min = 0.0
        self._x_max = 1.0
        self._prev_close = prev_close if prev_close > 0 else 0.0
        self._day_high = high
        self._day_low = low
        self._state = state
        self._hover_index = -1
        self.setCursor(Qt.CursorShape.CrossCursor if pts else Qt.CursorShape.ArrowCursor)
        self._recompute_range()
        self.update()

    def set_unified(
        self,
        session_points: Iterable[tuple[int, float, str]],
        estimate_x_points: Iterable[tuple[float, float, str]],
        session_high: float | None,
        session_low: float | None,
        prev_close: float,
        estimate_low: float | None,
        estimate_high: float | None,
        state: str = "estimate",
        connect_estimate: bool = True,
    ) -> None:
        """统一交易日走势图：AU9999 实盘段 + 休市带里的估算段（横轴统一 0..1）。"""

        session = sorted(
            [(unified_slot_x(slot), price, ts) for slot, price, ts in session_points],
            key=lambda item: item[0],
        )
        estimate = sorted(
            [(float(x), float(price), ts) for x, price, ts in estimate_x_points],
            key=lambda item: item[0],
        )
        pts = sorted(session + estimate, key=lambda item: item[0])
        self._points = pts
        self._slots = [p[0] for p in pts]
        self._axis_mode = "unified"
        self._view_mode = "estimate" if estimate else "live"
        self._estimate_start_index = len(session)
        self._estimate_connected = bool(connect_estimate)
        self._x_min = 0.0
        self._x_max = 1.0
        self._prev_close = prev_close if prev_close > 0 else 0.0
        highs = [v for v in (session_high, estimate_high) if v is not None and v > 0]
        lows = [v for v in (session_low, estimate_low) if v is not None and v > 0]
        self._day_high = max(highs) if highs else None
        self._day_low = min(lows) if lows else None
        self._state = state
        self._hover_index = -1
        self.setCursor(Qt.CursorShape.CrossCursor if pts else Qt.CursorShape.ArrowCursor)
        self._recompute_range()
        self.update()

    def set_reference(
        self,
        points: Iterable[tuple[int, float, str]],
        low: float | None,
        high: float | None,
        state: str = "estimate",
    ) -> None:
        """兼容入口：没有实盘段时改用独立近期横轴。"""

        self.set_recent(points, low, high, state=state)

    def set_recent(
        self,
        points: Iterable[tuple[int, float, str]],
        low: float | None,
        high: float | None,
        state: str = "estimate",
    ) -> None:
        """近期估算独立时间轴（长假/无实盘段）：首点..末点铺满横轴，避免被压成一条线。"""

        raw = sorted(list(points), key=lambda item: item[0])
        count = len(raw)
        pts = [
            (
                (float(i) / (count - 1)) if count > 1 else 0.5,
                float(price),
                ts,
            )
            for i, (_slot, price, ts) in enumerate(raw)
        ]
        self._points = pts
        self._slots = [p[0] for p in pts]
        self._axis_mode = "recent"
        self._view_mode = "estimate"
        self._estimate_start_index = 0
        self._estimate_connected = True
        self._x_min = 0.0
        self._x_max = 1.0
        self._prev_close = 0.0
        self._day_high = high
        self._day_low = low
        self._state = state
        self._hover_index = -1
        self.setCursor(Qt.CursorShape.CrossCursor if pts else Qt.CursorShape.ArrowCursor)
        self._recompute_range()
        self.update()

    def _recompute_range(self) -> None:
        pts = self._points
        if pts:
            values = [p[1] for p in pts]
            lo = min(values)
            hi = max(values)
            if self._day_low is not None and self._day_low > 0:
                lo = min(lo, self._day_low)
            if self._day_high is not None and self._day_high > 0:
                hi = max(hi, self._day_high)
            # 全透明模式没有昨收参考线，纵向按日内高低价展开，让折线更饱满。
            if self._prev_close > 0 and not self._ghost:
                lo = min(lo, self._prev_close)
                hi = max(hi, self._prev_close)
            if hi - lo < 0.4:
                mid = (hi + lo) / 2.0
                lo, hi = mid - 0.2, mid + 0.2
            padding = (hi - lo) * (0.11 if self._ghost else 0.08)
            self._low, self._high = lo - padding, hi + padding
        else:
            self._low, self._high = 0.0, 1.0

    def set_ghost(self, ghost: bool) -> None:
        self._ghost = bool(ghost)
        self._update_height()
        self._recompute_range()
        self.update()

    def _update_height(self) -> None:
        self.setFixedHeight(_px(58 if self._ghost else 100, self._scale))

    def set_ui_scale(self, scale: float) -> None:
        self._scale = max(MIN_UI_SCALE, min(MAX_UI_SCALE, float(scale)))
        self._update_height()
        self.update()

    def set_state(self, state: str) -> None:
        if state != self._state:
            self._state = state
            self.update()

    def set_pulse(self, pulse: float) -> None:
        if self._state == "trading":
            self._pulse = pulse
            self.update()

    def _on_sync_flash(self, value: float) -> None:
        self._sync_flash = float(value)
        self.update()

    def pulse_sync(self) -> None:
        """每次成功同步行情时，在最新价端点放一圈短促光环，作为刷新确认。"""

        self._sync_anim.stop()
        self._sync_flash = 1.0
        self._sync_anim.start()

    # ---- 几何 -------------------------------------------------------------
    def _plot_rect(self) -> QRectF:
        logical_w = self.width() / self._scale
        logical_h = self.height() / self._scale
        if self._ghost:
            return QRectF(2.0, 2.0, max(1.0, logical_w - 4.0), max(1.0, logical_h - 4.0))
        return QRectF(1.0, 3.0, max(1.0, logical_w - 2.0), max(1.0, logical_h - 22.0))

    def _point_xy(self, slot: int, price: float, plot: QRectF) -> QPointF:
        x = self._slot_x(slot, plot)
        span = self._high - self._low
        ratio = 0.5 if span <= 1e-9 else (price - self._low) / span
        y = plot.bottom() - _clamp(ratio, -0.05, 1.05) * plot.height()
        return QPointF(x, y)

    def _slot_x(self, slot: float, plot: QRectF) -> float:
        axis_span = self._x_max - self._x_min
        if axis_span <= 1e-9:
            return plot.center().x()
        return plot.left() + ((slot - self._x_min) / axis_span) * plot.width()

    # ---- 鼠标悬停 ---------------------------------------------------------
    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if not self._points:
            return
        plot = self._plot_rect()
        raw_pos = event.position()
        pos = QPointF(raw_pos.x() / self._scale, raw_pos.y() / self._scale)
        if pos.x() < plot.left() - 8.0 or pos.x() > plot.right() + 8.0:
            index = -1
        else:
            axis_span = self._x_max - self._x_min
            slot_at_x = self._x_min + (pos.x() - plot.left()) / plot.width() * axis_span
            insert_at = bisect.bisect_left(self._slots, slot_at_x)
            candidates = [i for i in (insert_at - 1, insert_at) if 0 <= i < len(self._slots)]
            index = min(candidates, key=lambda i: abs(self._slots[i] - slot_at_x)) if candidates else -1
        if index != self._hover_index:
            self._hover_index = index
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        if self._hover_index != -1:
            self._hover_index = -1
            self.update()
        super().leaveEvent(event)

    # ---- 绘制 -------------------------------------------------------------
    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        p.scale(self._scale, self._scale)
        plot = self._plot_rect()
        _w, h = plot.width(), plot.height()
        full_w, full_h = float(self.width()) / self._scale, float(self.height()) / self._scale
        ghost = self._ghost
        estimate_view = self._view_mode == "estimate"

        p.save()
        p.setClipRect(plot)

        if not ghost:
            # 背景网格
            p.setPen(QPen(QColor(255, 255, 255, 7), 1.0))
            for fraction in (0.25, 0.5, 0.75):
                y = plot.top() + h * fraction
                p.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))

            # 两段休市带（02:30–09:00、15:30–20:00）的浅色底与边界线。
            p.setPen(Qt.PenStyle.NoPen)
            for start, end in ((NIGHT_BAND_END, MORNING_GAP_END), (DAY_BAND_END, 1.0)):
                x1, x2 = self._slot_x(start, plot), self._slot_x(end, plot)
                p.fillRect(QRectF(x1, plot.top(), max(0.0, x2 - x1), h), QColor(255, 255, 255, 6))
            p.setPen(QPen(QColor(255, 255, 255, 14), 1.0))
            for fraction in (NIGHT_BAND_END, MORNING_GAP_END, DAY_BAND_END):
                x = self._slot_x(fraction, plot)
                p.drawLine(QPointF(x, plot.top()), QPointF(x, plot.bottom()))
            p.setPen(QPen(QColor(255, 255, 255, 7), 1.0))

            # 昨收参考线
            if self._points and self._prev_close > 0 and self._low < self._prev_close < self._high:
                span = self._high - self._low
                prev_y = plot.bottom() - ((self._prev_close - self._low) / span) * h
                pen = QPen(QColor(231, 191, 107, 58), 1.0)
                pen.setDashPattern([2.0, 4.0])
                p.setPen(pen)
                p.drawLine(QPointF(plot.left(), prev_y), QPointF(plot.right(), prev_y))

        if not self._points:
            message = {
                "loading": "正在获取分时走势…",
                "offline": "分时数据暂不可用",
                "estimate": "正在生成休市估算…",
            }.get(self._state, "暂无分时数据")
            p.setFont(theme.ui_font(11, QFont.Weight.Medium))
            if ghost:
                _draw_text_rect(p, plot, Qt.AlignmentFlag.AlignCenter, message, theme.alpha(theme.TEXT, 232))
            else:
                p.setPen(theme.alpha(theme.TEXT_MUTED, 195))
                p.drawText(plot, Qt.AlignmentFlag.AlignCenter, message)
            p.restore()
            if not ghost:
                self._paint_time_labels(p, plot, full_w, full_h)
            p.end()
            return

        coords = [self._point_xy(x, price, plot) for x, price, _ in self._points]
        split = max(0, min(len(coords), self._estimate_start_index))
        session_coords = coords[:split]
        if split == 0:
            estimate_coords = coords
        elif split == len(coords):
            estimate_coords = []
        elif self._estimate_connected:
            # 让虚线从最后一个实盘点开始，和 AU9999 实盘线无缝衔接。
            estimate_coords = [coords[split - 1]] + coords[split:]
        else:
            # 回补失败/缺失：不把最后一个实盘点与首个实时估算点连起来，留出明确断点。
            estimate_coords = coords[split:]

        def draw_segment(segment: list[QPointF], *, dashed: bool, with_area: bool) -> None:
            if len(segment) < 2:
                return
            path = QPainterPath()
            path.moveTo(segment[0])
            for point in segment[1:]:
                path.lineTo(point)
            if not ghost and with_area:
                # 深色卡片模式下的渐变面积；全透明模式不填充任何底色。
                area = QPainterPath(path)
                area.lineTo(segment[-1].x(), plot.bottom())
                area.lineTo(segment[0].x(), plot.bottom())
                area.closeSubpath()
                area_grad = QLinearGradient(0.0, plot.top(), 0.0, plot.bottom())
                area_grad.setColorAt(0.0, QColor(231, 191, 107, 70))
                area_grad.setColorAt(0.55, QColor(231, 191, 107, 20))
                area_grad.setColorAt(1.0, QColor(231, 191, 107, 1))
                p.fillPath(area, QBrush(area_grad))
            if ghost:
                # 全透明模式：先描一圈深色衬底，浅色壁纸上也能看清金色折线。
                under_pen = QPen(QColor(0, 0, 0, 95), 4.6)
                under_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                under_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                p.setPen(under_pen)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawPath(path)
            glow_alpha = 26 if dashed else (46 if ghost else 38)
            glow_width = 3.3 if dashed else (3.9 if ghost else 5.5)
            glow_pen = QPen(QColor(231, 191, 107, glow_alpha), glow_width)
            glow_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            glow_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(glow_pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
            line_pen = QPen()
            line_pen.setWidthF(2.0)
            line_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            line_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            line_grad = QLinearGradient(plot.left(), 0.0, plot.right(), 0.0)
            line_grad.setColorAt(0.0, QColor(theme.GOLD if (ghost or dashed) else theme.GOLD_DEEP))
            line_grad.setColorAt(0.45, QColor(theme.GOLD))
            line_grad.setColorAt(1.0, QColor(theme.GOLD_BRIGHT))
            line_pen.setBrush(QBrush(line_grad))
            if dashed:
                line_pen.setStyle(Qt.PenStyle.DashLine)
                line_pen.setDashPattern([5.0, 4.0])
            p.setPen(line_pen)
            p.drawPath(path)

        draw_segment(session_coords, dashed=False, with_area=True)
        draw_segment(estimate_coords, dashed=True, with_area=False)
        if 0 < split < len(coords) and not self._estimate_connected:
            gap_pen = QPen(QColor(247, 217, 146, 125), 1.2)
            gap_pen.setStyle(Qt.PenStyle.DashLine)
            gap_pen.setDashPattern([2.0, 3.0])
            p.setPen(gap_pen)
            gap_x = (coords[split - 1].x() + coords[split].x()) / 2.0
            p.drawLine(
                QPointF(gap_x, plot.top() + 5.0),
                QPointF(gap_x, plot.bottom() - 5.0),
            )
            p.setPen(QPen(QColor(247, 217, 146, 155), 1.2))
            p.setBrush(QColor(15, 19, 19, 225))
            p.drawEllipse(coords[split - 1], 2.5, 2.5)
            p.drawEllipse(coords[split], 2.5, 2.5)

        if len(coords) == 1:
            if estimate_view:
                single_pen = QPen(QColor(231, 191, 107, 125), 1.6)
                single_pen.setStyle(Qt.PenStyle.DashLine)
                single_pen.setDashPattern([5.0, 4.0])
                p.setPen(single_pen)
                p.drawLine(QPointF(plot.left(), coords[0].y()), QPointF(plot.right(), coords[0].y()))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(theme.GOLD))
            p.drawEllipse(coords[0], 2.4, 2.4)

        # 最新价端点
        end_x, end_y = coords[-1].x(), coords[-1].y()
        if ghost:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 100))
            p.drawEllipse(QPointF(end_x, end_y), 7.0, 7.0)
        if self._state == "trading":
            radius = (3.2 + self._pulse * 2.6) if ghost else (4.0 + self._pulse * 3.6)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(247, 217, 146, round(95 * (1.0 - self._pulse))))
            p.drawEllipse(QPointF(end_x, end_y), radius * (1.75 if ghost else 1.9), radius * (1.75 if ghost else 1.9))
            p.setBrush(QColor(247, 217, 146, 28))
            halo_r = 6.2 if ghost else 8.0
            p.drawEllipse(QPointF(end_x, end_y), halo_r, halo_r)
        else:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(247, 217, 146, 34))
            halo_r = 5.8 if ghost else 7.0
            p.drawEllipse(QPointF(end_x, end_y), halo_r, halo_r)
        p.setPen(QPen(QColor(15, 19, 19, 240), 2.0))
        p.setBrush(QColor("#FFE7B0"))
        core_r = 2.9 if ghost else 3.5
        p.drawEllipse(QPointF(end_x, end_y), core_r, core_r)
        if self._sync_flash > 0.01:
            progress = 1.0 - self._sync_flash
            sync_radius = core_r + 2.0 + progress * (7.0 if ghost else 9.0)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(
                QPen(
                    QColor(247, 217, 146, round(170 * self._sync_flash)),
                    1.3,
                )
            )
            p.drawEllipse(QPointF(end_x, end_y), sync_radius, sync_radius)

        hover_tip = None
        hover_point = None
        if 0 <= self._hover_index < len(self._points):
            hover_point = coords[self._hover_index]
            hover_slot, hover_price, hover_ts = self._points[self._hover_index]
            cross_pen = QPen(QColor(247, 217, 146, 90), 1.0)
            cross_pen.setDashPattern([2.0, 3.0])
            p.setPen(cross_pen)
            p.drawLine(QPointF(hover_point.x(), plot.top()), QPointF(hover_point.x(), plot.bottom()))
            p.setPen(QPen(QColor(12, 16, 15, 235), 2.0))
            p.setBrush(QColor("#FFFFFF"))
            hover_r = 3.2 if ghost else 4.0
            p.drawEllipse(hover_point, hover_r, hover_r)
            hover_tip = (hover_slot, hover_price, hover_ts)

        p.restore()
        if not ghost:
            self._paint_time_labels(p, plot, full_w, full_h)

        if hover_tip is not None and hover_point is not None:
            self._paint_tooltip(
                p,
                plot,
                hover_point,
                hover_tip,
                estimate=estimate_view and self._hover_index >= split,
            )
        p.end()

    def _paint_time_labels(self, p: QPainter, plot: QRectF, full_w: float, full_h: float) -> None:
        p.setFont(theme.ui_font(9.5, QFont.Weight.Medium))
        p.setPen(theme.alpha(theme.TEXT_MUTED, 230))
        top = plot.bottom() + 2.0
        height = full_h - top - 1.0
        if self._axis_mode == "recent":
            first_text = self._points[0][2][11:16] if self._points else "--:--"
            last_text = self._points[-1][2][11:16] if self._points else "--:--"
            p.drawText(
                QRectF(1.0, top, 60.0, height),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                first_text,
            )
            p.drawText(
                QRectF(plot.center().x() - 46.0, top, 92.0, height),
                Qt.AlignmentFlag.AlignCenter,
                "近期估算",
            )
            p.drawText(
                QRectF(full_w - 61.0, top, 60.0, height),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                last_text,
            )
            return
        show_secondary = self._show_secondary_time_labels()

        def rect_center(fraction: float, width: float = 90.0) -> QRectF:
            cx = self._slot_x(fraction, plot)
            return QRectF(cx - width / 2.0, top, width, height)

        p.drawText(QRectF(1.0, top, 60.0, height), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, "20:00")
        if show_secondary:
            p.drawText(rect_center(0.20, 60.0), Qt.AlignmentFlag.AlignCenter, "00:00")
        p.drawText(
            rect_center((NIGHT_BAND_END + MORNING_GAP_END) / 2.0, 92.0),
            Qt.AlignmentFlag.AlignCenter,
            "02:30 / 09:00",
        )
        day_boundary = self._slot_x(DAY_BAND_END, plot)
        p.drawText(
            QRectF(day_boundary - 60.0, top, 58.0, height),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            "15:30",
        )
        if show_secondary:
            p.drawText(
                QRectF(full_w - 61.0, top, 60.0, height),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                "20:00",
            )

    def _show_secondary_time_labels(self) -> bool:
        """全透明模式不画刻度；卡片缩放至 85% 以下时只保留主要刻度。"""

        return not self._ghost and self._scale >= COMPACT_AXIS_SCALE

    def _paint_tooltip(
        self,
        p: QPainter,
        plot: QRectF,
        point: QPointF,
        tip: tuple[float, float, str],
        estimate: bool = False,
    ) -> None:
        _slot, price, ts = tip
        change_pct = 0.0
        change = 0.0
        if self._prev_close > 0:
            change = price - self._prev_close
            change_pct = change / self._prev_close * 100.0
        change_color = theme.color(theme.price_color(change))

        ghost = self._ghost
        if ghost:
            tip_w, tip_h = 108.0, 36.0
            gap = 6.0
            pad_x, date_y, date_h = 8.0, 2.5, 12.0
            row_y, row_h = 15.0, 18.0
            date_px, price_px, pct_px, price_col_w = 8.5, 12.5, 9.0, 55.0
        else:
            tip_w, tip_h = 126.0, 43.0
            gap = 9.0
            pad_x, date_y, date_h = 10.0, 4.0, 14.0
            row_y, row_h = 19.0, 20.0
            date_px, price_px, pct_px, price_col_w = 9.5, 14.5, 10.5, 70.0
        tx = point.x() + gap
        logical_w, logical_h = self.width() / self._scale, self.height() / self._scale
        if tx + tip_w > logical_w - 3.0:
            tx = point.x() - tip_w - gap
        tx = _clamp(tx, 3.0, max(3.0, logical_w - tip_w - 3.0))
        ty = point.y() - tip_h - gap
        if ty < 2.0:
            ty = min(logical_h - tip_h - 3.0, point.y() + gap)
        rect = QRectF(tx, ty, tip_w, tip_h)

        p.setPen(QPen(QColor(231, 191, 107, 75), 1.0))
        p.setBrush(QColor(12, 16, 15, 242))
        p.drawRoundedRect(rect, 8.0, 8.0)

        date_text = ts[5:16] if len(ts) >= 16 else ts
        p.setFont(theme.ui_font(date_px, QFont.Weight.Medium))
        p.setPen(theme.alpha(theme.TEXT_SOFT, 235))
        p.drawText(
            QRectF(tx + pad_x, ty + date_y, tip_w - pad_x * 2, date_h),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            date_text,
        )
        price_text = f"¥{price:.2f}"
        p.setFont(theme.num_font(price_px, QFont.Weight.DemiBold, 0.2))
        p.setPen(theme.alpha(theme.TEXT, 250))
        p.drawText(
            QRectF(tx + pad_x, ty + row_y, price_col_w, row_h),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            price_text,
        )
        p.setFont(theme.num_font(pct_px, QFont.Weight.DemiBold, 0.1))
        if estimate:
            pct_text = "估算"
            pct_color = theme.alpha(theme.GOLD_BRIGHT, 235)
        elif self._prev_close > 0:
            pct_text = theme.format_pct(change_pct)
            pct_color = change_color
        else:
            pct_text = ""
            pct_color = change_color
        if pct_text:
            p.setPen(pct_color)
            p.drawText(
                QRectF(tx + pad_x + price_col_w - 4.0, ty + row_y, tip_w - (pad_x + price_col_w - 4.0) - pad_x, row_h),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                pct_text,
            )


# ===========================================================================
# 主卡片
# ===========================================================================

class Card(QWidget):
    """透明悬浮窗内的圆角玻璃卡片。"""

    def __init__(self, refresh_seconds: int = 10, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._alpha = 0.82
        self._quote_time = ""
        self._has_snapshot = False
        self._state = "loading"
        self._refresh_seconds = refresh_seconds
        self._ghost = False
        self._fallback_source = False
        self._synced_at = ""
        self._scale = 1.0
        self._estimate_mode = False
        self._estimate_left = ""
        self._estimate_reason = "closed"
        self._estimate_backfill = "done"
        self._estimate_warnings: tuple[str, ...] = ()
        self._estimate_recent = False
        self._estimate_history_provider = ""
        self._market_strip_full = True
        self._market_strip_minimal = True
        self.setFixedSize(CARD_W, CARD_H)

        self.coin = CoinBadge()
        self.title_label = self._make_label("AU9999", 15.0, QFont.Weight.DemiBold, theme.TEXT)
        self.title_label.setToolTip("上海黄金交易所 Au99.99 现货 · 报价单位 元/克")
        self.subtitle_label = self._make_label(
            "黄金9999 · 上金所现货", 10.0, QFont.Weight.Medium, theme.TEXT_MUTED
        )
        self.status_pill = StatusPill()
        self.refresh_btn = IconButton("refresh", "立即刷新 (F5)")
        self.menu_btn = IconButton("menu", "菜单")

        title_col = QVBoxLayout()
        title_col.setContentsMargins(0, 0, 0, 0)
        title_col.setSpacing(-1)
        title_col.addWidget(self.title_label)
        title_col.addWidget(self.subtitle_label)
        self._title_col = title_col

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(0)
        header.addWidget(self.coin, 0, Qt.AlignmentFlag.AlignVCenter)
        header.addSpacing(8)
        header.addLayout(title_col)
        header.addStretch(1)
        header.addWidget(self.status_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        header.addSpacing(5)
        header.addWidget(self.refresh_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        header.addSpacing(1)
        header.addWidget(self.menu_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self.header_widget = QWidget(self)
        self.header_widget.setLayout(header)

        self.price_display = PriceDisplay()
        self.range_panel = RangePanel()
        self.chart = PriceChart()
        self.market_strip = MarketStatusStrip(self)

        self.time_label = self._make_label("行情时间 --:--", 10.0, QFont.Weight.Medium, theme.TEXT_MUTED)
        self.fresh_label = self._make_label(
            f"每 {refresh_seconds} 秒刷新", 10.0, QFont.Weight.Medium, theme.TEXT_MUTED
        )
        self.fresh_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        footer.setSpacing(0)
        footer.addWidget(self.time_label, 0, Qt.AlignmentFlag.AlignVCenter)
        footer.addStretch(1)
        footer.addWidget(self.fresh_label, 0, Qt.AlignmentFlag.AlignVCenter)
        # 给右下角的缩放手柄预留一点空隙，避免压住“每 N 秒刷新”文字。
        footer.addSpacing(12)
        self.footer_widget = QWidget(self)
        self.footer_widget.setLayout(footer)

        self._root = QVBoxLayout(self)
        self._root.setSpacing(0)
        self._rebuild_layout()

        self.time_label.setFixedHeight(14)
        self.fresh_label.setFixedHeight(14)
        self._drag_targets = [
            self,
            self.header_widget,
            self.footer_widget,
            self.title_label,
            self.subtitle_label,
            self.price_display,
            self.range_panel,
            self.chart,
            self.market_strip,
            self.time_label,
            self.fresh_label,
        ]

    def _rebuild_layout(self) -> None:
        """在完整卡片与“仅数字＋折线”两种布局之间切换。"""

        root = self._root
        while root.count():
            root.takeAt(0)
        s = self._scale
        if self._ghost:
            self.header_widget.hide()
            self.footer_widget.hide()
            root.setContentsMargins(_px(6, s), _px(3, s), _px(6, s), _px(3, s))
            root.addWidget(self.price_display)
            root.addSpacing(_px(2, s))
            root.addWidget(self.range_panel)
            root.addWidget(self.chart)
            if self._market_strip_minimal:
                self.market_strip.set_compact(True)
                self.market_strip.show()
                root.addSpacing(_px(2, s))
                root.addWidget(self.market_strip)
            else:
                self.market_strip.hide()
        else:
            self.header_widget.show()
            self.footer_widget.show()
            self.market_strip.set_compact(False)
            root.setContentsMargins(_px(18, s), _px(13, s), _px(18, s), _px(11, s))
            root.addWidget(self.header_widget)
            root.addSpacing(_px(6, s))
            root.addWidget(self.price_display)
            root.addSpacing(_px(8, s))
            root.addWidget(self.range_panel)
            root.addSpacing(_px(8, s))
            root.addWidget(self.chart)
            root.addSpacing(_px(2, s))
            if self._market_strip_full:
                self.market_strip.show()
                root.addWidget(self.market_strip)
                root.addSpacing(_px(4, s))
            else:
                self.market_strip.hide()
            root.addWidget(self.footer_widget)
        self.header_widget.layout().activate()
        self.footer_widget.layout().activate()
        root.activate()

    @staticmethod
    def _make_label(text: str, px: float, weight: QFont.Weight, color_hex: str) -> QLabel:
        label = QLabel(text)
        label.setFont(theme.ui_font(px, weight))
        label.setStyleSheet(f"color: {color_hex}; background: transparent;")
        label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        return label

    # ---- 外部状态接口 -----------------------------------------------------
    def _full_height(self) -> int:
        return CARD_H if self._market_strip_full else CARD_H_NO_MARKET

    def _ghost_height(self) -> int:
        return GHOST_H if self._market_strip_minimal else GHOST_H_NO_MARKET

    def set_alpha(self, value: float) -> None:
        self._alpha = float(value)
        self.update()

    def set_ui_scale(self, scale: float) -> None:
        scale = max(MIN_UI_SCALE, min(MAX_UI_SCALE, float(scale)))
        if abs(scale - self._scale) < 0.0005:
            return
        self._scale = scale
        self.coin.set_ui_scale(scale)
        self.status_pill.set_ui_scale(scale)
        self.refresh_btn.set_ui_scale(scale)
        self.menu_btn.set_ui_scale(scale)
        self.price_display.set_ui_scale(scale)
        self.range_panel.set_ui_scale(scale)
        self.chart.set_ui_scale(scale)
        self.market_strip.set_ui_scale(scale)
        self.title_label.setFont(theme.ui_font(15.0 * scale, QFont.Weight.DemiBold))
        self.subtitle_label.setFont(theme.ui_font(10.0 * scale, QFont.Weight.Medium))
        self.time_label.setFont(theme.ui_font(10.0 * scale, QFont.Weight.Medium))
        self.fresh_label.setFont(theme.ui_font(10.0 * scale, QFont.Weight.Medium))
        self.time_label.setFixedHeight(_px(14, scale))
        self.fresh_label.setFixedHeight(_px(14, scale))
        self._title_col.setSpacing(-_px(1, scale))
        self.setFixedSize(
            _px(GHOST_W if self._ghost else CARD_W, scale),
            _px(self._ghost_height() if self._ghost else self._full_height(), scale),
        )
        self._rebuild_layout()
        self.update()

    def set_ghost(self, ghost: bool) -> None:
        ghost = bool(ghost)
        if ghost == self._ghost:
            return
        self._ghost = ghost
        self.price_display.set_ghost(ghost)
        self.range_panel.set_ghost(ghost)
        self.chart.set_ghost(ghost)
        self.setFixedSize(
            _px(GHOST_W if ghost else CARD_W, self._scale),
            _px(self._ghost_height() if ghost else self._full_height(), self._scale),
        )
        self._rebuild_layout()
        self.update()

    def set_market_strip_enabled(self, enabled: bool) -> None:
        enabled = bool(enabled)
        self.set_market_strip_mode_visibility(enabled, enabled)

    def set_market_strip_mode_visibility(
        self, full_enabled: bool, minimal_enabled: bool
    ) -> None:
        full_enabled = bool(full_enabled)
        minimal_enabled = bool(minimal_enabled)
        if (
            full_enabled == self._market_strip_full
            and minimal_enabled == self._market_strip_minimal
        ):
            return
        self._market_strip_full = full_enabled
        self._market_strip_minimal = minimal_enabled
        self.setFixedSize(
            _px(GHOST_W if self._ghost else CARD_W, self._scale),
            _px(self._ghost_height() if self._ghost else self._full_height(), self._scale),
        )
        self._rebuild_layout()
        self.update()

    def set_refresh_seconds(self, seconds: int) -> None:
        self._refresh_seconds = int(seconds)
        self.update_footer()

    def set_state(self, state: str) -> None:
        self._state = state
        self.status_pill.set_state(state)
        self.chart.set_state(state)
        self.update_footer()

    def set_pulse(self, pulse: float) -> None:
        self.status_pill.set_pulse(pulse)
        self.chart.set_pulse(pulse)

    def _reset_market_chrome(self) -> None:
        self._estimate_mode = False
        self._estimate_left = ""
        self._estimate_reason = "closed"
        self._estimate_backfill = "done"
        self._estimate_warnings = ()
        self._estimate_recent = False
        self._estimate_history_provider = ""
        self.title_label.setText("AU9999")
        self.subtitle_label.setText("黄金9999 · 上金所现货")
        self.title_label.setToolTip("上海黄金交易所 Au99.99 现货 · 报价单位 元/克")
        self.subtitle_label.setToolTip("")
        self.price_display.setToolTip("")
        self.range_panel.setToolTip("")
        self.range_panel.set_labels("交易日最高", "交易日最低", "最高", "最低", False)

    def set_empty(self, state: str) -> None:
        self._reset_market_chrome()
        self._has_snapshot = False
        self._quote_time = ""
        self._fallback_source = False
        self._synced_at = ""
        self._state = state
        self.price_display.set_data(None)
        self.range_panel.set_data(None, None, None)
        self.chart.set_data([], None, None, 0.0, state)
        self.status_pill.set_state(state)
        self.update_footer()

    def apply_snapshot(
        self,
        snapshot: Snapshot,
        state: str,
        tick_dir: str | None = None,
        synced_at: str | None = None,
    ) -> None:
        self._reset_market_chrome()
        self._has_snapshot = True
        self._quote_time = snapshot.quote_time
        self._fallback_source = snapshot.source != PRIMARY_SOURCE
        self._synced_at = synced_at or ""
        self._state = state
        self.price_display.set_data(
            snapshot.price,
            snapshot.change,
            snapshot.change_pct,
            snapshot.prev_close,
            tick_dir,
        )
        self.range_panel.set_data(snapshot.high, snapshot.low, snapshot.price)
        self.chart.set_data(snapshot.points, snapshot.high, snapshot.low, snapshot.prev_close, state)
        self.chart.pulse_sync()
        self.status_pill.set_state(state)
        self.update_footer()

    def apply_estimate(self, estimate: ReferenceEstimate) -> None:
        """显示休市时的积存金参考估算（非银行成交价）。"""

        self._estimate_mode = True
        self._has_snapshot = True
        self._state = "estimate"
        self._fallback_source = True
        self._estimate_reason = estimate.reason
        self._estimate_backfill = estimate.backfill
        self._estimate_warnings = tuple(getattr(estimate, "warnings", ()))
        self._estimate_recent = bool(getattr(estimate, "recent_view", False))
        self._estimate_history_provider = str(getattr(estimate, "history_provider", "") or "")
        delayed = estimate.reason == "delayed"
        self.title_label.setText("积存金参考")
        recent_label = "近期估算" if self._estimate_recent else None
        if estimate.product == "generic":
            if recent_label:
                subtitle = f"国际金折算 · {recent_label}"
            else:
                subtitle = "国际金折算 · 行情延迟参考" if delayed else "国际金折算 · 休市参考"
        else:
            if recent_label:
                subtitle = f"{estimate.product_label} · {recent_label}"
            else:
                subtitle = f"{estimate.product_label} · {'延迟估算' if delayed else '休市估算'}"
        self.subtitle_label.setText(subtitle)
        buy_price = float(getattr(estimate, "buy_price", 0.0) or 0.0)
        sell_price = float(getattr(estimate, "sell_price", 0.0) or 0.0)
        if buy_price <= 0:
            buy_price = estimate.price
        if sell_price <= 0:
            sell_price = estimate.price
        self.price_display.set_estimate(
            estimate.price,
            estimate.premium,
            estimate.calibrated,
            backup="备用源" in estimate.source,
            buy_price=buy_price,
            sell_price=sell_price,
            warn=bool(self._estimate_warnings),
        )
        self.range_panel.set_labels("参考上限", "参考下限", "上限", "下限", True)
        self.range_panel.set_data(estimate.high, estimate.low, estimate.price)
        if estimate.chart is not None:
            data = estimate.chart
            self.chart.set_unified(
                data.session_points,
                data.estimate_x_points,
                data.session_high,
                data.session_low,
                data.prev_close,
                estimate.low,
                estimate.high,
                state="estimate",
                connect_estimate=bool(getattr(estimate, "connect_estimate", True)),
            )
        else:
            self.chart.set_recent(estimate.points, estimate.low, estimate.high, state="estimate")
        self.chart.pulse_sync()
        self.status_pill.set_state("estimate_delayed" if delayed else "estimate")
        ref_hms = estimate.ref_time[11:19] if len(estimate.ref_time) >= 19 else "--:--:--"
        prem_text = (
            f"溢价 {estimate.premium:+.2f} 元/克"
            if estimate.premium is not None
            else "溢价待校准"
        )
        self._estimate_left = f"估算 {ref_hms} · {prem_text}"
        intl_price = estimate.xau_usd * estimate.usdcnh / TROY_OUNCE_GRAMS
        prem_detail = (
            f"{estimate.premium:+.2f} 元/克"
            if estimate.premium is not None
            else "待校准（按 0 估算）"
        )
        breakdown = (
            "估算拆解（非银行成交价）\n"
            f"伦敦金 {estimate.xau_usd:.2f} USD/oz × 离岸人民币 {estimate.usdcnh:.4f}"
            f" ÷ 31.1034768 = {intl_price:.2f} 元/克\n"
            f"国内溢价 {prem_detail} + 品种偏移 {float(getattr(estimate, 'bias', 0.0)):+.2f}"
            f" → 参考中间价 {estimate.price:.2f} 元/克\n"
            f"参考买入 {buy_price:.2f} / 参考卖出 {sell_price:.2f}"
            f" · 点差 {float(getattr(estimate, 'spread', 0.0)):.2f} 元/克\n"
            f"参考区间 {estimate.low:.2f} ~ {estimate.high:.2f}"
            f"（±{estimate.band:.1f} 元/克；基础 ±{estimate.band_base:.1f}"
            f"，陈旧加宽 +{float(getattr(estimate, 'stale_extra', 0.0)):.1f}）\n"
            f"参考品种：{estimate.product_label}"
            f"（{'自定义' if getattr(estimate, 'product_custom', False) else '内置预设'}）"
            f" · 数据源：{estimate.source}\n"
            f"报价时间：伦敦金 {estimate.xau_time or estimate.ref_time}"
            f"（{format_quote_age(getattr(estimate, 'xau_age_seconds', None))}）"
            f" · 汇率 {estimate.fx_time or estimate.ref_time}"
            f"（{format_quote_age(getattr(estimate, 'fx_age_seconds', None))}）\n"
            f"报价状态：{'、'.join(self._estimate_warnings) if self._estimate_warnings else '新鲜'}"
            f" · 历史回补：{HISTORY_PROVIDER_LABELS.get(self._estimate_history_provider, self._estimate_history_provider or '未记录')}"
        )
        for widget in (self.title_label, self.subtitle_label, self.price_display, self.range_panel):
            widget.setToolTip(breakdown)
        self.update_footer()

    def update_footer(self) -> None:
        if self._state == "estimate" and self._estimate_mode:
            self._style_footer(self._estimate_left, theme.GOLD)
            label = "延迟参考" if self._estimate_reason == "delayed" else "休市参考"
            if self._estimate_recent:
                label = "近期估算"
            warning = warning_summary(self._estimate_warnings)
            if warning:
                label = warning
            if self._estimate_backfill == "loading":
                right = f"{label} · 回补中…"
            elif self._estimate_backfill == "cached":
                right = f"{label} · 缓存历史"
            elif self._estimate_backfill == "failed":
                right = f"{label} · 仅实时估算"
            else:
                right = f"{label} · 每 {self._refresh_seconds} 秒刷新"
            self._style_footer_right(
                right, theme.OFFLINE if self._estimate_warnings else theme.TEXT_MUTED
            )
            return
        hhmm = self._quote_time[11:16] if len(self._quote_time) >= 16 else "--:--"
        refresh_text = f"每 {self._refresh_seconds} 秒刷新"
        if self._fallback_source:
            refresh_text = f"备用源 · 每 {self._refresh_seconds} 秒刷新"
        left_text = f"行情 {hhmm}"
        if self._synced_at:
            left_text += f" · 同步 {self._synced_at}"
        if self._state == "offline":
            if self._has_snapshot:
                self._style_footer(f"行情时间 {hhmm}", theme.OFFLINE)
                self._style_footer_right("连接中断 · 自动重试", theme.OFFLINE)
            else:
                self._style_footer("连接中断", theme.OFFLINE)
                self._style_footer_right("正在自动重试…", theme.OFFLINE)
        elif self._state == "loading":
            if self._has_snapshot:
                self._style_footer(f"行情时间 {hhmm}", theme.TEXT_MUTED)
            else:
                self._style_footer("正在连接行情…", theme.TEXT_MUTED)
            self._style_footer_right(refresh_text, theme.TEXT_MUTED)
        else:
            self._style_footer(left_text, theme.TEXT_MUTED)
            self._style_footer_right(refresh_text, theme.TEXT_MUTED)

    def _style_footer(self, text: str, color_hex: str) -> None:
        self.time_label.setText(text)
        self.time_label.setStyleSheet(f"color: {color_hex}; background: transparent;")

    def _style_footer_right(self, text: str, color_hex: str) -> None:
        self.fresh_label.setText(text)
        self.fresh_label.setStyleSheet(f"color: {color_hex}; background: transparent;")

    # ---- 绘制 -------------------------------------------------------------
    def paintEvent(self, event) -> None:  # noqa: N802
        if self._ghost and self._alpha <= 1e-9:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.scale(self._scale, self._scale)
        w, h = float(self.width()) / self._scale, float(self.height()) / self._scale
        if self._ghost:
            # 精简模式可选择带底色（0.20/0.40/0.60），内容布局仍保持紧凑。
            self._paint_background(
                p, w, h, self._alpha, radius=14.0, highlight_start=10.0, highlight_end=118.0
            )
            p.end()
            return
        self._paint_background(
            p, w, h, self._alpha, radius=22.0, highlight_start=28.0, highlight_end=132.0
        )
        p.end()

    @staticmethod
    def _paint_background(
        p: QPainter,
        w: float,
        h: float,
        alpha: float,
        *,
        radius: float,
        highlight_start: float,
        highlight_end: float,
    ) -> None:
        rect = QRectF(0.5, 0.5, w - 1.0, h - 1.0)
        fill_rect = QRectF(0.0, 0.0, w, h)
        panel = _rounded_path(rect, radius)

        p.save()
        p.setClipPath(panel)

        base = QLinearGradient(0.0, 0.0, w * 0.22, h)
        base.setColorAt(0.0, QColor(30, 35, 33, round(255 * min(1.0, alpha + 0.045))))
        base.setColorAt(0.42, QColor(18, 23, 23, round(255 * alpha)))
        base.setColorAt(1.0, QColor(10, 14, 15, round(255 * min(1.0, alpha + 0.035))))
        p.fillRect(fill_rect, base)

        # 右上暖金光晕
        warm = QRadialGradient(QPointF(w * 0.9, -h * 0.05), w * 0.76)
        warm.setColorAt(0.0, QColor(231, 191, 107, round(42 * alpha)))
        warm.setColorAt(0.45, QColor(231, 191, 107, round(12 * alpha)))
        warm.setColorAt(1.0, QColor(231, 191, 107, 0))
        p.fillRect(fill_rect, warm)

        # 左下冷青余韵
        cool = QRadialGradient(QPointF(0.0, h * 0.95), w * 0.66)
        cool.setColorAt(0.0, QColor(69, 213, 161, round(14 * alpha)))
        cool.setColorAt(1.0, QColor(69, 213, 161, 0))
        p.fillRect(fill_rect, cool)
        p.restore()

        border = QLinearGradient(0.0, 0.0, w, h)
        border.setColorAt(0.0, QColor(247, 217, 146, round(105 * alpha)))
        border.setColorAt(0.3, QColor(247, 217, 146, round(38 * alpha)))
        border.setColorAt(0.72, QColor(255, 255, 255, 15))
        border.setColorAt(1.0, QColor(247, 217, 146, round(52 * alpha)))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QBrush(border), 1.0))
        p.drawPath(panel)

        # 顶部一道细金线高光
        p.save()
        p.setClipPath(panel)
        highlight = QLinearGradient(highlight_start, 0.0, highlight_end, 0.0)
        highlight.setColorAt(0.0, QColor(255, 239, 197, 0))
        highlight.setColorAt(0.25, QColor(255, 239, 197, round(92 * alpha)))
        highlight.setColorAt(0.7, QColor(255, 239, 197, round(40 * alpha)))
        highlight.setColorAt(1.0, QColor(255, 239, 197, 0))
        pen = QPen(QBrush(highlight), 1.1)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawLine(QPointF(highlight_start - 2.0, 1.25), QPointF(highlight_end + 4.0, 1.25))
        p.restore()


class ResizeGrip(QWidget):
    """右下角缩放手柄：按住拖动时由 OverlayWindow 统一计算并应用新比例。"""

    pressed = Signal(object)
    moved = Signal(object)
    released = Signal()

    BASE = 18.0

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._scale = 1.0
        self._ghost = False
        self._hover = False
        self._pressed = False
        self.setFixedSize(int(self.BASE), int(self.BASE))
        self.setCursor(Qt.CursorShape.SizeFDiagCursor)
        self.setToolTip("拖动调节大小")
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    def set_ui_scale(self, scale: float) -> None:
        self._scale = max(MIN_UI_SCALE, min(MAX_UI_SCALE, float(scale)))
        size = _px(self.BASE, self._scale)
        self.setFixedSize(size, size)
        self.update()

    def set_ghost(self, ghost: bool) -> None:
        self._ghost = bool(ghost)
        self.update()

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = True
            self.update()
            self.pressed.emit(event.globalPosition().toPoint())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._pressed and (event.buttons() & Qt.MouseButton.LeftButton):
            self.moved.emit(event.globalPosition().toPoint())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._pressed:
            self._pressed = False
            self.update()
            self.released.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.scale(self._scale, self._scale)
        base = theme.GOLD_BRIGHT if self._ghost else theme.GOLD
        alpha = 235 if (self._hover or self._pressed) else (155 if self._ghost else 105)
        segments = ((11.0, 15.6, 15.6, 11.0), (7.6, 15.6, 15.6, 7.6), (4.2, 15.6, 15.6, 4.2))
        if self._ghost:
            shadow_pen = QPen(QColor(0, 0, 0, 130), 1.8)
            shadow_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(shadow_pen)
            for x1, y1, x2, y2 in segments:
                p.drawLine(QPointF(x1 + 0.8, y1 + 1.0), QPointF(x2 + 0.8, y2 + 1.0))
        pen = QPen(theme.alpha(base, alpha), 1.5)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        for x1, y1, x2, y2 in segments:
            p.drawLine(QPointF(x1, y1), QPointF(x2, y2))
        p.end()
