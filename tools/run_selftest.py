from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print("usage: run_selftest.py <exe> <report>")
        return 2
    exe, report = Path(argv[1]), Path(argv[2])
    env = os.environ.copy()
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    try:
        proc = subprocess.run(
            [str(exe), "--self-test"],
            env=env,
            timeout=120,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except subprocess.TimeoutExpired:
        print("packaged self-test timed out")
        return 1
    if proc.returncode != 0:
        print(f"packaged self-test exit code {proc.returncode}")
        print((proc.stderr or "")[-2000:])
        return 1
    text = report.read_text(encoding="utf-8", errors="replace") if report.exists() else ""
    if "SELFTEST OK" not in text:
        print("packaged self-test report missing SELFTEST OK")
        return 1
    print(text.strip())
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
