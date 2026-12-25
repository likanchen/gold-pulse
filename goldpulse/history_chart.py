"""Lightweight multi-day close-price chart for the history dialog."""

from __future__ import annotations

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QFont, QLinearGradient, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QSizePolicy, QToolTip, QWidget

from . import theme


class HistoryTrendChart(QWidget):
    """Draw a compact 30/90-day close trend with a hover callout."""

    def __init__(self, rows: list[dict] | None = None, parent=None) -> None:
        super().__init__(parent)
        self._rows: list[dict] = []
        self._hover_index: int | None = None
        self.setMinimumHeight(190)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMouseTracking(True)
        self.set_rows(rows or [])

    @property
    def point_count(self) -> int:
        return len(self._rows)

    def set_rows(self, rows: list[dict]) -> None:
        cleaned: list[dict] = []
        for row in rows:
            try:
                date = str(row.get("date", ""))
                raw_close = row.get("close")
                if raw_close is None:
                    continue
                close = float(raw_close)
            except (TypeError, ValueError):
                continue
            if date and close > 0:
                cleaned.append({**row, "date": date, "close": close})
        cleaned.sort(key=lambda item: item["date"])
        self._rows = cleaned
        self._hover_index = None
        self.update()

    def _plot_rect(self) -> QRectF:
        return QRectF(58.0, 30.0, max(10.0, self.width() - 76.0), max(40.0, self.height() - 62.0))

    def _index_at(self, x: float) -> int | None:
        if not self._rows:
            return None
        plot = self._plot_rect()
        if not (plot.left() <= x <= plot.right()):
            return None
        if len(self._rows) == 1:
            return 0
        ratio = (x - plot.left()) / plot.width()
        return max(0, min(len(self._rows) - 1, round(ratio * (len(self._rows) - 1))))

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        index = self._index_at(event.position().x())
        if index != self._hover_index:
            self._hover_index = index
            self.update()
        if index is not None:
            row = self._rows[index]
            change = row.get("change_pct")
            change_text = "" if change is None else f" · {float(change):+.2f}%"
            QToolTip.showText(
                self.mapToGlobal(QPoint(int(event.position().x()), int(event.position().y()) - 18)),
                f"{row['date']}  收盘 ¥{row['close']:.2f}{change_text}",
                self,
            )
        else:
            QToolTip.hideText()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover_index = None
        QToolTip.hideText()
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        palette = self.palette()
        background = palette.window().color().lighter(112)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(background)
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 8, 8)
        painter.setPen(QPen(theme.color(theme.TEXT_FAINT), 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 8, 8)

        painter.setFont(theme.ui_font(11, QFont.Weight.Medium))
        painter.setPen(theme.color(theme.TEXT_SOFT))
        painter.drawText(QRectF(14, 7, self.width() - 28, 18), Qt.AlignmentFlag.AlignLeft, "多日收盘走势")
        if not self._rows:
            painter.setPen(theme.color(theme.TEXT_MUTED))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "暂无历史行情")
            return

        plot = self._plot_rect()
        values = [float(row["close"]) for row in self._rows]
        low, high = min(values), max(values)
        if high - low < 1e-9:
            pad = max(0.01, high * 0.001)
            low, high = low - pad, high + pad
        else:
            pad = (high - low) * 0.12
            low, high = low - pad, high + pad

        grid_pen = QPen(theme.alpha(theme.TEXT_MUTED, 38), 1)
        label_font = theme.num_font(10)
        painter.setFont(label_font)
        for line_index in range(4):
            ratio = line_index / 3.0
            y = plot.top() + plot.height() * ratio
            painter.setPen(grid_pen)
            painter.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
            price = high - (high - low) * ratio
            painter.setPen(theme.alpha(theme.TEXT_MUTED, 220))
            painter.drawText(
                QRectF(6, y - 8, plot.left() - 12, 16),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                f"{price:.2f}",
            )

        count = len(self._rows)
        points: list[QPointF] = []
        for index, value in enumerate(values):
            x = plot.left() if count == 1 else plot.left() + plot.width() * index / (count - 1)
            y = plot.top() + plot.height() * (high - value) / (high - low)
            points.append(QPointF(x, y))

        if len(points) > 1:
            area = QPolygonF([QPointF(points[0].x(), plot.bottom()), *points, QPointF(points[-1].x(), plot.bottom())])
            gradient = QLinearGradient(0, plot.top(), 0, plot.bottom())
            gradient.setColorAt(0.0, theme.alpha(theme.GOLD, 70))
            gradient.setColorAt(1.0, theme.alpha(theme.GOLD, 4))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(gradient)
            painter.drawPolygon(area)
            path = QPainterPath(points[0])
            for point in points[1:]:
                path.lineTo(point)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(theme.color(theme.GOLD), 2.1, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            painter.drawPath(path)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(theme.color(theme.GOLD_BRIGHT))
        painter.drawEllipse(points[-1], 3.5, 3.5)

        date_font = theme.ui_font(10)
        painter.setFont(date_font)
        painter.setPen(theme.color(theme.TEXT_MUTED))
        painter.drawText(
            QRectF(plot.left(), plot.bottom() + 7, 100, 16),
            Qt.AlignmentFlag.AlignLeft,
            str(self._rows[0]["date"]),
        )
        painter.drawText(
            QRectF(plot.right() - 110, plot.bottom() + 7, 110, 16),
            Qt.AlignmentFlag.AlignRight,
            str(self._rows[-1]["date"]),
        )
        if self._hover_index is not None and 0 <= self._hover_index < len(points):
            point = points[self._hover_index]
            painter.setPen(QPen(theme.alpha(theme.TEXT_SOFT, 120), 1, Qt.PenStyle.DashLine))
            painter.drawLine(QPointF(point.x(), plot.top()), QPointF(point.x(), plot.bottom()))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(theme.color(theme.GOLD_BRIGHT))
            painter.drawEllipse(point, 4.5, 4.5)
