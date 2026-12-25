"""End-to-end test of the packaged updater: verifies signature, helper exe and ready marker."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from goldpulse import __version__  # noqa: E402


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: ota_e2e.py <GoldPulse-portable-vX.Y.Z.zip>")
        return 2
    zip_path = Path(argv[1]).resolve()
    sig_path = Path(str(zip_path) + ".sig")
    if not zip_path.is_file() or not sig_path.is_file():
        print("zip or signature missing")
        return 1
    root = Path(tempfile.mkdtemp(prefix=".ota-e2e-", dir=ROOT))
    home = Path(tempfile.mkdtemp(prefix="goldpulse-ota-home-"))
    old_dir = root / "old"
    install = old_dir / "GoldPulse"
    pids: list[int] = []
    try:
        with zipfile.ZipFile(zip_path) as archive:
            helper_bytes = archive.read("GoldPulse/update_helper.exe")
            app_bytes = archive.read("GoldPulse/GoldPulse.exe")
        (install / "_internal").mkdir(parents=True)
        (install / "GoldPulse.exe").write_bytes(b"old-exe")
        (install / "update_helper.exe").write_bytes(helper_bytes)
        child = root / "child.py"
        child.write_text(
            "import base64, hashlib, sys\n"
            "from pathlib import Path\n"
            "from goldpulse import updater\n"
            "install, zp, home = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])\n"
            "version = sys.argv[4]\n"
            "sig = base64.b64decode(Path(str(zp) + '.sig').read_text(encoding='ascii'))\n"
            "info = updater.UpdateInfo(tag='v' + version, version=version, name='test', notes='', "
            "html_url='https://example.invalid', published_at='', asset_name=zp.name, "
            "download_url='https://example.invalid/' + zp.name, size=zp.stat().st_size, "
            "sha256=hashlib.sha256(zp.read_bytes()).hexdigest(), signature=sig)\n"
            "updater.is_frozen_app = lambda: True\n"
            "updater.current_install_dir = lambda: install\n"
            "print(updater.install_downloaded_update(zp, info, home, launch=True), flush=True)\n",
            encoding="utf-8",
        )
        env = os.environ.copy()
        env.update(
            {
                "QT_QPA_PLATFORM": "offscreen",
                "GOLDPULSE_HOME": str(home),
                "PYTHONIOENCODING": "utf-8",
                "PYTHONPATH": str(ROOT),
                "GOLDPULSE_DISABLE_TOAST": "1",
            }
        )
        proc = subprocess.run(
            [
                sys.executable,
                str(child),
                str(install),
                str(zip_path),
                str(home),
                __version__,
            ],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=90,
        )
        if proc.returncode != 0:
            print("installer child failed", proc.returncode, proc.stdout[-500:], proc.stderr[-1000:])
            return 1
        log_path = home / "updates" / "apply_update.log"
        text = ""
        deadline = time.time() + 35.0
        while time.time() < deadline:
            text = log_path.read_text(encoding="utf-8", errors="replace") if log_path.exists() else ""
            if "update ok" in text or "update failed" in text:
                break
            time.sleep(0.25)
        result_path = home / "updates" / "update_result.json"
        result = result_path.read_text(encoding="utf-8", errors="replace") if result_path.exists() else ""
        for match in re.finditer(r"started new pid (\d+)", text):
            pids.append(int(match.group(1)))
        checks = {
            "helper_ok": "update ok" in text,
            "result_ok": '"status":"ok"' in result,
            "pending_consumed": not (home / "updates" / "pending_update.json").exists(),
            "ready_marker": (home / "updates" / "update_ready.json").exists(),
            "installed_exe_matches": (install / "GoldPulse.exe").is_file()
            and hashlib.sha256((install / "GoldPulse.exe").read_bytes()).digest()
            == hashlib.sha256(app_bytes).digest(),
            "old_backup_removed": not list(old_dir.glob("GoldPulse.old-*")),
        }
        if home.resolve().anchor.lower() != install.resolve().anchor.lower():
            checks["cross_volume_copy"] = "copying staged files" in text
        # Wait briefly for the success notice scheduled at startup.
        notice_deadline = time.time() + 3.0
        while time.time() < notice_deadline:
            app_log = home / "goldpulse.log"
            if app_log.exists() and "更新成功" in app_log.read_text(encoding="utf-8", errors="replace"):
                break
            time.sleep(0.2)
        app_log = home / "goldpulse.log"
        checks["success_notice"] = bool(
            app_log.exists()
            and "更新成功" in app_log.read_text(encoding="utf-8", errors="replace")
        )
        print("ota_e2e", checks)
        return 0 if all(checks.values()) else 1
    finally:
        for pid in pids:
            try:
                subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, timeout=15)
            except Exception:
                pass
        time.sleep(0.4)
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(home, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
