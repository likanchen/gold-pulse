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
from .netcheck import probe_proxy
from .settings import (
    Settings,
    autostart_supported,
    is_autostart_enabled,
    set_autostart,
)

log = logging.getLogger(__name__)


class SettingsActionsMixin:
    def _apply_settings_snapshot(self, loaded: Settings) -> None:
        if loaded.click_through and self.tray is None:
            loaded.click_through = False
        self.settings = loaded
        self.window.set_always_on_top(bool(loaded.always_on_top))
        self.window.set_locked(bool(loaded.locked))
        self.window.set_click_through(bool(loaded.click_through))
        if isinstance(loaded.x, int) and isinstance(loaded.y, int):
            self.window.move(loaded.x, loaded.y)
            self.window.ensure_on_screen()
        self.window.set_ui_scale(float(loaded.ui_scale))
        self._apply_display_mode()
        self.feed.set_reference_enabled(bool(loaded.offhours_reference))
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

    def _export_settings_to(self, path: Path) -> tuple[bool, str]:
        payload = {
            "application": "GoldPulse",
            "version": __version__,
            "exported_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "settings": asdict(self.settings),
        }
        try:
            target = Path(path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError as exc:
            return False, f"导出设置失败：{exc}"
        return True, f"设置已导出到 {target}。"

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
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError) as exc:
            return False, f"读取设置文件失败：{exc}"
        if isinstance(data, dict) and isinstance(data.get("settings"), dict):
            raw = data["settings"]
        else:
            raw = data
        if not isinstance(raw, dict):
            return False, "设置文件格式无效：顶层应为 JSON 对象。"
        loaded = Settings.from_dict(raw)
        self._apply_settings_snapshot(loaded)
        return True, "设置已导入并应用（窗口位置、显示模式、代理、提醒与更新设置均已更新）。"

    def _on_import_settings_triggered(self) -> None:
        filename, _selected = QFileDialog.getOpenFileName(
            self.window,
            "导入设置",
            str(self.store.home),
            "JSON 文件 (*.json)",
        )
        if not filename:
            return
        ok, message = self._import_settings_from(Path(filename))
        if ok:
            self._show_info("导入设置", message)
        else:
            self._notify("导入设置失败", message)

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
        self._apply_settings_snapshot(loaded)
        self._show_info("恢复默认设置", "已恢复默认设置（窗口位置保留）。")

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
