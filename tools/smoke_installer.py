"""Install, self-test and uninstall the built Inno Setup package."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path


def _run(args: list[str], timeout: float, env: dict | None = None) -> int:
    proc = subprocess.run(
        args,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
    )
    if proc.returncode != 0:
        print("command failed:", args[0], "rc=", proc.returncode)
        print((proc.stdout or "")[-1500:])
        print((proc.stderr or "")[-1500:])
    return proc.returncode


def main(argv: list[str]) -> int:
    if len(argv) != 5:
        print("usage: smoke_installer.py <setup.exe> <install_dir> <home_dir> <report.txt>")
        return 2
    setup = Path(argv[1]).resolve()
    install_dir = Path(argv[2]).resolve()
    home_dir = Path(argv[3]).resolve()
    report = Path(argv[4]).resolve()
    for path in (install_dir, home_dir, report):
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        elif path.exists():
            path.unlink(missing_ok=True)
    home_dir.mkdir(parents=True, exist_ok=True)
    if not setup.is_file():
        print("installer missing:", setup)
        return 1
    rc = _run(
        [
            str(setup),
            "/VERYSILENT",
            "/SUPPRESSMSGBOXES",
            "/NORESTART",
            "/SP-",
            f"/DIR={install_dir}",
            f"/LOG={report.with_suffix('.install.log')}",
        ],
        timeout=300,
    )
    if rc != 0:
        print("installer failed", rc)
        return 1
    installed_exe = install_dir / "GoldPulse.exe"
    helper = install_dir / "update_helper.exe"
    if not installed_exe.is_file() or not helper.is_file():
        print("installed files missing")
        return 1
    env = os.environ.copy()
    env.update(
        {
            "GOLDPULSE_HOME": str(home_dir),
            "QT_QPA_PLATFORM": "offscreen",
            "GOLDPULSE_SELFTEST_LOG": str(report),
        }
    )
    rc = _run(
        [sys.executable, str(Path(__file__).with_name("run_selftest.py")), str(installed_exe), str(report)],
        timeout=150,
        env=env,
    )
    if rc != 0:
        print("installed self-test failed")
        return 1
    uninstaller = install_dir / "unins000.exe"
    if not uninstaller.is_file():
        print("uninstaller missing")
        return 1
    rc = _run(
        [str(uninstaller), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"],
        timeout=180,
    )
    if rc != 0:
        print("uninstaller failed", rc)
        return 1
    deadline = time.time() + 30.0
    while time.time() < deadline and installed_exe.exists():
        time.sleep(0.5)
    if installed_exe.exists():
        print("uninstall left GoldPulse.exe behind")
        return 1
    print("installer smoke test passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
