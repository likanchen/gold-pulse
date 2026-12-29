"""Windows global hotkeys via RegisterHotKey + Qt native event filter."""

from __future__ import annotations

import ctypes
import logging
import sys
from ctypes import wintypes
from typing import Any, Callable

from PySide6.QtCore import QAbstractNativeEventFilter

log = logging.getLogger(__name__)

WM_HOTKEY = 0x0312
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_NOREPEAT = 0x4000
HOTKEY_CLICK_THROUGH_ID = 0x4750
HOTKEY_TOGGLE_WINDOW_ID = 0x4751

# (id, human readable shortcut, Win32 modifier mask, virtual-key code, description)
HOTKEY_SPECS = (
    (
        HOTKEY_CLICK_THROUGH_ID,
        "Ctrl+Alt+X",
        MOD_CONTROL | MOD_ALT | MOD_NOREPEAT,
        0x58,
        "切换点击穿透",
    ),
    (
        HOTKEY_TOGGLE_WINDOW_ID,
        "Ctrl+Alt+H",
        MOD_CONTROL | MOD_ALT | MOD_NOREPEAT,
        0x48,
        "显示/隐藏悬浮窗",
    ),
)


class GlobalHotkeyFilter(QAbstractNativeEventFilter):
    """Forward WM_HOTKEY messages from Qt's native event dispatcher."""

    def __init__(self, handlers: dict[int, Callable[[], None]]) -> None:
        super().__init__()
        self._handlers = dict(handlers)

    def nativeEventFilter(self, eventType, message):  # noqa: N802 - Qt override
        try:
            if bytes(eventType) in (
                b"windows_generic_MSG",
                b"windows_dispatcher_MSG",
            ):
                msg = wintypes.MSG.from_address(int(message))
                if msg.message == WM_HOTKEY:
                    handler = self._handlers.get(int(msg.wParam))
                    if handler is not None:
                        handler()
                        return True, 0
        except Exception:  # noqa: BLE001 - a malformed native message must not crash UI
            log.debug("全局热键原生事件处理失败", exc_info=True)
        return False, 0


class GlobalHotkeyManager:
    """Owns the native filter and registered Win32 hotkey ids."""

    def __init__(self, app) -> None:
        self._app = app
        self._filter: GlobalHotkeyFilter | None = None
        self._registered: dict[int, str] = {}
        self._user32: Any = None

    @property
    def registered(self) -> dict[int, str]:
        return dict(self._registered)

    def status_text(self) -> str:
        parts = []
        for hotkey_id, shortcut, _mods, _vk, description in HOTKEY_SPECS:
            state = "已注册" if hotkey_id in self._registered else "不可用"
            parts.append(f"{shortcut}={state}（{description}）")
        return "；".join(parts)

    def start(self, handlers: dict[int, Callable[[], None]]) -> dict[int, str]:
        if sys.platform != "win32":
            return {}
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            register = user32.RegisterHotKey
            register.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_uint, ctypes.c_uint]
            register.restype = wintypes.BOOL
            self._user32 = user32
            for hotkey_id, shortcut, mods, vk, description in HOTKEY_SPECS:
                ctypes.set_last_error(0)
                ok = bool(register(None, hotkey_id, mods, vk))
                if ok:
                    self._registered[hotkey_id] = shortcut
                    log.info("已注册全局热键 %s（%s）", shortcut, description)
                else:
                    log.warning(
                        "注册全局热键 %s（%s）失败: Win32 error %s",
                        shortcut,
                        description,
                        ctypes.get_last_error(),
                    )
            if self._registered:
                active = {
                    hotkey_id: handler
                    for hotkey_id, handler in handlers.items()
                    if hotkey_id in self._registered
                }
                self._filter = GlobalHotkeyFilter(active)
                self._app.installNativeEventFilter(self._filter)
            return dict(self._registered)
        except Exception:  # noqa: BLE001
            log.warning("初始化全局热键失败，继续使用窗口/托盘快捷键", exc_info=True)
            return {}

    def stop(self) -> None:
        if self._filter is not None:
            try:
                self._app.removeNativeEventFilter(self._filter)
            except Exception:  # noqa: BLE001
                log.debug("移除全局热键过滤器失败", exc_info=True)
            self._filter = None
        if self._user32 is not None:
            for hotkey_id in list(self._registered):
                try:
                    self._user32.UnregisterHotKey(None, hotkey_id)
                except Exception:  # noqa: BLE001
                    log.debug("注销全局热键 %s 失败", hotkey_id, exc_info=True)
        self._registered.clear()
