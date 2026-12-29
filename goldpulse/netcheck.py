"""代理连通性测试（独立于 UI，方便单测）。"""

from __future__ import annotations

import urllib.parse
import urllib.request

PROXY_TEST_URL = "https://api.github.com/repos/likanchen/gold-pulse"


def is_valid_proxy_url(proxy_url: str, *, max_length: int = 2048) -> bool:
    """Return True for empty input or a syntactically usable HTTP(S) proxy URL."""

    value = (proxy_url or "").strip()
    if not value:
        return True
    if len(value) > max_length:
        return False
    try:
        parsed = urllib.parse.urlsplit(value)
        _port = parsed.port
    except ValueError:
        return False
    return parsed.scheme in ("http", "https") and bool(parsed.hostname)


def _host_for_url(parsed: urllib.parse.SplitResult) -> str:
    host = parsed.hostname or ""
    if ":" in host:
        return f"[{host}]"
    return host


def _mask_proxy(proxy_url: str) -> str:
    value = (proxy_url or "").strip()
    if not value:
        return "系统默认网络"
    try:
        parsed = urllib.parse.urlsplit(value)
        host = _host_for_url(parsed)
        port = f":{parsed.port}" if parsed.port else ""
        if parsed.username:
            return f"{parsed.scheme}://***@{host}{port}"
        return f"{parsed.scheme}://{host}{port}"
    except ValueError:
        return "手动代理"


def strip_proxy_credentials(proxy_url: str) -> str:
    """Return scheme://host[:port] without userinfo, for safe exports/diffs."""

    value = (proxy_url or "").strip()
    if not value:
        return ""
    try:
        parsed = urllib.parse.urlsplit(value)
        host = _host_for_url(parsed)
        port = f":{parsed.port}" if parsed.port else ""
        if not host:
            return ""
        return f"{parsed.scheme}://{host}{port}" if parsed.scheme else f"{host}{port}"
    except ValueError:
        return ""


def probe_proxy(proxy_url: str = "", timeout: float = 6.0) -> tuple[bool, str]:
    value = (proxy_url or "").strip()
    label = _mask_proxy(value)
    if value:
        try:
            parsed = urllib.parse.urlsplit(value)
            if parsed.scheme not in ("http", "https") or not parsed.hostname:
                return False, "代理地址格式无效，应类似 http://127.0.0.1:7890"
        except ValueError:
            return False, "代理地址格式无效"
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": value, "https": value})
        )
    else:
        opener = urllib.request.build_opener()
    request = urllib.request.Request(
        PROXY_TEST_URL,
        headers={
            "User-Agent": "GoldPulse-proxy-test",
            "Accept": "application/vnd.github+json",
        },
    )
    try:
        with opener.open(request, timeout=timeout) as response:
            status = int(getattr(response, "status", 200))
        return True, f"连接 GitHub API 成功（HTTP {status}，{label}）"
    except Exception as exc:  # noqa: BLE001 - 结果反馈给用户
        return False, f"连接 GitHub API 失败（{label}）：{exc}"
