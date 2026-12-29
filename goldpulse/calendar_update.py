"""Signed remote holiday-calendar checks and automatic updates."""

from __future__ import annotations

import base64
import logging
import threading
import time
import urllib.error
import urllib.request
from typing import Any

from PySide6.QtCore import QObject, QTimer, Signal

from . import __version__
from .market import now_beijing
from .settings import _atomic_write_text
from .trading_calendar import (
    calendar_order,
    calendar_status,
    normalized_calendar_bytes,
    parse_calendar_text,
    reload_calendar,
)
from .updater import verify_data_signature

log = logging.getLogger(__name__)

REMOTE_CALENDAR_URL = (
    "https://raw.githubusercontent.com/likanchen/gold-pulse/calendar-data/holidays.json"
)
TRUSTED_CALENDAR_PREFIX = (
    "https://raw.githubusercontent.com/likanchen/gold-pulse/"
)
CALENDAR_CHECK_INTERVAL_SECONDS = 24 * 60 * 60.0
# Wake periodically so a failed check can retry after its backoff, while
# successful checks stay limited to once per CALENDAR_CHECK_INTERVAL_SECONDS.
CALENDAR_TIMER_INTERVAL_MS = 30 * 60 * 1000
CALENDAR_RETRY_BASE_SECONDS = 30 * 60.0
CALENDAR_RETRY_MAX_SECONDS = 6 * 60 * 60.0
MAX_CALENDAR_BYTES = 1_000_000
MAX_SIGNATURE_BYTES = 8 * 1024


class CalendarUpdateError(Exception):
    """Raised when a remote calendar cannot be fetched, verified or parsed."""


def _validate_calendar_url(url: str) -> None:
    if not str(url).startswith(TRUSTED_CALENDAR_PREFIX):
        raise CalendarUpdateError("日历地址不是受信任的仓库地址")


def fetch_remote_calendar(
    etag: str = "", timeout: float = 8.0
) -> tuple[str | None, str]:
    """Fetch holidays.json; returns (None, etag) on HTTP 304."""

    _validate_calendar_url(REMOTE_CALENDAR_URL)
    request_headers = {
        "User-Agent": f"GoldPulse/{__version__}",
        "Accept": "application/json, text/plain, */*",
    }
    if etag:
        request_headers["If-None-Match"] = etag
    request = urllib.request.Request(REMOTE_CALENDAR_URL, headers=request_headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            new_etag = response.headers.get("ETag", "") or etag
            raw = response.read(MAX_CALENDAR_BYTES + 1)
    except urllib.error.HTTPError as exc:
        if exc.code == 304:
            return None, etag
        raise CalendarUpdateError(f"GitHub 返回 HTTP {exc.code}") from exc
    except Exception as exc:  # noqa: BLE001
        raise CalendarUpdateError(f"无法连接 GitHub：{exc}") from exc
    if len(raw) > MAX_CALENDAR_BYTES:
        raise CalendarUpdateError("日历文件超过 1 MB 限制")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CalendarUpdateError("日历文件不是有效 UTF-8") from exc
    return text, str(new_etag or "")


def fetch_remote_calendar_signature(timeout: float = 8.0) -> str:
    url = REMOTE_CALENDAR_URL + ".sig"
    _validate_calendar_url(url)
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": f"GoldPulse/{__version__}",
            "Accept": "text/plain, */*",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read(MAX_SIGNATURE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        raise CalendarUpdateError(f"GitHub 返回 HTTP {exc.code}") from exc
    except Exception as exc:  # noqa: BLE001
        raise CalendarUpdateError(f"无法获取日历签名：{exc}") from exc
    if len(raw) > MAX_SIGNATURE_BYTES:
        raise CalendarUpdateError("日历签名文件超过 8 KB 限制")
    try:
        return raw.decode("ascii")
    except UnicodeDecodeError as exc:
        raise CalendarUpdateError("日历签名文件不是 ASCII") from exc


def verify_remote_calendar_signature(text: str, signature_text: str) -> bool:
    try:
        signature = base64.b64decode(
            str(signature_text).strip().encode("ascii"), validate=True
        )
    except (ValueError, UnicodeError):
        return False
    return verify_data_signature(normalized_calendar_bytes(text), signature)


def fetch_verified_calendar(
    etag: str = "", timeout: float = 8.0
) -> dict[str, Any]:
    """Fetch, signature-check and parse the remote calendar in a worker thread."""

    text, new_etag = fetch_remote_calendar(etag=etag, timeout=timeout)
    if text is None:
        return {"unchanged": True, "etag": new_etag}
    signature_text = fetch_remote_calendar_signature(timeout=timeout)
    if not verify_remote_calendar_signature(text, signature_text):
        raise CalendarUpdateError("远端日历 RSA 签名验证失败，已拒绝替换")
    try:
        data = parse_calendar_text(text)
    except ValueError as exc:
        raise CalendarUpdateError(f"远端日历内容无效：{exc}") from exc
    return {
        "unchanged": False,
        "etag": new_etag,
        "text": text,
        "data": data,
    }


class CalendarBridge(QObject):
    checked = Signal(object)
    failed = Signal(str)


class CalendarUpdateMixin:
    """Automatic daily signed-calendar check; manual fetch stays in app.py."""

    def _setup_calendar_auto_update(self, start: bool) -> None:
        self._calendar_next_check_at = 0.0
        self._calendar_auto_timer = QTimer(self)
        self._calendar_auto_timer.setInterval(CALENDAR_TIMER_INTERVAL_MS)
        self._calendar_auto_timer.timeout.connect(self._auto_check_calendar)
        if start:
            self._calendar_auto_timer.start()
            if self.settings.auto_update_calendar:
                QTimer.singleShot(4000, self._auto_check_calendar)

    def _auto_check_calendar(self) -> None:
        if getattr(self, "_quitting", False) or not self.settings.auto_update_calendar:
            return
        now = time.time()
        retry_at = float(self.settings.calendar_retry_at or 0.0)
        next_check_at = float(getattr(self, "_calendar_next_check_at", 0.0))
        due_at = max(retry_at, next_check_at)
        if now < due_at:
            log.info(
                "休市日历自动检查尚未到期/处于退避期，延后到 %s",
                time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(due_at)),
            )
            return
        self._start_calendar_check(silent=True)
        if getattr(self, "_calendar_checking", False):
            self._calendar_next_check_at = now + CALENDAR_CHECK_INTERVAL_SECONDS

    def _on_auto_update_calendar_toggled(self, checked: bool) -> None:
        self.settings.auto_update_calendar = bool(checked)
        self._save_settings()
        self._sync_menu_checks()
        self._calendar_next_check_at = 0.0
        if checked:
            self.settings.calendar_retry_at = 0.0
            self.settings.calendar_failure_count = 0
            self.settings.market_calendar_retry_at = 0.0
            self.settings.market_calendar_failure_count = 0
            self._save_settings()
            QTimer.singleShot(100, self._auto_check_calendar)
            if hasattr(self, "_auto_check_market_calendars"):
                if hasattr(self, "_market_calendar_next_check_at"):
                    self._market_calendar_next_check_at = 0.0
                QTimer.singleShot(150, self._auto_check_market_calendars)

    def _start_calendar_check(self, *, silent: bool = True) -> None:
        if getattr(self, "_calendar_checking", False):
            return
        self._calendar_checking = True
        self._calendar_check_silent = bool(silent)
        etag = str(self.settings.calendar_etag or "")
        if etag:
            user_path = self.store.home / "holidays.json"
            if not user_path.is_file() or calendar_status().get("error"):
                etag = ""
        self._calendar_check_etag = etag
        bridge = self.calendar_bridge

        def worker() -> None:
            try:
                result = fetch_verified_calendar(etag=etag, timeout=8.0)
            except Exception as exc:  # noqa: BLE001
                try:
                    bridge.failed.emit(str(exc) or "检查休市日历失败")
                except RuntimeError:
                    pass
            else:
                try:
                    bridge.checked.emit(result)
                except RuntimeError:
                    pass

        self._calendar_check_thread = threading.Thread(
            target=worker, name="goldpulse-calendar-check", daemon=True
        )
        self._calendar_check_thread.start()

    def _on_calendar_check_checked(self, result: object) -> None:
        self._calendar_checking = False
        if getattr(self, "_quitting", False):
            return
        if not isinstance(result, dict):
            self._on_calendar_check_failed("日历检查结果无效")
            return
        etag = str(result.get("etag") or self._calendar_check_etag or "")
        if result.get("unchanged"):
            self.settings.calendar_last_check = now_beijing().strftime(
                "%Y-%m-%d %H:%M:%S"
            )
            self.settings.calendar_failure_count = 0
            self.settings.calendar_retry_at = 0.0
            self.settings.calendar_last_error = ""
            self._calendar_next_check_at = (
                time.time() + CALENDAR_CHECK_INTERVAL_SECONDS
            )
            if etag:
                self.settings.calendar_etag = etag[:256]
            self._save_settings()
            self._sync_menu_checks()
            log.info("检查休市日历：远端内容未变化（304）")
            return
        text = result.get("text")
        data = result.get("data")
        if not isinstance(text, str) or not isinstance(data, dict):
            self._on_calendar_check_failed("远端日历返回内容不完整")
            return
        current = calendar_status()
        remote_order = calendar_order(data.get("updated_at"), data.get("latest"))
        current_order = calendar_order(
            current.get("updated_at"), current.get("latest")
        )
        if remote_order <= current_order:
            self.settings.calendar_last_check = now_beijing().strftime(
                "%Y-%m-%d %H:%M:%S"
            )
            self.settings.calendar_failure_count = 0
            self.settings.calendar_retry_at = 0.0
            self.settings.calendar_last_error = ""
            self._calendar_next_check_at = (
                time.time() + CALENDAR_CHECK_INTERVAL_SECONDS
            )
            self._save_settings()
            self._sync_menu_checks()
            log.info(
                "远端休市日历不比当前新（远端 %s / 当前 %s），不覆盖",
                remote_order,
                current_order,
            )
            return
        try:
            status = self._apply_remote_calendar_text(text)
        except Exception as exc:  # noqa: BLE001
            self._on_calendar_check_failed(str(exc))
            return
        self.settings.calendar_last_check = now_beijing().strftime(
            "%Y-%m-%d %H:%M:%S"
        )
        self.settings.calendar_failure_count = 0
        self.settings.calendar_retry_at = 0.0
        self.settings.calendar_last_error = ""
        self._calendar_next_check_at = time.time() + CALENDAR_CHECK_INTERVAL_SECONDS
        if etag:
            self.settings.calendar_etag = etag[:256]
        self._save_settings()
        self._sync_menu_checks()
        log.info(
            "休市日历已自动更新 %s ~ %s（source=%s）",
            status["earliest"],
            status["latest"],
            status["source"],
        )
        message = (
            f"已自动更新至 {status['earliest']} 至 {status['latest']}"
            f"（{status['source']}），RSA 签名校验通过。"
        )
        if not getattr(self, "_suppress_calendar_notifications", False):
            if self._calendar_check_silent:
                self._notify("休市日历已自动更新", message)
            else:
                self._show_info("休市日历已更新", message)

    def _on_calendar_check_failed(self, message: str) -> None:
        self._calendar_checking = False
        if getattr(self, "_quitting", False):
            return
        self._calendar_next_check_at = 0.0
        self.settings.calendar_last_check = now_beijing().strftime("%Y-%m-%d %H:%M:%S")
        self.settings.calendar_last_error = str(message)[:200]
        failures = max(0, int(self.settings.calendar_failure_count or 0)) + 1
        self.settings.calendar_failure_count = min(20, failures)
        delay = min(
            CALENDAR_RETRY_MAX_SECONDS,
            CALENDAR_RETRY_BASE_SECONDS * (2 ** min(6, failures - 1)),
        )
        self.settings.calendar_retry_at = time.time() + delay
        self._save_settings()
        self._sync_menu_checks()
        log.warning("检查休市日历失败: %s", message)
        if not self._calendar_check_silent and not getattr(
            self, "_suppress_calendar_notifications", False
        ):
            self._notify("检查休市日历失败", str(message))

    def _apply_remote_calendar_text(self, text: str) -> dict[str, Any]:
        user_path = self.store.home / "holidays.json"
        _atomic_write_text(user_path, text)
        status = reload_calendar(user_path=user_path)
        if status.get("error"):
            raise CalendarUpdateError(str(status["error"]))
        self._calendar_warned = False
        self._reconcile_mode(force_normal=False)
        self._sync_menu_checks()
        self._update_tray_tooltip()
        self._warn_calendar_if_needed()
        return status
