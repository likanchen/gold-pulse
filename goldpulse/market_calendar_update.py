"""Signed remote updates for per-exchange global market calendars."""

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
from .calendar_update import (
    CALENDAR_CHECK_INTERVAL_SECONDS,
    CALENDAR_RETRY_BASE_SECONDS,
    CALENDAR_RETRY_MAX_SECONDS,
    CALENDAR_TIMER_INTERVAL_MS,
)
from .global_markets import (
    MarketCalendarError,
    clear_market_cache,
    has_market_override,
    list_markets,
    market_file_order,
    market_info,
    market_order,
    parse_market_calendar_text,
)
from .market import now_beijing
from .settings import _atomic_write_text
from .updater import verify_data_signature

log = logging.getLogger(__name__)

REMOTE_MARKET_CALENDAR_BASE = (
    "https://raw.githubusercontent.com/likanchen/gold-pulse/"
    "calendar-data/market_calendars/"
)
TRUSTED_MARKET_CALENDAR_PREFIX = (
    "https://raw.githubusercontent.com/likanchen/gold-pulse/"
)
MAX_MARKET_CALENDAR_BYTES = 512 * 1024
MAX_MARKET_SIGNATURE_BYTES = 8 * 1024
_MARKET_ID_PATTERN = r"^[a-z0-9_]+$"


class MarketCalendarUpdateError(Exception):
    """Raised when a remote market calendar cannot be fetched or verified."""


def _canonical_market_bytes(text: str) -> bytes:
    return text.replace("\r\n", "\n").replace("\r", "\n").encode("utf-8")


def _validate_market_id(market_id: str) -> None:
    import re

    if not isinstance(market_id, str) or not re.fullmatch(
        _MARKET_ID_PATTERN, market_id
    ):
        raise MarketCalendarUpdateError("市场标识格式无效")


def _market_url(market_id: str, suffix: str = ".json") -> str:
    _validate_market_id(market_id)
    url = f"{REMOTE_MARKET_CALENDAR_BASE}{market_id}{suffix}"
    if not url.startswith(TRUSTED_MARKET_CALENDAR_PREFIX):
        raise MarketCalendarUpdateError("市场日历地址不是受信任的仓库地址")
    return url


def fetch_remote_market_calendar(
    market_id: str, etag: str = "", timeout: float = 8.0
) -> tuple[str | None, str]:
    url = _market_url(market_id)
    headers = {
        "User-Agent": f"GoldPulse/{__version__}",
        "Accept": "application/json, text/plain, */*",
    }
    if etag:
        headers["If-None-Match"] = etag
    try:
        request = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(request, timeout=timeout) as response:
            new_etag = response.headers.get("ETag", "") or etag
            raw = response.read(MAX_MARKET_CALENDAR_BYTES + 1)
    except urllib.error.HTTPError as exc:
        if exc.code == 304:
            return None, etag
        raise MarketCalendarUpdateError(f"GitHub 返回 HTTP {exc.code}") from exc
    except Exception as exc:  # noqa: BLE001
        raise MarketCalendarUpdateError(f"无法连接 GitHub：{exc}") from exc
    if len(raw) > MAX_MARKET_CALENDAR_BYTES:
        raise MarketCalendarUpdateError("市场日历文件超过体积限制")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise MarketCalendarUpdateError("市场日历不是有效 UTF-8") from exc
    return text, str(new_etag or "")


def fetch_remote_market_signature(market_id: str, timeout: float = 8.0) -> str:
    url = _market_url(market_id, ".json.sig")
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": f"GoldPulse/{__version__}",
            "Accept": "text/plain, */*",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read(MAX_MARKET_SIGNATURE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        raise MarketCalendarUpdateError(f"GitHub 返回 HTTP {exc.code}") from exc
    except Exception as exc:  # noqa: BLE001
        raise MarketCalendarUpdateError(f"无法获取市场日历签名：{exc}") from exc
    if len(raw) > MAX_MARKET_SIGNATURE_BYTES:
        raise MarketCalendarUpdateError("市场日历签名文件超过体积限制")
    try:
        return raw.decode("ascii")
    except UnicodeDecodeError as exc:
        raise MarketCalendarUpdateError("市场日历签名不是 ASCII") from exc


def verify_market_calendar_signature(text: str, signature_text: str) -> bool:
    try:
        signature = base64.b64decode(
            str(signature_text).strip().encode("ascii"), validate=True
        )
    except (ValueError, UnicodeError):
        return False
    return verify_data_signature(_canonical_market_bytes(text), signature)


def _market_calendar_order(info: dict[str, Any]) -> tuple[str, str, str]:
    """Order market data by update date, coverage end and last schedule version."""

    return market_order(info)


def fetch_verified_market_calendar(
    market_id: str, etag: str = "", timeout: float = 8.0
) -> dict[str, Any]:
    text, new_etag = fetch_remote_market_calendar(
        market_id, etag=etag, timeout=timeout
    )
    if text is None:
        return {"market_id": market_id, "unchanged": True, "etag": new_etag}
    signature_text = fetch_remote_market_signature(market_id, timeout=timeout)
    if not verify_market_calendar_signature(text, signature_text):
        raise MarketCalendarUpdateError(
            "远端市场日历 RSA 签名验证失败，已拒绝替换"
        )
    try:
        info = parse_market_calendar_text(text, expected_id=market_id)
    except MarketCalendarError as exc:
        raise MarketCalendarUpdateError(f"远端市场日历内容无效：{exc}") from exc
    return {
        "market_id": market_id,
        "unchanged": False,
        "etag": new_etag,
        "text": text,
        "info": info,
    }


class MarketCalendarBridge(QObject):
    checked = Signal(object)
    failed = Signal(str)


class MarketCalendarUpdateMixin:
    """Daily signed update checks for per-exchange global market calendars."""

    def _setup_market_calendar_auto_update(self, start: bool) -> None:
        self._market_calendar_next_check_at = 0.0
        self._market_calendar_auto_timer = QTimer(self)
        self._market_calendar_auto_timer.setInterval(CALENDAR_TIMER_INTERVAL_MS)
        self._market_calendar_auto_timer.timeout.connect(
            self._auto_check_market_calendars
        )
        if start:
            self._market_calendar_auto_timer.start()
            if self.settings.auto_update_calendar:
                QTimer.singleShot(4500, self._auto_check_market_calendars)

    def _auto_check_market_calendars(self) -> None:
        if getattr(self, "_quitting", False) or not self.settings.auto_update_calendar:
            return
        now = time.time()
        retry_at = float(self.settings.market_calendar_retry_at or 0.0)
        next_check_at = float(
            getattr(self, "_market_calendar_next_check_at", 0.0)
        )
        due_at = max(retry_at, next_check_at)
        if now < due_at:
            log.info(
                "全球市场日历自动检查尚未到期/处于退避期，延后到 %s",
                time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(due_at)),
            )
            return
        self._start_market_calendar_check()
        if getattr(self, "_market_calendar_checking", False):
            self._market_calendar_next_check_at = (
                now + CALENDAR_CHECK_INTERVAL_SECONDS
            )

    def _start_market_calendar_check(self, *, silent: bool = True) -> None:
        if getattr(self, "_market_calendar_checking", False):
            return
        self._market_calendar_checking = True
        self._market_calendar_check_silent = bool(silent)
        etags = dict(self.settings.market_calendar_etags or {})
        bridge = self.market_calendar_bridge

        def worker() -> None:
            items: dict[str, Any] = {}
            errors: dict[str, str] = {}
            try:
                market_ids = [item["id"] for item in list_markets()]
            except Exception as exc:  # noqa: BLE001
                try:
                    bridge.failed.emit(str(exc) or "读取市场日历失败")
                except RuntimeError:
                    pass
                return
            for market_id in market_ids:
                try:
                    etag = str(etags.get(market_id, ""))
                    if etag and not has_market_override(market_id):
                        # 本机已没有对应覆盖文件；304 无法恢复它，必须无条件重取。
                        etag = ""
                    result = fetch_verified_market_calendar(
                        market_id,
                        etag=etag,
                        timeout=8.0,
                    )
                except Exception as exc:  # noqa: BLE001
                    errors[market_id] = str(exc)
                else:
                    items[market_id] = result
            try:
                bridge.checked.emit({"items": items, "errors": errors})
            except RuntimeError:
                pass

        self._market_calendar_check_thread = threading.Thread(
            target=worker, name="goldpulse-market-calendar-check", daemon=True
        )
        self._market_calendar_check_thread.start()

    def _on_market_calendar_checked(self, result: object) -> None:
        self._market_calendar_checking = False
        if getattr(self, "_quitting", False):
            return
        if not isinstance(result, dict):
            self._on_market_calendar_check_failed("市场日历检查结果无效")
            return
        self.settings.market_calendar_last_check = now_beijing().strftime(
            "%Y-%m-%d %H:%M:%S"
        )
        items = result.get("items")
        errors = result.get("errors")
        if not isinstance(items, dict):
            items = {}
        if not isinstance(errors, dict):
            errors = {}
        error_map = {str(key): str(value) for key, value in errors.items()}
        etags = dict(self.settings.market_calendar_etags or {})
        updated: list[str] = []
        for market_id, item in items.items():
            if not isinstance(item, dict):
                continue
            etag = str(item.get("etag") or "")
            if item.get("unchanged"):
                if etag:
                    etags[str(market_id)] = etag[:256]
                continue
            text = item.get("text")
            info = item.get("info")
            if not isinstance(text, str) or not isinstance(info, dict):
                error_map[str(market_id)] = "远端市场日历返回内容不完整"
                continue
            try:
                current = market_info(str(market_id))
            except MarketCalendarError as exc:
                error_map[str(market_id)] = str(exc)
                continue
            current_order = (
                market_file_order(str(market_id))
                if str(market_id) == "sge"
                else _market_calendar_order(current)
            )
            if _market_calendar_order(info) <= current_order:
                log.info(
                    "远端市场日历 %s 不比当前新（%s <= %s），忽略",
                    market_id,
                    _market_calendar_order(info),
                    current_order,
                )
                continue
            target = self.store.home / "market_calendars" / f"{market_id}.json"
            try:
                _atomic_write_text(target, text)
            except OSError as exc:
                error_map[str(market_id)] = f"写入失败：{exc}"
                continue
            updated.append(str(market_id))
            if etag:
                etags[str(market_id)] = etag[:256]
        if updated:
            clear_market_cache()
            if hasattr(self, "_apply_market_status_settings"):
                self._apply_market_status_settings()
            names = []
            for market_id in updated:
                try:
                    names.append(str(market_info(market_id).get("name") or market_id))
                except MarketCalendarError:
                    names.append(market_id)
            message = "已自动更新：" + "、".join(names)
            log.info("全球市场日历已自动更新: %s", ", ".join(updated))
            if not getattr(self, "_suppress_calendar_notifications", False):
                if self._market_calendar_check_silent:
                    self._notify("全球市场日历已自动更新", message)
                else:
                    self._show_info("全球市场日历已更新", message)
        self.settings.market_calendar_etags = etags
        failures = int(self.settings.market_calendar_failure_count or 0)
        if error_map:
            detail = "；".join(
                f"{key}: {value}" for key, value in error_map.items()
            )
            self.settings.market_calendar_last_error = detail[:200]
            failures = min(20, failures + 1)
            self.settings.market_calendar_failure_count = failures
            delay = min(
                CALENDAR_RETRY_MAX_SECONDS,
                CALENDAR_RETRY_BASE_SECONDS * (2 ** min(6, failures - 1)),
            )
            self.settings.market_calendar_retry_at = time.time() + delay
            self._market_calendar_next_check_at = 0.0
            log.warning("检查全球市场日历失败: %s", detail)
        else:
            self.settings.market_calendar_last_error = ""
            self.settings.market_calendar_failure_count = 0
            self.settings.market_calendar_retry_at = 0.0
            self._market_calendar_next_check_at = (
                time.time() + CALENDAR_CHECK_INTERVAL_SECONDS
            )
        self._save_settings()
        self._sync_menu_checks()
        if not self._market_calendar_check_silent and not getattr(
            self, "_suppress_calendar_notifications", False
        ):
            if error_map:
                self._notify(
                    "检查全球市场日历失败",
                    "；".join(
                        f"{key}: {value}" for key, value in error_map.items()
                    ),
                )
            elif not updated:
                self._show_info(
                    "全球市场日历已是最新",
                    f"已检查 {len(items)} 个已接入市场，未发现更新。",
                )

    def _on_market_calendar_check_failed(self, message: str) -> None:
        self._market_calendar_checking = False
        if getattr(self, "_quitting", False):
            return
        self._market_calendar_next_check_at = 0.0
        self.settings.market_calendar_last_check = now_beijing().strftime(
            "%Y-%m-%d %H:%M:%S"
        )
        self.settings.market_calendar_last_error = str(message)[:200]
        failures = min(
            20, int(self.settings.market_calendar_failure_count or 0) + 1
        )
        self.settings.market_calendar_failure_count = failures
        delay = min(
            CALENDAR_RETRY_MAX_SECONDS,
            CALENDAR_RETRY_BASE_SECONDS * (2 ** min(6, failures - 1)),
        )
        self.settings.market_calendar_retry_at = time.time() + delay
        self._save_settings()
        self._sync_menu_checks()
        log.warning("检查全球市场日历失败: %s", message)
        if not self._market_calendar_check_silent and not getattr(
            self, "_suppress_calendar_notifications", False
        ):
            self._notify("检查全球市场日历失败", str(message))
