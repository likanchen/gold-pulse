"""透明无边框悬浮窗：拖动、位置记忆、阴影与动画节拍。"""

from __future__ import annotations

import logging
import sys
import ctypes

from PySide6.QtCore import QEvent, QPoint, QRect, QRectF, QSize, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication, QPainter
from PySide6.QtWidgets import QWidget

from . import MAX_UI_SCALE, MIN_UI_SCALE
from .settings import DISPLAY_MODE_MINIMAL, Settings
from .widgets import (
    SHADOW_MARGIN,
    Card,
    ResizeGrip,
)

log = logging.getLogger(__name__)

WS_EX_TRANSPARENT = 0x00000020
WS_EX_LAYERED = 0x00080000
GWL_EXSTYLE = -20
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020


def click_through_exstyle(style: int, enabled: bool) -> int:
    """Compute a Win32 extended window style with click-through hit testing."""

    if enabled:
        return int(style) | WS_EX_TRANSPARENT | WS_EX_LAYERED
    return int(style) & ~WS_EX_TRANSPARENT


def _set_hwnd_click_through(hwnd: int, enabled: bool) -> bool:
    """Toggle WS_EX_TRANSPARENT on an existing Windows HWND without recreating it."""

    if sys.platform != "win32" or not hwnd:
        return False
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        get_long = user32.GetWindowLongPtrW
        get_long.argtypes = [ctypes.c_void_p, ctypes.c_int]
        get_long.restype = ctypes.c_ssize_t
        set_long = user32.SetWindowLongPtrW
        set_long.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
        set_long.restype = ctypes.c_ssize_t
        set_window_pos = user32.SetWindowPos
        set_window_pos.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint,
        ]
        set_window_pos.restype = ctypes.c_bool

        ctypes.set_last_error(0)
        style = int(get_long(ctypes.c_void_p(hwnd), GWL_EXSTYLE))
        if ctypes.get_last_error() != 0:
            return False
        wanted = click_through_exstyle(style, enabled)
        ctypes.set_last_error(0)
        set_long(ctypes.c_void_p(hwnd), GWL_EXSTYLE, wanted)
        if ctypes.get_last_error() != 0:
            return False
        flags = SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED
        if not set_window_pos(ctypes.c_void_p(hwnd), None, 0, 0, 0, 0, flags):
            return False
        return True
    except Exception:  # pragma: no cover - native API differences
        log.debug("设置点击穿透扩展样式失败", exc_info=True)
        return False


# 拖动/缩放/切换模式时，距屏幕可用区域边缘不超过该像素数就吸附贴边。
EDGE_SNAP_PX = 8


def snap_position_to_edges(
    x: int,
    y: int,
    width: int,
    height: int,
    avail: QRect,
    *,
    threshold: int = EDGE_SNAP_PX,
) -> tuple[int, int]:
    """夹紧到可用区域并吸附到四边（适用于多显示器/混合 DPI 的任意可用矩形）。"""

    left = avail.left()
    right = max(left, avail.right() - width + 1)
    top = avail.top()
    bottom = max(top, avail.bottom() - height + 1)
    nx = min(max(int(x), left), right)
    ny = min(max(int(y), top), bottom)
    if abs(nx - left) <= threshold:
        nx = left
    elif abs(nx - right) <= threshold:
        nx = right
    if abs(ny - top) <= threshold:
        ny = top
    elif abs(ny - bottom) <= threshold:
        ny = bottom
    return nx, ny


class OverlayWindow(QWidget):
    position_changed = Signal(int, int)
    menu_requested = Signal(object)
    close_requested = Signal()
    scale_changed = Signal(float)

    def __init__(self, settings: Settings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._settings = settings
        self._locked = settings.locked
        self._click_through = False
        self._qt_click_through = False
        self._force_close = False
        # 全透明模式在外层没有阴影边距，必须在恢复/裁剪初始位置之前就按
        # 全透明尺寸初始化，否则角落窗口会先按卡片尺寸被夹紧，再缩小后留下空隙。
        self._ghost = settings.display_mode == DISPLAY_MODE_MINIMAL
        self._ui_scale = 1.0
        self._resizing = False
        self._resize_start_scale = 1.0
        self._resize_start_global = QPoint()
        self._resize_start_width = 0
        self._resize_start_height = 0
        self._resize_start_pos = QPoint()
        self._resize_anchors: set[str] = set()

        self._dragging = False
        self._drag_moved = False
        self._press_global: QPoint | None = None
        self._drag_offset = QPoint()
        self._cursor_overridden = False

        self._pulse_phase = 0.0
        self._pulse_timer = QTimer(self)
        self._pulse_timer.setInterval(85)
        self._pulse_timer.timeout.connect(self._advance_pulse)

        self.setWindowTitle("金脉 · AU9999 金价悬浮窗")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setWindowFlags(self._window_flags(settings.always_on_top))

        self.card = Card(settings.refresh_seconds, self)
        self.card.set_market_strip_mode_visibility(
            bool(settings.market_status_enabled and settings.market_status_show_full),
            bool(settings.market_status_enabled and settings.market_status_show_minimal),
        )
        self.card.market_strip.set_markets(settings.market_status_markets)
        self.card.set_alpha(
            settings.minimal_alpha if self._ghost else settings.background_alpha
        )
        if self._ghost:
            self.card.set_ghost(True)
        self.grip = ResizeGrip(self)
        self.grip.pressed.connect(self._begin_resize)
        self.grip.moved.connect(self._continue_resize)
        self.grip.released.connect(self._finish_resize)
        self._apply_ui_scale(settings.ui_scale)
        self.grip.setVisible(not self._locked)

        for target in self.card._drag_targets:
            target.installEventFilter(self)

        self._restore_initial_position()

    # ---- 窗口标志与位置 ---------------------------------------------------
    @staticmethod
    def _window_flags(on_top: bool, click_through: bool = False) -> Qt.WindowType:
        flags = Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool
        if on_top:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        if click_through:
            flags |= Qt.WindowType.WindowTransparentForInput
        return flags

    def _visible_amount(self, target: QRect) -> tuple[QRect | None, int]:
        best_screen = None
        best_area = 0
        for screen in QGuiApplication.screens():
            overlap = screen.availableGeometry().intersected(target)
            area = max(0, overlap.width()) * max(0, overlap.height())
            if area > best_area:
                best_screen, best_area = screen, area
        return best_screen, best_area

    def _restore_initial_position(self) -> None:
        primary = QGuiApplication.primaryScreen()
        if primary is None:
            return
        x, y = self._settings.x, self._settings.y
        if isinstance(x, int) and isinstance(y, int):
            target = QRect(x, y, self.width(), self.height())
            screen, area = self._visible_amount(target)
            if screen is not None and area >= 100 * 70:
                avail = screen.availableGeometry()
                nx = min(max(x, avail.left()), max(avail.left(), avail.right() - self.width() + 1))
                ny = min(max(y, avail.top()), max(avail.top(), avail.bottom() - self.height() + 1))
                super().move(nx, ny)
                return
        avail = primary.availableGeometry()
        nx = max(avail.left(), avail.right() - self.width() - 22 + 1)
        ny = avail.top() + 30
        super().move(nx, ny)

    def ensure_on_screen(self, *, emit_signal: bool = True) -> None:
        """显示器分辨率/数量变化后，把悬浮窗拉回可见区域。"""

        primary = QGuiApplication.primaryScreen()
        if primary is None:
            return
        target = QRect(self.pos(), QSize(self.width(), self.height()))
        screen, area = self._visible_amount(target)
        if screen is None or area < 80 * 50:
            screen = primary
        avail = screen.availableGeometry()
        nx = min(max(target.x(), avail.left()), max(avail.left(), avail.right() - self.width() + 1))
        ny = min(max(target.y(), avail.top()), max(avail.top(), avail.bottom() - self.height() + 1))
        if (nx, ny) != (target.x(), target.y()):
            self.move(nx, ny)
            if emit_signal:
                self.position_changed.emit(self.x(), self.y())

    def _anchor_screen(self):
        return (
            QGuiApplication.screenAt(self.frameGeometry().center())
            or self.screen()
            or QGuiApplication.primaryScreen()
        )

    def _anchored_edges(self) -> set[str]:
        screen = self._anchor_screen()
        if screen is None:
            return set()
        avail = screen.availableGeometry()
        edges: set[str] = set()
        if abs(self.x() - avail.left()) <= 1:
            edges.add("left")
        elif abs(self.x() - (avail.right() - self.width() + 1)) <= 1:
            edges.add("right")
        if abs(self.y() - avail.top()) <= 1:
            edges.add("top")
        elif abs(self.y() - (avail.bottom() - self.height() + 1)) <= 1:
            edges.add("bottom")
        return edges

    def _restore_edge_anchors(self, edges: set[str], *, emit_signal: bool = True) -> None:
        """窗口尺寸/模式改变后，沿用改变前贴住的屏幕边缘重新贴边。"""

        screen = self._anchor_screen()
        before = (self.x(), self.y())
        if screen is not None and edges:
            avail = screen.availableGeometry()
            x, y = self.x(), self.y()
            if "left" in edges:
                x = avail.left()
            elif "right" in edges:
                x = avail.right() - self.width() + 1
            if "top" in edges:
                y = avail.top()
            elif "bottom" in edges:
                y = avail.bottom() - self.height() + 1
            self.move(x, y)
        self.ensure_on_screen(emit_signal=False)
        if emit_signal and (self.x(), self.y()) != before:
            self.position_changed.emit(self.x(), self.y())

    def _move_to_clamped(self, wanted: QPoint, cursor_global: QPoint) -> None:
        screen = QGuiApplication.screenAt(cursor_global) or self.screen() or QGuiApplication.primaryScreen()
        if screen is None:
            self.move(wanted)
            return
        avail = screen.availableGeometry()
        nx = min(max(wanted.x(), avail.left()), max(avail.left(), avail.right() - self.width() + 1))
        ny = min(max(wanted.y(), avail.top()), max(avail.top(), avail.bottom() - self.height() + 1))
        nx, ny = snap_position_to_edges(
            nx, ny, self.width(), self.height(), avail, threshold=EDGE_SNAP_PX
        )
        self.move(nx, ny)

    def set_always_on_top(self, enabled: bool) -> None:
        if bool(self.windowFlags() & Qt.WindowType.WindowStaysOnTopHint) == bool(enabled):
            return
        was_visible = self.isVisible()
        pos = self.pos()
        size = self.size()
        self.setWindowFlags(
            self._window_flags(
                enabled,
                self._click_through if self._qt_click_through else False,
            )
        )
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.move(pos)
        self.resize(size)
        if was_visible:
            self.show()
        if self._click_through and not self._qt_click_through:
            _set_hwnd_click_through(int(self.winId()), True)
        self.position_changed.emit(self.x(), self.y())

    def set_locked(self, locked: bool) -> None:
        self._locked = bool(locked)
        if self._locked and self._dragging:
            self._end_drag()
        if self._locked and self._resizing:
            self._resizing = False
        self.grip.setVisible(not self._locked)

    def set_market_strip_enabled(self, enabled: bool) -> None:
        self.set_market_strip_mode_visibility(enabled, enabled)

    def set_market_strip_mode_visibility(
        self, full_enabled: bool, minimal_enabled: bool
    ) -> None:
        edges = self._anchored_edges()
        self.card.set_market_strip_mode_visibility(full_enabled, minimal_enabled)
        self._apply_ui_scale(self._ui_scale)
        self._restore_edge_anchors(edges)
        self.update()

    def set_click_through(self, enabled: bool) -> None:
        """让鼠标事件穿过悬浮窗；优先用 Win32 扩展样式，避免重建窗口。"""

        enabled = bool(enabled)
        if enabled == self._click_through:
            return
        self._click_through = enabled
        if _set_hwnd_click_through(int(self.winId()), enabled):
            self._qt_click_through = False
            self.update()
            return
        self._apply_qt_click_through(enabled)

    def _apply_qt_click_through(self, enabled: bool) -> None:
        self._qt_click_through = bool(enabled)
        was_visible = self.isVisible()
        pos = self.pos()
        size = self.size()
        self.setWindowFlags(self._window_flags(self._settings.always_on_top, enabled))
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.move(pos)
        self.resize(size)
        if was_visible:
            self.show()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._click_through and not self._qt_click_through:
            _set_hwnd_click_through(int(self.winId()), True)

    def set_ghost_mode(self, ghost: bool) -> None:
        """全透明“仅数字＋折线”模式：去掉底色、阴影、标题与页脚，仅保留内容。"""

        ghost = bool(ghost)
        if ghost == self._ghost:
            return
        edges = self._anchored_edges()
        self._ghost = ghost
        self.card.set_ghost(ghost)
        self.grip.set_ghost(ghost)
        self._apply_ui_scale(self._ui_scale)
        self._restore_edge_anchors(edges)
        self.update()

    # ---- 缩放（拖拽手柄 / 设置恢复） --------------------------------------
    def _apply_ui_scale(self, scale: float) -> None:
        scale = max(MIN_UI_SCALE, min(MAX_UI_SCALE, float(scale)))
        self._ui_scale = round(scale, 2)
        self.card.set_ui_scale(self._ui_scale)
        self.grip.set_ui_scale(self._ui_scale)
        self.grip.set_ghost(self._ghost)
        margin = 0 if self._ghost else max(1, int(round(SHADOW_MARGIN * self._ui_scale)))
        self.setFixedSize(self.card.width() + margin * 2, self.card.height() + margin * 2)
        self.card.move(margin, margin)
        self._position_resize_grip()
        self.update()

    def set_ui_scale(self, scale: float) -> None:
        """设置整窗缩放比例（0.75–1.75），保持左上角位置并夹紧在当前屏幕内。"""

        try:
            requested = float(scale)
        except (TypeError, ValueError):
            return
        new_scale = round(max(MIN_UI_SCALE, min(MAX_UI_SCALE, requested)), 2)
        if abs(new_scale - self._ui_scale) < 0.0005:
            return
        edges = self._anchored_edges()
        self._apply_ui_scale(new_scale)
        self._restore_edge_anchors(edges)
        self.scale_changed.emit(self._ui_scale)

    def _position_resize_grip(self) -> None:
        scale = self._ui_scale
        margin = 0 if self._ghost else max(1, int(round(SHADOW_MARGIN * scale)))
        size = self.grip.width()
        inset = max(1, int(round(2 * scale)))
        self.grip.move(
            max(0, self.width() - margin - size - inset),
            max(0, self.height() - margin - size - inset),
        )
        self.grip.raise_()

    def _begin_resize(self, global_pos) -> None:
        if self._locked:
            return
        if self._dragging:
            self._end_drag()
        self._resizing = True
        self._resize_start_global = QPoint(global_pos)
        self._resize_start_scale = self._ui_scale
        self._resize_start_width = max(1, self.width())
        self._resize_start_height = max(1, self.height())
        self._resize_start_pos = QPoint(self.pos())
        self._resize_anchors = self._anchored_edges()

    def _continue_resize(self, global_pos) -> None:
        if not self._resizing or self._locked:
            return
        dx = global_pos.x() - self._resize_start_global.x()
        dy = global_pos.y() - self._resize_start_global.y()
        # 右下角拖动：横向与纵向位移各占一半权重，沿对角线或单方向拖动都可用。
        delta_scale = 0.5 * (
            dx / float(self._resize_start_width) + dy / float(self._resize_start_height)
        )
        new_scale = round(
            max(MIN_UI_SCALE, min(MAX_UI_SCALE, self._resize_start_scale + delta_scale)),
            2,
        )
        if abs(new_scale - self._ui_scale) >= 0.0005:
            self._apply_ui_scale(new_scale)
            self._restore_edge_anchors(self._resize_anchors, emit_signal=False)

    def _finish_resize(self) -> None:
        if not self._resizing:
            return
        self._resizing = False
        if self.pos() != self._resize_start_pos:
            self.position_changed.emit(self.x(), self.y())
        self.scale_changed.emit(self._ui_scale)

    def prepare_quit(self) -> None:
        self._force_close = True

    # ---- 动画节拍 ---------------------------------------------------------
    def set_animating(self, enabled: bool) -> None:
        if enabled:
            if not self._pulse_timer.isActive():
                self._pulse_timer.start()
        else:
            if self._pulse_timer.isActive():
                self._pulse_timer.stop()
            self._pulse_phase = 0.0
            self.card.set_pulse(0.0)

    def _advance_pulse(self) -> None:
        self._pulse_phase = (self._pulse_phase + 0.085 / 1.8) % 1.0
        eased = 1.0 - (1.0 - self._pulse_phase) ** 2
        self.card.set_pulse(eased)

    # ---- 拖动与菜单事件 ---------------------------------------------------
    def _start_drag(self, global_pos: QPoint) -> None:
        self._dragging = True
        self._drag_moved = False
        self._press_global = QPoint(global_pos)
        self._drag_offset = global_pos - self.frameGeometry().topLeft()

    def _end_drag(self) -> None:
        was_moved = self._drag_moved
        self._dragging = False
        self._drag_moved = False
        self._press_global = None
        if self._cursor_overridden:
            QGuiApplication.restoreOverrideCursor()
            self._cursor_overridden = False
        if was_moved:
            self.position_changed.emit(self.x(), self.y())

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        etype = event.type()
        if etype == QEvent.Type.MouseButtonPress:
            if event.button() == Qt.MouseButton.LeftButton and not self._locked:
                self._start_drag(event.globalPosition().toPoint())
                if not self._cursor_overridden:
                    QGuiApplication.setOverrideCursor(Qt.CursorShape.ClosedHandCursor)
                    self._cursor_overridden = True
                return True
            if event.button() == Qt.MouseButton.RightButton:
                self.menu_requested.emit(event.globalPosition().toPoint())
                return True
        elif etype == QEvent.Type.MouseMove:
            if self._dragging and self._press_global is not None:
                if not (event.buttons() & Qt.MouseButton.LeftButton):
                    self._end_drag()
                    return False
                global_pos = event.globalPosition().toPoint()
                if not self._drag_moved:
                    delta = global_pos - self._press_global
                    if delta.manhattanLength() >= 3:
                        self._drag_moved = True
                if self._drag_moved:
                    self._move_to_clamped(global_pos - self._drag_offset, global_pos)
                return True
        elif etype == QEvent.Type.MouseButtonRelease:
            if self._dragging and event.button() == Qt.MouseButton.LeftButton:
                self._end_drag()
                return True
        return super().eventFilter(watched, event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and not self._locked:
            self._start_drag(event.globalPosition().toPoint())
            if not self._cursor_overridden:
                QGuiApplication.setOverrideCursor(Qt.CursorShape.ClosedHandCursor)
                self._cursor_overridden = True
            event.accept()
            return
        if event.button() == Qt.MouseButton.RightButton:
            self.menu_requested.emit(event.globalPosition().toPoint())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._dragging and self._press_global is not None:
            global_pos = event.globalPosition().toPoint()
            if not (event.buttons() & Qt.MouseButton.LeftButton):
                self._end_drag()
                return
            if not self._drag_moved:
                delta = global_pos - self._press_global
                if delta.manhattanLength() >= 3:
                    self._drag_moved = True
            if self._drag_moved:
                self._move_to_clamped(global_pos - self._drag_offset, global_pos)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._dragging and event.button() == Qt.MouseButton.LeftButton:
            self._end_drag()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        self.menu_requested.emit(event.globalPos())
        event.accept()

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._force_close:
            event.accept()
        else:
            event.ignore()
            self.close_requested.emit()

    # ---- 阴影 -------------------------------------------------------------
    def paintEvent(self, event) -> None:  # noqa: N802
        if self._ghost:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.scale(self._ui_scale, self._ui_scale)
        p.setPen(Qt.PenStyle.NoPen)
        card_rect = QRectF(
            SHADOW_MARGIN,
            SHADOW_MARGIN,
            self.card.width() / self._ui_scale,
            self.card.height() / self._ui_scale,
        )
        layers = 18
        for i in range(layers, 0, -1):
            spread = i * 0.42
            closeness = 1.0 - i / float(layers)
            alpha = int(2.0 + 8.5 * closeness * closeness)
            p.setBrush(QColor(0, 0, 0, alpha))
            p.drawRoundedRect(
                card_rect.adjusted(-spread * 0.72, -spread * 0.30 + 4.0, spread * 0.72, spread * 0.82 + 4.0),
                22.0 + spread * 0.35,
                22.0 + spread * 0.35,
            )
        p.end()
