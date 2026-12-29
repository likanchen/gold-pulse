"""更新检查、下载、安装与一次性更新通知（拆分自 app.py）。"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

from PySide6.QtCore import QTimer, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QMessageBox, QProgressDialog, QSystemTrayIcon

from . import __version__
from .dialogs import UpdateDialog
from .market import now_beijing
from .updater import (
    RELEASES_PAGE_URL,
    UpdateCancelled,
    UpdateInfo,
    can_self_update,
    cleanup_update_artifacts,
    current_install_dir,
    download_update,
    fetch_latest_update,
    install_downloaded_update,
    is_frozen_app,
)

log = logging.getLogger(__name__)


class UpdateActionsMixin:
    def _auto_check_updates(self) -> None:
        if self._quitting or not self.settings.auto_check_updates:
            return
        retry_at = float(self.settings.update_retry_at or 0.0)
        if time.time() < retry_at:
            log.info(
                "自动检查更新处于失败退避期，延后到 %s",
                time.strftime(
                    "%Y-%m-%d %H:%M:%S",
                    time.localtime(retry_at),
                ),
            )
            self._schedule_update_retry(retry_at)
            return
        self._start_update_check(silent=True)

    def _schedule_update_retry(self, retry_at: float) -> None:
        if getattr(self, "_update_retry_armed_for", 0.0) == retry_at:
            return
        self._update_retry_armed_for = retry_at
        delay_ms = int(max(0.0, retry_at - time.time()) * 1000) + 500
        QTimer.singleShot(max(500, delay_ms), self._run_scheduled_update_check)

    def _run_scheduled_update_check(self) -> None:
        self._update_retry_armed_for = 0.0
        if self._quitting:
            return
        retry_at = float(self.settings.update_retry_at or 0.0)
        if time.time() < retry_at:
            self._schedule_update_retry(retry_at)
            return
        self._auto_check_updates()

    def _on_check_update_triggered(self, checked: bool = False) -> None:
        self._start_update_check(silent=False)

    def _start_update_check(self, *, silent: bool) -> None:
        if self._update_checking or self._update_downloading:
            return
        self._update_check_silent = bool(silent)
        self._update_checking = True
        self._last_update_error = ""
        self._update_check_not_modified = False
        self._sync_menu_checks()
        bridge = self.update_bridge
        current = __version__
        # 手动检查必须绕过 ETag；启动时若本地没有已发现更新信息，也不应被 304 挡住。
        etag = (
            (self.settings.update_etag or "")
            if bool(silent) and self._update_available is not None
            else ""
        )
        self._update_check_etag = etag

        def worker() -> None:
            meta: dict[str, object] = {}
            try:
                info = fetch_latest_update(
                    current, timeout=8.0, etag=etag, state=meta
                )
            except Exception as exc:  # noqa: BLE001
                if meta.get("etag") is not None:
                    self._update_check_etag = str(meta.get("etag") or "")
                bridge.check_failed.emit(str(exc) or "检查更新失败")
            else:
                self._update_check_etag = str(meta.get("etag") or "")
                self._update_check_not_modified = bool(meta.get("not_modified"))
                bridge.checked.emit(info)

        self._update_thread = threading.Thread(
            target=worker, name="goldpulse-update-check", daemon=True
        )
        self._update_thread.start()

    def _on_update_checked(self, info: object) -> None:
        self._update_checking = False
        not_modified = bool(getattr(self, "_update_check_not_modified", False))
        self._update_check_not_modified = False
        self._last_update_check_at = now_beijing().strftime("%Y-%m-%d %H:%M:%S")
        self._last_update_error = ""
        self.settings.update_last_check = self._last_update_check_at
        self.settings.update_failure_count = 0
        self.settings.update_retry_at = 0.0
        if self._update_check_etag:
            self.settings.update_etag = self._update_check_etag[:256]
        self._save_settings()
        if not_modified and not isinstance(info, UpdateInfo):
            # 304 只表示远端元数据未变，不能清掉此前已发现的更新。
            update = self._update_available
            self._sync_menu_checks()
            if isinstance(update, UpdateInfo):
                log.info("检查更新：远端元数据未变化（304），保留 v%s", update.version)
                return
            self._update_available = None
            log.info("检查更新：当前已是最新版本 v%s", __version__)
            if not self._update_check_silent:
                self._show_info("检查更新", f"当前已是最新版本 v{__version__}。")
            return
        self._update_available = info if isinstance(info, UpdateInfo) else None
        self._sync_menu_checks()
        update = self._update_available
        if update is None:
            log.info("检查更新：当前已是最新版本 v%s", __version__)
            if not self._update_check_silent:
                self._show_info("检查更新", f"当前已是最新版本 v{__version__}。")
            return
        log.info("发现新版本 v%s", update.version)
        if self._update_check_silent:
            if update.version == self.settings.update_skipped_version:
                log.info("自动检查已跳过用户忽略的版本 v%s", update.version)
                return
            if self.tray is not None:
                self.tray.showMessage(
                    "金脉 · 发现新版本",
                    f"v{update.version} 已发布；右键菜单 → 更新 → 检查更新…",
                    QSystemTrayIcon.MessageIcon.Information,
                    8000,
                )
            return
        self._show_update_dialog()

    def _on_update_check_failed(self, message: str) -> None:
        self._update_checking = False
        self._last_update_check_at = now_beijing().strftime("%Y-%m-%d %H:%M:%S")
        self._last_update_error = message
        self.settings.update_last_check = self._last_update_check_at
        failures = max(0, int(self.settings.update_failure_count or 0)) + 1
        self.settings.update_failure_count = min(20, failures)
        delay = min(3600.0, 300.0 * (2 ** min(8, failures - 1)))
        self.settings.update_retry_at = time.time() + delay
        if self._update_check_etag:
            self.settings.update_etag = self._update_check_etag[:256]
        self._save_settings()
        log.info("检查更新失败: %s", message)
        self._sync_menu_checks()
        if not self._update_check_silent:
            self._notify("检查更新失败", message)

    def _show_update_dialog(self) -> None:
        update = self._update_available
        if update is None:
            return
        dialog = UpdateDialog(self.window, update, __version__, can_self_update())
        dialog.exec()
        choice = dialog.choice
        dialog.deleteLater()
        if choice == "install":
            self._start_update_download(update)
        elif choice == "open":
            QDesktopServices.openUrl(QUrl(update.html_url))
        elif choice == "skip":
            self.settings.update_skipped_version = update.version
            self._save_settings()
            self._sync_menu_checks()
            log.info("用户选择跳过版本 v%s", update.version)

    def _on_auto_check_updates_toggled(self, checked: bool) -> None:
        self.settings.auto_check_updates = bool(checked)
        self._save_settings()
        self._sync_menu_checks()

    def _on_open_releases_triggered(self, checked: bool = False) -> None:
        QDesktopServices.openUrl(QUrl(RELEASES_PAGE_URL))

    def _display_update_notice(self) -> None:
        notice = self._startup_update_notice
        self._startup_update_notice = None
        if notice is None:
            return
        if notice.kind == "success":
            log.info("更新成功: %s", notice.message)
            if self.tray is not None:
                self.tray.showMessage(
                    "金脉 · 更新完成",
                    notice.message,
                    QSystemTrayIcon.MessageIcon.Information,
                    8000,
                )
            elif self.window.isVisible():
                self._show_info(notice.title, notice.message)
            else:
                self._toast_fallback(notice.title, notice.message)
        else:
            log.warning("更新失败提示: %s", notice.message)
            if self.window.isVisible():
                QMessageBox.warning(self.window, notice.title, notice.message)
            elif self.tray is not None:
                self.tray.showMessage(
                    notice.title,
                    notice.message,
                    QSystemTrayIcon.MessageIcon.Warning,
                    10000,
                )
            else:
                self._toast_fallback(notice.title, notice.message)

    def _cleanup_update_artifacts(self) -> None:
        try:
            install_dir = current_install_dir() if is_frozen_app() else None
            removed = cleanup_update_artifacts(self.store.home, install_dir)
            if removed:
                log.info("清理更新残留: %s", "、".join(removed))
        except Exception:  # noqa: BLE001
            log.debug("清理更新残留失败", exc_info=True)

    def _start_update_download(self, update: UpdateInfo) -> None:
        if self._update_downloading or update is None:
            return
        self._update_downloading = True
        self._download_cancel.clear()
        self._last_update_error = ""
        self._sync_menu_checks()
        updates_dir = self.store.home / "updates"
        updates_dir.mkdir(parents=True, exist_ok=True)

        dialog = QProgressDialog(
            f"正在下载新版本 v{update.version}…", "取消", 0, 100, self.window
        )
        dialog.setWindowTitle("正在更新金脉")
        dialog.setWindowModality(Qt.WindowModality.WindowModal)
        dialog.setMinimumDuration(0)
        dialog.setAutoClose(False)
        dialog.setAutoReset(False)
        dialog.canceled.connect(self._on_cancel_update_download)
        dialog.show()
        self._progress_dialog = dialog
        bridge = self.update_bridge
        cancel_event = self._download_cancel

        def progress(done: int, total: int) -> None:
            bridge.progress.emit(int(done), int(total or 0))

        def worker() -> None:
            try:
                path = download_update(
                    update,
                    updates_dir,
                    timeout=120.0,
                    progress=progress,
                    cancel_check=cancel_event.is_set,
                )
            except UpdateCancelled:
                bridge.download_failed.emit("__cancelled__")
            except Exception as exc:  # noqa: BLE001
                bridge.download_failed.emit(str(exc) or "更新下载失败")
            else:
                bridge.downloaded.emit(update, path)

        self._update_download_thread = threading.Thread(
            target=worker, name="goldpulse-update-download", daemon=True
        )
        self._update_download_thread.start()

    def _on_cancel_update_download(self) -> None:
        self._download_cancel.set()
        if self._progress_dialog is not None:
            self._progress_dialog.setLabelText("正在取消下载…")

    def _on_update_progress(self, done: int, total: int) -> None:
        dialog = self._progress_dialog
        if dialog is None:
            return
        if total > 0:
            dialog.setMaximum(total)
            dialog.setValue(min(done, total))
            dialog.setLabelText(
                f"正在下载更新… {done / (1024 * 1024):.1f} / "
                f"{total / (1024 * 1024):.1f} MB"
            )
        else:
            dialog.setMaximum(0)
            dialog.setLabelText(f"正在下载更新… {done / (1024 * 1024):.1f} MB")

    def _close_progress_dialog(self) -> None:
        dialog = self._progress_dialog
        self._progress_dialog = None
        if dialog is not None:
            try:
                dialog.close()
                dialog.deleteLater()
            except Exception:  # pragma: no cover
                pass

    def _on_update_downloaded(self, info: object, path: object) -> None:
        self._update_downloading = False
        self._close_progress_dialog()
        self._sync_menu_checks()
        if not isinstance(info, UpdateInfo):
            return
        path = Path(path)
        self._last_update_download_path = path
        log.info("更新包下载并校验完成: %s", path)
        answer = QMessageBox.question(
            self.window,
            "更新包已下载",
            f"v{info.version} 已下载并通过 SHA-256 校验。\n"
            "是否立即退出当前程序并安装更新？\n配置与缓存目录不会变动。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        ok, message = self._install_update(info, path)
        if not ok:
            self._notify("无法安装更新", message)
            return
        log.info("准备退出并应用更新: %s", message)
        self.quit()

    def _on_update_download_failed(self, message: str) -> None:
        self._update_downloading = False
        self._close_progress_dialog()
        self._sync_menu_checks()
        if message == "__cancelled__":
            log.info("用户取消更新下载")
            return
        self._last_update_error = message
        log.warning("更新下载失败: %s", message)
        self._notify("更新下载失败", message)

    def _install_update(self, update: UpdateInfo, zip_path: Path) -> tuple[bool, str]:
        if not is_frozen_app():
            return False, "当前为源码运行模式，不能自动替换程序；请手动解压更新包。"
        return install_downloaded_update(Path(zip_path), update, self.store.home)
