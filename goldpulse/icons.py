"""程序图标绘制：一枚写有 Au 的金色圆角币。"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)

from . import theme


def make_app_pixmap(size: int = 256) -> QPixmap:
    """按目标像素尺寸直接绘制，保证 16/24/32 px 也清晰。"""

    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
    p.scale(size / 256.0, size / 256.0)

    body = QRectF(20, 20, 216, 216)
    body_path = QPainterPath()
    body_path.addRoundedRect(body, 56, 56)

    gradient = QLinearGradient(30, 20, 220, 240)
    gradient.setColorAt(0.0, QColor("#FCE8B0"))
    gradient.setColorAt(0.38, QColor("#EEC36E"))
    gradient.setColorAt(0.72, QColor("#D6A24C"))
    gradient.setColorAt(1.0, QColor("#B17E31"))
    p.fillPath(body_path, QBrush(gradient))

    p.save()
    p.setClipPath(body_path)
    sheen = QRadialGradient(QPointF(86, 66), 150)
    sheen.setColorAt(0.0, QColor(255, 251, 230, 105))
    sheen.setColorAt(0.55, QColor(255, 248, 220, 18))
    sheen.setColorAt(1.0, QColor(255, 248, 220, 0))
    p.fillRect(body, sheen)
    bottom = QLinearGradient(0, 150, 0, 236)
    bottom.setColorAt(0.0, QColor(80, 50, 10, 0))
    bottom.setColorAt(1.0, QColor(80, 50, 10, 62))
    p.fillRect(QRectF(20, 140, 216, 96), bottom)
    p.restore()

    inner = QRectF(31, 31, 194, 194)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(QColor(70, 45, 10, 58), 4.5))
    p.drawRoundedRect(inner, 47, 47)
    p.setPen(QPen(QColor(255, 246, 214, 80), 1.6))
    p.drawRoundedRect(inner.adjusted(4, 4, -4, -4), 43, 43)

    font = theme.num_font(108, QFont.Weight.Bold, 0.5)
    p.setFont(font)
    text_rect = QRectF(20, 36, 216, 184)
    p.setPen(QColor(255, 244, 208, 85))
    p.drawText(text_rect.translated(2.0, 3.0), Qt.AlignmentFlag.AlignCenter, "Au")
    p.setPen(QColor("#1C1A13"))
    p.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, "Au")

    # 右下角一枚小小的行情折线，增加“行情”属性。
    chart_pen = QPen(QColor(38, 33, 22, 190), 6.0)
    chart_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    chart_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(chart_pen)
    p.drawPolyline(
        [
            QPointF(158, 196),
            QPointF(177, 185),
            QPointF(194, 191),
            QPointF(217, 166),
        ]
    )
    p.end()
    return pm


def make_app_icon() -> QIcon:
    icon = QIcon()
    for size in (16, 20, 24, 32, 40, 48, 64, 128, 256):
        icon.addPixmap(make_app_pixmap(size))
    return icon
