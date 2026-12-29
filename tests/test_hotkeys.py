from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from goldpulse.hotkeys import (  # noqa: E402
    HOTKEY_CLICK_THROUGH_ID,
    HOTKEY_TOGGLE_WINDOW_ID,
    GlobalHotkeyFilter,
    GlobalHotkeyManager,
    WM_HOTKEY,
)


class HotkeyTests(unittest.TestCase):
    def test_hotkey_filter_dispatches_wm_hotkey(self):
        calls: list[str] = []
        filter_obj = GlobalHotkeyFilter({HOTKEY_CLICK_THROUGH_ID: lambda: calls.append("x")})
        fake_msg = SimpleNamespace(message=WM_HOTKEY, wParam=HOTKEY_CLICK_THROUGH_ID)
        with patch("goldpulse.hotkeys.wintypes.MSG.from_address", return_value=fake_msg):
            result = filter_obj.nativeEventFilter(b"windows_generic_MSG", 1234)
        self.assertEqual(result, (True, 0))
        self.assertEqual(calls, ["x"])
        with patch("goldpulse.hotkeys.wintypes.MSG.from_address") as from_address:
            self.assertEqual(filter_obj.nativeEventFilter(b"other", 1234), (False, 0))
            from_address.assert_not_called()

    def test_hotkey_filter_dispatches_system_dispatcher_message(self):
        calls: list[str] = []
        filter_obj = GlobalHotkeyFilter(
            {HOTKEY_TOGGLE_WINDOW_ID: lambda: calls.append("h")}
        )
        fake_msg = SimpleNamespace(message=WM_HOTKEY, wParam=HOTKEY_TOGGLE_WINDOW_ID)
        with patch(
            "goldpulse.hotkeys.wintypes.MSG.from_address", return_value=fake_msg
        ):
            result = filter_obj.nativeEventFilter(b"windows_dispatcher_MSG", 1234)
        self.assertEqual(result, (True, 0))
        self.assertEqual(calls, ["h"])

    @unittest.skipUnless(sys.platform == "win32", "Windows RegisterHotKey only")
    def test_manager_registers_and_unregisters(self):
        user32 = MagicMock()
        user32.RegisterHotKey.return_value = 1
        app = MagicMock()
        calls: list[str] = []
        with patch("goldpulse.hotkeys.ctypes.WinDLL", return_value=user32):
            manager = GlobalHotkeyManager(app)
            registered = manager.start(
                {
                    HOTKEY_CLICK_THROUGH_ID: lambda: calls.append("click"),
                    HOTKEY_TOGGLE_WINDOW_ID: lambda: calls.append("window"),
                }
            )
        self.assertEqual(set(registered), {HOTKEY_CLICK_THROUGH_ID, HOTKEY_TOGGLE_WINDOW_ID})
        self.assertEqual(user32.RegisterHotKey.call_count, 2)
        app.installNativeEventFilter.assert_called_once()
        self.assertIn("Ctrl+Alt+X", manager.status_text())
        self.assertEqual(calls, [])
        with patch("goldpulse.hotkeys.ctypes.WinDLL", return_value=user32):
            manager.stop()
        self.assertEqual(user32.UnregisterHotKey.call_count, 2)
        app.removeNativeEventFilter.assert_called_once()
        self.assertEqual(manager.registered, {})

    @unittest.skipUnless(sys.platform == "win32", "Windows RegisterHotKey only")
    def test_manager_handles_registration_conflict(self):
        user32 = MagicMock()
        user32.RegisterHotKey.return_value = 0
        app = MagicMock()
        with patch("goldpulse.hotkeys.ctypes.WinDLL", return_value=user32):
            manager = GlobalHotkeyManager(app)
            registered = manager.start({HOTKEY_CLICK_THROUGH_ID: lambda: None})
        self.assertEqual(registered, {})
        app.installNativeEventFilter.assert_not_called()


if __name__ == "__main__":
    unittest.main()
