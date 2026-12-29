"""设置导入/导出/恢复默认与代理测试（拆分自 app.py）。"""

from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import asdict
from pathlib import Path

from PySide6.QtWidgets import QFileDialog, QMessageBox

from . import __version__
from .netcheck import probe_proxy, strip_proxy_credentials
from .settings import (
    Settings,
    autostart_supported,
    is_autostart_enabled,
    set_autostart,
)

log = logging.getLogger(__name__)

_FIELD_LABELS = {
    "x": "窗口位置 X",
    "y": "窗口位置 Y",
    "always_on_top": "始终置顶",
    "locked": "锁定位置与大小",
    "click_through": "点击穿透",
    "click_through_confirmed": "点击穿透确认标记",
    "display_mode": "显示模式",
    "background_alpha": "完整卡片透明度",
    "minimal_alpha": "精简背景透明度",
    "refresh_seconds": "刷新间隔",
    "autostart": "开机自启",
    "ui_scale": "界面缩放",
    "offhours_reference": "休市跟踪参考",
    "reference_product": "参考品种",
    "reference_params": "参考参数",
    "long_holiday_recent": "长假近期估算",
    "auto_check_updates": "启动时检查更新",
    "auto_update_calendar": "自动检查休市日历",
    "calendar_etag": "日历 ETag 缓存",
    "calendar_last_check": "日历上次检查",
    "calendar_last_error": "日历检查错误",
    "calendar_failure_count": "日历检查失败计数",
    "calendar_retry_at": "日历检查退避时间",
    "market_calendar_etags": "全球市场日历 ETag 缓存",
    "market_calendar_last_check": "全球市场日历上次检查",
    "market_calendar_last_error": "全球市场日历检查错误",
    "market_calendar_failure_count": "全球市场日历失败计数",
    "market_calendar_retry_at": "全球市场日历退避时间",
    "market_status_enabled": "显示全球市场开闭市",
    "market_status_markets": "开闭市显示的市场",
    "market_status_show_full": "完整卡片显示市场状态条",
    "market_status_show_minimal": "精简模式显示市场状态条",
    "market_alerts_enabled": "开闭市提醒",
    "market_alert_lead_minutes": "开闭市提前提醒分钟",
    "market_alert_events": "开闭市提醒时点",
    "market_alert_sent": "已触发市场提醒记录",
    "update_skipped_version": "跳过版本",
    "update_etag": "OTA ETag 缓存",
    "update_last_check": "上次检查更新",
    "update_failure_count": "更新失败计数",
    "update_retry_at": "更新退避时间",
    "proxy_url": "代理地址",
    "alert_upper": "上限到价",
    "alert_lower": "下限到价",
    "alert_percent": "百分比变动",
    "alert_percent_baseline": "百分比基准",
    "alert_repeat": "重复提醒",
    "alert_muted": "静音通知",
    "alert_paused": "暂停提醒检查",
    "alert_snooze_until": "提醒暂停至",
    "alert_upper_latched": "上限重新布防标记",
    "alert_lower_latched": "下限重新布防标记",
    "alert_history": "到价提醒历史",
}

_VOLATILE_SETTINGS_FIELDS = {
    "update_etag",
    "update_last_check",
    "update_failure_count",
    "update_retry_at",
    "calendar_etag",
    "calendar_last_check",
    "calendar_last_error",
    "calendar_failure_count",
    "calendar_retry_at",
    "market_calendar_etags",
    "market_calendar_last_check",
    "market_calendar_last_error",
    "market_calendar_failure_count",
    "market_calendar_retry_at",
    "market_alert_sent",
}


class SettingsActionsMixin:
    def _apply_settings_snapshot(self, loaded: Settings) -> None:
        if loaded.click_through and self.tray is None:
            loaded.click_through = False
        self.settings = loaded
        self.window._settings = loaded
        self.window.set_always_on_top(bool(loaded.always_on_top))
        self.window.set_locked(bool(loaded.locked))
        self.window.set_click_through(bool(loaded.click_through))
        if isinstance(loaded.x, int) and isinstance(loaded.y, int):
            self.window.move(loaded.x, loaded.y)
            self.window.ensure_on_screen()
        self.window.set_ui_scale(float(loaded.ui_scale))
        self._apply_display_mode()
        self.feed.set_reference_enabled(bool(loaded.offhours_reference))
        self._apply_market_status_settings()
        self._sync_feed_pause_state()
        self._apply_proxy_env()
        self._apply_refresh_pacing(force=True)
        if autostart_supported():
            try:
                if is_autostart_enabled() != bool(loaded.autostart):
                    set_autostart(bool(loaded.autostart))
            except OSError as exc:
                log.warning("应用导入的开机自启设置失败: %s", exc)
            self.settings.autostart = is_autostart_enabled()
        self._save_settings()
        self._reconcile_mode(force_normal=False)
        self._sync_menu_checks()
        self._update_tray_tooltip()

    def _settings_payload(self, settings: Settings, *, redact_proxy: bool) -> dict:
        values = asdict(settings)
        for key in _VOLATILE_SETTINGS_FIELDS:
            values.pop(key, None)
        if redact_proxy:
            values["proxy_url"] = strip_proxy_credentials(settings.proxy_url)
        return {
            "application": "GoldPulse",
            "version": __version__,
            "exported_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "settings": values,
        }

    def _write_settings_json(self, path: Path, settings: Settings, *, redact_proxy: bool) -> None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(
                self._settings_payload(settings, redact_proxy=redact_proxy),
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

    def _export_settings_to(
        self, path: Path, *, redact_proxy: bool = True
    ) -> tuple[bool, str]:
        try:
            target = Path(path)
            self._write_settings_json(target, self.settings, redact_proxy=redact_proxy)
        except OSError as exc:
            return False, f"导出设置失败：{exc}"
        message = f"设置已导出到 {target}。"
        if redact_proxy and strip_proxy_credentials(self.settings.proxy_url) != (
            self.settings.proxy_url or ""
        ).strip():
            message += " 代理凭据未导出，导入后需要重新填写代理密码。"
        return True, message

    def _on_export_settings_triggered(self) -> None:
        default = self.store.home / "settings-export.json"
        filename, _selected = QFileDialog.getSaveFileName(
            self.window,
            "导出设置",
            str(default),
            "JSON 文件 (*.json)",
        )
        if not filename:
            return
        ok, message = self._export_settings_to(Path(filename))
        if ok:
            self._show_info("导出设置", message)
        else:
            self._notify("导出设置失败", message)

    def _import_settings_from(self, path: Path) -> tuple[bool, str]:
        loaded, error = self._read_settings_file(path)
        if loaded is None:
            return False, error
        backup = self._backup_settings()
        self._apply_settings_snapshot(loaded)
        suffix = f" 原设置已备份到 {backup}。" if backup is not None else ""
        return (
            True,
            "设置已导入并应用（窗口位置、显示模式、代理、提醒与更新设置均已更新）。"
            + suffix,
        )

    def _read_settings_file(self, path: Path) -> tuple[Settings | None, str]:
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError, TypeError) as exc:
            return None, f"读取设置文件失败：{exc}"
        if isinstance(data, dict) and "settings" in data:
            raw = data.get("settings")
            if not isinstance(raw, dict):
                return None, "设置文件格式无效：settings 应为 JSON 对象。"
        else:
            raw = data
        if not isinstance(raw, dict):
            return None, "设置文件格式无效：顶层应为 JSON 对象。"
        raw = {
            key: value
            for key, value in raw.items()
            if key not in _VOLATILE_SETTINGS_FIELDS
        }
        return Settings.from_dict(raw), ""

    def _backup_settings(self) -> Path | None:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        path = self.store.home / f"settings-backup-{stamp}.json"
        try:
            self._write_settings_json(path, self.settings, redact_proxy=False)
        except OSError:
            log.warning("备份当前设置失败: %s", path, exc_info=True)
            return None
        return path

    def _settings_diff(self, loaded: Settings) -> list[str]:
        old_values = asdict(self.settings)
        new_values = asdict(loaded)
        changes: list[str] = []
        for key, old_value in old_values.items():
            new_value = new_values.get(key)
            if old_value == new_value:
                continue
            label = _FIELD_LABELS.get(key, key)
            if key == "proxy_url":
                changes.append(f"{label}（已脱敏，不显示密码）")
            elif isinstance(old_value, (dict, list)):
                changes.append(f"{label} 已变化")
            else:
                changes.append(f"{label}: {old_value!r} → {new_value!r}")
        return changes

    def _on_import_settings_triggered(self) -> None:
        filename, _selected = QFileDialog.getOpenFileName(
            self.window,
            "导入设置",
            str(self.store.home),
            "JSON 文件 (*.json)",
        )
        if not filename:
            return
        loaded, error = self._read_settings_file(Path(filename))
        if loaded is None:
            self._notify("导入设置失败", error)
            return
        changes = self._settings_diff(loaded)
        if not changes:
            self._show_info("导入设置", "设置文件与当前设置完全相同，无需导入。")
            return
        preview = "\n".join(f"• {line}" for line in changes[:12])
        if len(changes) > 12:
            preview += f"\n… 另有 {len(changes) - 12} 项变化"
        answer = QMessageBox.question(
            self.window,
            "确认导入设置",
            f"将导入以下变更：\n\n{preview}\n\n导入前会自动备份当前设置，是否继续？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        backup = self._backup_settings()
        self._apply_settings_snapshot(loaded)
        message = "设置已导入并应用。"
        if backup is not None:
            message += f" 原设置已备份到 {backup}。"
        self._show_info("导入设置", message)

    def _on_reset_settings_triggered(self) -> None:
        answer = QMessageBox.question(
            self.window,
            "恢复默认设置",
            "将恢复默认显示、刷新、提醒、代理与更新设置（保留窗口位置）。\n"
            "是否继续？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        loaded = Settings(x=self.settings.x, y=self.settings.y)
        backup = self._backup_settings()
        self._apply_settings_snapshot(loaded)
        message = "已恢复默认设置（窗口位置保留）。"
        if backup is not None:
            message += f" 原设置已备份到 {backup}。"
        self._show_info("恢复默认设置", message)

    def _on_test_proxy_triggered(self) -> None:
        if getattr(self, "_proxy_testing", False):
            return
        self._proxy_testing = True
        proxy_url = (self.settings.proxy_url or "").strip()
        threading.Thread(
            target=self._run_proxy_probe,
            args=(proxy_url,),
            daemon=True,
        ).start()

    def _run_proxy_probe(self, proxy_url: str) -> None:
        try:
            ok, message = probe_proxy(proxy_url)
        except Exception as exc:  # noqa: BLE001
            ok, message = False, f"代理测试异常：{exc}"
        try:
            self.proxy_probe_finished.emit(bool(ok), str(message))
        except RuntimeError:
            pass

    def _on_proxy_probe_finished(self, ok: bool, message: str) -> None:
        self._proxy_testing = False
        self._notify("代理连接测试成功" if ok else "代理连接测试失败", message)
