"""视觉主题：颜色、字体、全局调色板与菜单样式。"""

from __future__ import annotations

from PySide6.QtGui import QColor, QFont, QFontDatabase, QPalette

# 基础色
TEXT = "#F5F0E5"
TEXT_SOFT = "#A7B1AC"
TEXT_MUTED = "#7C8883"
TEXT_FAINT = "#5F6B66"

GOLD = "#E7BF6B"
GOLD_BRIGHT = "#F7D992"
GOLD_DEEP = "#B78A3C"

# 国内行情惯例：红涨绿跌
UP = "#F0645D"
DOWN = "#31BD8D"
FLAT = "#C8BC9C"

LIVE = "#45D5A1"
WAIT = "#E7BF6B"
OFFLINE = "#F08A65"

_families: set[str] | None = None
_ui_family: str | None = None
_num_family: str | None = None


def _ensure_families() -> None:
    global _families, _ui_family, _num_family
    if _families is not None:
        return
    try:
        _families = set(QFontDatabase.families())
    except Exception:  # pragma: no cover - QApplication 尚未创建时
        _families = set()
    for candidate in ("Microsoft YaHei UI", "Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC", "Segoe UI"):
        if candidate in _families:
            _ui_family = candidate
            break
    else:
        _ui_family = "Segoe UI"
    for candidate in ("Bahnschrift", "DIN Alternate", "Segoe UI", "Arial"):
        if candidate in _families:
            _num_family = candidate
            break
    else:
        _num_family = "Segoe UI"


def ui_font(px: float, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    _ensure_families()
    font = QFont(_ui_family or "Segoe UI")
    font.setPixelSize(max(1, round(px)))
    font.setWeight(weight)
    font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
    return font


def num_font(px: float, weight: QFont.Weight = QFont.Weight.DemiBold, spacing: float = 0.0) -> QFont:
    _ensure_families()
    font = QFont(_num_family or "Segoe UI")
    font.setPixelSize(max(1, round(px)))
    font.setWeight(weight)
    font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
    if spacing:
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, spacing)
    return font


def color(value: str | QColor) -> QColor:
    return QColor(value) if isinstance(value, str) else QColor(value)


def alpha(value: str | QColor, a: float) -> QColor:
    """返回带透明度的颜色；a 为 0–255。"""

    c = color(value)
    c.setAlpha(max(0, min(255, round(a))))
    return c


def mix(first: str | QColor, second: str | QColor, t: float) -> QColor:
    t = max(0.0, min(1.0, t))
    a, b = color(first), color(second)
    return QColor(
        round(a.red() + (b.red() - a.red()) * t),
        round(a.green() + (b.green() - a.green()) * t),
        round(a.blue() + (b.blue() - a.blue()) * t),
        round(a.alpha() + (b.alpha() - a.alpha()) * t),
    )


def price_color(change: float) -> str:
    if change > 1e-9:
        return UP
    if change < -1e-9:
        return DOWN
    return FLAT


def format_price(value: float | None) -> str:
    return "--" if value is None else f"{value:.2f}"


def format_change(value: float) -> str:
    if abs(value) < 0.005:
        return "0.00"
    return f"{abs(value):.2f}"


def format_pct(value: float) -> str:
    if abs(value) < 0.005:
        return "0.00%"
    return f"{value:+.2f}%"


def apply_app_theme(app) -> None:
    """Fusion 深色调色板，让托盘菜单、提示框与悬浮窗保持一致。"""

    app.setStyle("Fusion")
    p = QPalette()
    p.setColor(QPalette.ColorRole.Window, QColor("#121717"))
    p.setColor(QPalette.ColorRole.WindowText, QColor(TEXT))
    p.setColor(QPalette.ColorRole.Base, QColor("#161C1B"))
    p.setColor(QPalette.ColorRole.AlternateBase, QColor("#1D2423"))
    p.setColor(QPalette.ColorRole.ToolTipBase, QColor("#1A2020"))
    p.setColor(QPalette.ColorRole.ToolTipText, QColor("#F2ECDE"))
    p.setColor(QPalette.ColorRole.Text, QColor(TEXT))
    p.setColor(QPalette.ColorRole.Button, QColor("#1B2221"))
    p.setColor(QPalette.ColorRole.ButtonText, QColor(TEXT))
    p.setColor(QPalette.ColorRole.BrightText, QColor("#FFFFFF"))
    p.setColor(QPalette.ColorRole.Link, QColor(GOLD))
    p.setColor(QPalette.ColorRole.Highlight, QColor(GOLD))
    p.setColor(QPalette.ColorRole.HighlightedText, QColor("#141815"))
    p.setColor(QPalette.ColorRole.PlaceholderText, QColor(TEXT_MUTED))
    for role in (
        QPalette.ColorRole.WindowText,
        QPalette.ColorRole.Text,
        QPalette.ColorRole.ButtonText,
    ):
        p.setColor(QPalette.ColorGroup.Disabled, role, QColor(TEXT_FAINT))
    app.setPalette(p)
    app.setStyleSheet(
        """
        QToolTip {
            background-color: #1A2020;
            color: #F2ECDE;
            border: 1px solid #3A4441;
            padding: 4px 7px;
        }
        QMessageBox {
            background-color: #121717;
        }
        QMessageBox QLabel {
            color: #EDE7D9;
            font-size: 13px;
        }
        QMessageBox QPushButton {
            background-color: #242D2B;
            color: #F1EADB;
            border: 1px solid #3B4643;
            border-radius: 6px;
            padding: 5px 18px;
            min-width: 64px;
        }
        QMessageBox QPushButton:hover {
            background-color: #2E3936;
            border-color: #C9A35B;
        }
        """
    )


MENU_QSS = """
QMenu {
    background-color: #151B1A;
    color: #EAE4D6;
    border: 1px solid #313B38;
    border-radius: 10px;
    padding: 6px 5px;
    font-family: "Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI";
    font-size: 12px;
}
QMenu::item {
    padding: 7px 28px 7px 30px;
    margin: 1px 3px;
    border-radius: 6px;
}
QMenu::item:selected {
    background-color: rgba(231, 191, 107, 0.14);
    color: #F9E7BD;
}
QMenu::item:disabled {
    color: #5F6B66;
}
QMenu::separator {
    height: 1px;
    background-color: rgba(255, 255, 255, 0.07);
    margin: 5px 12px;
}
QMenu::right-arrow {
    width: 8px;
    height: 8px;
    margin-right: 10px;
}
QMenu::indicator {
    width: 14px;
    height: 14px;
    left: 10px;
}
"""
