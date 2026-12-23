from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def current_version() -> str:
    text = (ROOT / "goldpulse" / "__init__.py").read_text(encoding="utf-8")
    match = re.search(r'__version__\s*=\s*"([^"]+)"', text)
    if not match:
        raise SystemExit("goldpulse/__init__.py 中缺少 __version__")
    return match.group(1)


def sync() -> str:
    version = current_version()
    parts = version.split(".")
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        raise SystemExit(f"版本号必须为 x.y.z：{version}")
    major, minor, patch = parts

    version_info = ROOT / "version_info.txt"
    text = version_info.read_text(encoding="utf-8")
    updated = re.sub(
        r"(filevers|prodvers)=\(\d+,\s*\d+,\s*\d+,\s*\d+\)",
        lambda m: f"{m.group(1)}=({major}, {minor}, {patch}, 0)",
        text,
    )
    updated = re.sub(
        r'(StringStruct\("(?:FileVersion|ProductVersion)",\s*")[^"]+("\))',
        lambda m: m.group(1) + version + m.group(2),
        updated,
    )
    if updated != text:
        version_info.write_text(updated, encoding="utf-8")

    readme = ROOT / "README.md"
    text = readme.read_text(encoding="utf-8")
    updated = re.sub(r"dist-portable-v\d+\.\d+\.\d+", f"dist-portable-v{version}", text)
    updated = re.sub(
        r"GoldPulse-portable-v\d+\.\d+\.\d+\.zip",
        f"GoldPulse-portable-v{version}.zip",
        updated,
    )
    if updated != text:
        readme.write_text(updated, encoding="utf-8")
    return version


if __name__ == "__main__":
    print(sync())
