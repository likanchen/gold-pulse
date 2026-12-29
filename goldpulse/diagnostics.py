"""Sanitized diagnostics bundle export."""

from __future__ import annotations

import os
import re
import time
import zipfile
from pathlib import Path

_PROXY_CREDENTIAL_RE = re.compile(
    r"((?:https?|socks5?)://)([^/\s:@]+)(?::[^/\s@]*)?@", re.IGNORECASE
)


def sanitize_diagnostic_text(
    text: str,
    *,
    home: Path | None = None,
    extra_paths: tuple[Path, ...] = (),
) -> str:
    result = str(text or "")
    replacements: list[tuple[str, str]] = []
    if home is not None:
        replacements.append((str(Path(home)), "<GOLDPULSE_HOME>"))
    for value in (
        os.environ.get("USERPROFILE", ""),
        os.environ.get("HOME", ""),
    ):
        if value and len(value) > 3:
            replacements.append((value, "<USERPROFILE>"))
    for path in extra_paths:
        if str(path) and len(str(path)) > 3:
            replacements.append((str(path), "<PATH>"))
    # Longest first so nested paths are replaced by their most specific label.
    for old, new in sorted(replacements, key=lambda item: len(item[0]), reverse=True):
        variants = {old, old.replace("\\", "/"), old.replace("/", "\\")}
        for variant in sorted(variants, key=len, reverse=True):
            result = re.sub(re.escape(variant), new, result, flags=re.IGNORECASE)
    result = _PROXY_CREDENTIAL_RE.sub(r"\1***@", result)
    return result


def export_diagnostics_bundle(
    target: Path,
    diagnostics_text: str,
    log_path: Path,
    home: Path,
    *,
    extra_paths: tuple[Path, ...] = (),
) -> Path:
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "diagnostics.txt",
            sanitize_diagnostic_text(
                diagnostics_text, home=home, extra_paths=extra_paths
            ),
        )
        if Path(log_path).is_file():
            log_text = Path(log_path).read_text(encoding="utf-8", errors="replace")[-2_000_000:]
            archive.writestr(
                "goldpulse.log",
                sanitize_diagnostic_text(log_text, home=home, extra_paths=extra_paths),
            )
        archive.writestr(
            "README.txt",
            "GoldPulse 脱敏诊断包\n"
            f"导出时间: {time.strftime('%Y-%m-%d %H:%M:%S')}\n"
            "已替换本机用户目录/配置目录/安装路径，并隐藏代理凭据。\n"
            "如仍包含不希望分享的信息，请手动检查后再发送。\n",
        )
    return target
