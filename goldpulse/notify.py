"""Windows 通知兜底：系统托盘不可用时通过 Toast 展示提示。"""

from __future__ import annotations

import logging
import os
import subprocess
import sys

log = logging.getLogger(__name__)

_TOAST_APP_ID = "GoldPulse"

_TOAST_SCRIPT = (
    "$ErrorActionPreference = 'Stop'; "
    "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, "
    "ContentType = WindowsRuntime] > $null; "
    "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, "
    "ContentType = WindowsRuntime] > $null; "
    "$template = [Windows.UI.Notifications.ToastNotificationManager]::"
    "GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02); "
    "$texts = $template.GetElementsByTagName('text'); "
    "$texts.Item(0).AppendChild($template.CreateTextNode($env:GOLDPULSE_TOAST_TITLE)) > $null; "
    "$texts.Item(1).AppendChild($template.CreateTextNode($env:GOLDPULSE_TOAST_BODY)) > $null; "
    "$toast = [Windows.UI.Notifications.ToastNotification]::new($template); "
    "[Windows.UI.Notifications.ToastNotificationManager]::"
    "CreateToastNotifier('" + _TOAST_APP_ID + "').Show($toast)"
)


def toast_available() -> bool:
    """只在真实 Windows 桌面会话里启用；离屏测试/自检不弹系统通知。"""

    if sys.platform != "win32":
        return False
    if os.environ.get("QT_QPA_PLATFORM", "").lower() == "offscreen":
        return False
    return os.environ.get("GOLDPULSE_DISABLE_TOAST", "") != "1"


def show_windows_toast(title: str, text: str) -> bool:
    """异步显示 Windows Toast；启动失败时返回 False（由调用方记录日志）。"""

    if not toast_available():
        return False
    env = os.environ.copy()
    env["GOLDPULSE_TOAST_TITLE"] = str(title)[:120]
    env["GOLDPULSE_TOAST_BODY"] = str(text)[:500]
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        process = subprocess.Popen(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-WindowStyle",
                "Hidden",
                "-Command",
                _TOAST_SCRIPT,
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
            close_fds=True,
            creationflags=creationflags,
        )
        try:
            returncode = process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            process.kill()
            return False
        if returncode != 0:
            log.debug("Windows Toast PowerShell 退出码: %s", returncode)
        return returncode == 0
    except Exception:  # noqa: BLE001 - 通知失败不能影响主流程
        log.debug("无法启动 Windows Toast", exc_info=True)
        return False
