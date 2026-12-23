"""GitHub Release OTA：检查更新、校验、下载与便携版替换辅助。

安全策略：
- Release 资源必须提供 SHA-256（GitHub asset.digest 或 SHA256SUMS.txt），
  缺失或不匹配时拒绝更新；
- 仅接受 GitHub 的 HTTPS 下载地址，限制下载/解压体积，拒绝 ZIP 路径穿越；
- 自动安装只对 PyInstaller 打包版启用，且安装目录必须可写；
- 更新后由独立的 PowerShell 脚本等待旧进程退出，再替换便携文件夹；
  新版本无法启动时脚本会恢复旧目录并写错误日志。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable

GITHUB_REPO = "likanchen/gold-pulse"
RELEASES_API_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
RELEASES_PAGE_URL = f"https://github.com/{GITHUB_REPO}/releases/latest"
UPDATE_USER_AGENT = "GoldPulse-OTA"
MAX_RELEASE_JSON_BYTES = 2 * 1024 * 1024
MAX_UPDATE_BYTES = 250 * 1024 * 1024
MAX_EXTRACTED_BYTES = 600 * 1024 * 1024
MAX_ZIP_MEMBERS = 5000
CHECKSUM_ASSET_NAMES = ("SHA256SUMS.txt", "SHA256SUMS", "sha256sums.txt")
ASSET_PATTERN = re.compile(r"^GoldPulse-portable-v([0-9][0-9A-Za-z.+-]*)\.zip$")
SHA256_PATTERN = re.compile(r"^[0-9a-fA-F]{64}$")
_ALLOWED_HOSTS = (
    "github.com",
    "api.github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
)


class UpdateError(RuntimeError):
    """OTA 检查、下载或校验失败的统一异常。"""


class UpdateCancelled(UpdateError):
    """用户取消了下载。"""


@dataclass(slots=True)
class UpdateInfo:
    tag: str
    version: str
    name: str
    notes: str
    html_url: str
    published_at: str
    asset_name: str
    download_url: str
    size: int
    sha256: str


# ---------------------------------------------------------------------------
# 版本号
# ---------------------------------------------------------------------------

def parse_version(raw: str) -> tuple[tuple[int, ...], str | None] | None:
    """解析 1.2.3 / v1.2.3 / 1.2.3-beta；非法返回 None。"""

    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if text[:1] in ("v", "V"):
        text = text[1:]
    text = text.split("+", 1)[0]
    main, sep, pre = text.partition("-")
    parts = main.split(".")
    if not parts or any(not part.isdigit() for part in parts):
        return None
    numbers = [int(part) for part in parts]
    while len(numbers) < 3:
        numbers.append(0)
    return (tuple(numbers), pre if sep and pre else None)


def is_newer_version(latest: str, current: str) -> bool:
    latest_v = parse_version(latest)
    current_v = parse_version(current)
    if latest_v is None or current_v is None:
        return False
    latest_nums, latest_pre = latest_v
    current_nums, current_pre = current_v
    if latest_nums != current_nums:
        return latest_nums > current_nums
    if latest_pre is None and current_pre is not None:
        return True
    if latest_pre is not None and current_pre is None:
        return False
    if latest_pre is not None and current_pre is not None:
        return latest_pre > current_pre
    return False


def _normalize_sha256(raw: object) -> str:
    if not isinstance(raw, str):
        return ""
    text = raw.strip()
    if text.lower().startswith("sha256:"):
        text = text.split(":", 1)[1].strip()
    return text.lower() if SHA256_PATTERN.match(text) else ""


def sha256_file(path: Path, *, cancel_check: Callable[[], bool] | None = None) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            if cancel_check is not None and cancel_check():
                raise UpdateCancelled("已取消校验")
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def find_sha256_for_asset(text: str, asset_name: str) -> str:
    """从 SHA256SUMS 文本中查找指定文件名对应的 SHA-256。"""

    for line in (text or "").splitlines():
        parts = line.strip().split()
        if len(parts) < 2:
            continue
        digest = _normalize_sha256(parts[0])
        name = parts[-1].lstrip("*")
        if digest and Path(name).name == asset_name:
            return digest
    return ""


# ---------------------------------------------------------------------------
# GitHub Release
# ---------------------------------------------------------------------------

def _validate_url(url: str) -> None:
    parsed = urllib.parse.urlparse(str(url or ""))
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not any(
        host == allowed or host.endswith("." + allowed) for allowed in _ALLOWED_HOSTS
    ):
        raise UpdateError("更新地址不是受信任的 GitHub HTTPS 地址")


def _http_open(url: str, timeout: float):
    _validate_url(url)
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": f"{UPDATE_USER_AGENT}/{_current_version()}",
            "Accept": "application/vnd.github+json, application/octet-stream, */*",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    return urllib.request.urlopen(request, timeout=timeout)


def _http_get_text(url: str, timeout: float = 8.0) -> str:
    try:
        with _http_open(url, timeout) as response:
            raw = response.read(MAX_RELEASE_JSON_BYTES + 1)
    except UpdateError:
        raise
    except Exception as exc:  # noqa: BLE001 - 给用户可读的错误
        raise UpdateError(f"无法连接 GitHub：{exc}") from exc
    if len(raw) > MAX_RELEASE_JSON_BYTES:
        raise UpdateError("GitHub 响应过大")
    return raw.decode("utf-8", errors="replace")


def _current_version() -> str:
    try:
        from . import __version__

        return str(__version__)
    except Exception:  # pragma: no cover
        return "0"


def _release_asset(payload: dict, version: str) -> dict:
    assets = payload.get("assets")
    if not isinstance(assets, list):
        raise UpdateError("发布信息缺少 assets")
    candidates = [a for a in assets if isinstance(a, dict) and isinstance(a.get("name"), str)]
    preferred = f"GoldPulse-portable-v{version}.zip"
    exact = [a for a in candidates if a["name"] == preferred]
    matched = exact or [a for a in candidates if ASSET_PATTERN.match(a["name"])]
    if not matched:
        raise UpdateError(f"v{version} 发布中没有便携版压缩包")
    asset = matched[0]
    url = asset.get("browser_download_url") or asset.get("url")
    if not isinstance(url, str) or not url:
        raise UpdateError("更新资源缺少下载地址")
    _validate_url(url)
    size = asset.get("size")
    if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
        size = 0
    return asset


def _checksum_asset_url(payload: dict) -> str | None:
    assets = payload.get("assets")
    if not isinstance(assets, list):
        return None
    for asset in assets:
        if (
            isinstance(asset, dict)
            and asset.get("name") in CHECKSUM_ASSET_NAMES
            and isinstance(asset.get("browser_download_url"), str)
        ):
            return asset["browser_download_url"]
    return None


def parse_release_payload(payload: object) -> UpdateInfo:
    """把 GitHub release JSON 解析成 UpdateInfo（sha256 可能为空，稍后由校验文件补齐）。"""

    if not isinstance(payload, dict):
        raise UpdateError("GitHub 发布信息格式无效")
    if payload.get("draft") is True:
        raise UpdateError("最新发布仍是草稿")
    if payload.get("prerelease") is True:
        raise UpdateError("最新发布是预发布版本")
    tag = payload.get("tag_name")
    if not isinstance(tag, str) or parse_version(tag) is None:
        raise UpdateError("最新发布缺少合法版本号")
    raw_version = tag.strip().lstrip("vV")
    version = raw_version.split("+", 1)[0]
    asset = _release_asset(payload, version)
    digest = _normalize_sha256(asset.get("digest"))
    notes = payload.get("body")
    if not isinstance(notes, str):
        notes = ""
    html_url = payload.get("html_url")
    if not isinstance(html_url, str) or not html_url.startswith("https://github.com/"):
        html_url = RELEASES_PAGE_URL
    return UpdateInfo(
        tag=tag,
        version=version,
        name=str(payload.get("name") or tag),
        notes=notes[:12000],
        html_url=html_url,
        published_at=str(payload.get("published_at") or ""),
        asset_name=str(asset["name"]),
        download_url=str(asset.get("browser_download_url") or asset.get("url")),
        size=int(asset.get("size") or 0) if isinstance(asset.get("size"), int) else 0,
        sha256=digest,
    )


def fetch_latest_update(
    current_version: str, *, timeout: float = 8.0
) -> UpdateInfo | None:
    """查询最新正式 Release；没有更新返回 None，有则补齐 SHA-256 后返回。"""

    try:
        payload = json.loads(_http_get_text(RELEASES_API_URL, timeout))
    except UpdateError:
        raise
    except json.JSONDecodeError as exc:
        raise UpdateError("GitHub 发布信息不是有效 JSON") from exc
    info = parse_release_payload(payload)
    if not is_newer_version(info.version, current_version):
        return None
    if info.sha256:
        return info
    checksum_url = _checksum_asset_url(payload)
    if not checksum_url:
        raise UpdateError("发布资源缺少 SHA256 校验值，已拒绝自动更新")
    _validate_url(checksum_url)
    try:
        checksum_text = _http_get_text(checksum_url, timeout)
    except UpdateError as exc:
        raise UpdateError(f"无法读取 SHA256SUMS.txt：{exc}") from exc
    digest = find_sha256_for_asset(checksum_text, info.asset_name)
    if not digest:
        raise UpdateError("SHA256SUMS.txt 中没有找到更新包校验值")
    return replace(info, sha256=digest)


# ---------------------------------------------------------------------------
# 下载与 ZIP 校验
# ---------------------------------------------------------------------------

def _download_stream(
    url: str,
    destination: Path,
    *,
    timeout: float,
    max_bytes: int,
    progress: Callable[[int, int], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> None:
    with _http_open(url, timeout) as response:
        header = response.headers.get("Content-Length") if hasattr(response, "headers") else None
        total = 0
        try:
            total = int(header) if header is not None else 0
        except (TypeError, ValueError):
            total = 0
        if total > max_bytes:
            raise UpdateError("更新包超过允许大小")
        had = 0
        with open(destination, "wb") as handle:
            while True:
                if cancel_check is not None and cancel_check():
                    raise UpdateCancelled("已取消下载")
                chunk = response.read(256 * 1024)
                if not chunk:
                    break
                had += len(chunk)
                if had > max_bytes:
                    raise UpdateError("更新包超过允许大小")
                handle.write(chunk)
                if progress is not None:
                    progress(had, total)
        if total > 0 and had != total:
            raise UpdateError(f"更新下载不完整：收到 {had}/{total} 字节")


def download_update(
    update: UpdateInfo,
    dest_dir: Path,
    *,
    timeout: float = 90.0,
    progress: Callable[[int, int], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> Path:
    """下载更新包到 dest_dir，校验 SHA-256 与 ZIP 内容后返回最终路径。"""

    if not SHA256_PATTERN.match(update.sha256 or ""):
        raise UpdateError("更新包缺少有效 SHA-256 校验值，已拒绝下载")
    if not ASSET_PATTERN.match(update.asset_name or ""):
        raise UpdateError("更新包文件名不符合便携版命名规则")
    _validate_url(update.download_url)
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    final_path = dest_dir / update.asset_name
    part_path = dest_dir / (update.asset_name + ".part")
    try:
        part_path.unlink(missing_ok=True)
    except OSError:
        pass
    max_bytes = min(MAX_UPDATE_BYTES, update.size + 1024 if update.size > 0 else MAX_UPDATE_BYTES)
    try:
        _download_stream(
            update.download_url,
            part_path,
            timeout=timeout,
            max_bytes=max_bytes,
            progress=progress,
            cancel_check=cancel_check,
        )
        actual = sha256_file(part_path, cancel_check=cancel_check)
        if actual.lower() != update.sha256.lower():
            raise UpdateError("更新包 SHA-256 校验失败，已删除下载文件")
        verify_update_zip(part_path, expected_sha256=update.sha256)
        os.replace(part_path, final_path)
        return final_path
    finally:
        try:
            part_path.unlink(missing_ok=True)
        except OSError:
            pass


def _validate_zip_member_names(names: list[str]) -> None:
    if not names or len(names) > MAX_ZIP_MEMBERS:
        raise UpdateError("更新包文件数量异常")
    for name in names:
        normalized = name.replace("\\", "/")
        if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
            raise UpdateError("更新包包含绝对路径")
        parts = [part for part in normalized.split("/") if part not in ("", ".")]
        if any(part == ".." for part in parts):
            raise UpdateError("更新包包含路径穿越")
        if not parts or parts[0] != "GoldPulse":
            raise UpdateError("更新包顶层目录必须为 GoldPulse")
    normalized_names = {name.replace("\\", "/") for name in names}
    if "GoldPulse/GoldPulse.exe" not in normalized_names:
        raise UpdateError("更新包内缺少 GoldPulse.exe")
    if not any(name.startswith("GoldPulse/_internal/") for name in normalized_names):
        raise UpdateError("更新包内缺少 _internal 运行文件")


def verify_update_zip(path: Path, *, expected_sha256: str | None = None) -> str:
    """校验更新包 SHA-256、ZIP 完整性、目录结构与体积；返回实际 SHA-256。"""

    path = Path(path)
    if not path.is_file():
        raise UpdateError("更新包文件不存在")
    if path.stat().st_size > MAX_UPDATE_BYTES:
        raise UpdateError("更新包超过允许大小")
    if expected_sha256 is not None:
        if not SHA256_PATTERN.match(expected_sha256 or ""):
            raise UpdateError("更新包校验值格式无效")
        actual = sha256_file(path)
        if actual.lower() != expected_sha256.lower():
            raise UpdateError("更新包 SHA-256 校验失败")
    else:
        actual = sha256_file(path)
    try:
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
            _validate_zip_member_names([info.filename for info in infos])
            total = 0
            for info in infos:
                if info.is_dir():
                    continue
                # 拒绝符号链接/设备文件（只接受普通文件属性位）
                mode = (info.external_attr >> 16) & 0o170000
                if mode not in (0, 0o100000):
                    raise UpdateError("更新包包含非普通文件")
                total += int(info.file_size)
                if total > MAX_EXTRACTED_BYTES:
                    raise UpdateError("更新包解压后体积超过限制")
            bad = archive.testzip()
            if bad is not None:
                raise UpdateError(f"更新包已损坏：{bad}")
    except zipfile.BadZipFile as exc:
        raise UpdateError("更新包不是有效的 ZIP 文件") from exc
    return actual


def extract_update_zip(zip_path: Path, stage_root: Path) -> Path:
    """安全解压更新包到 stage_root，返回其中 GoldPulse 目录。"""

    verify_update_zip(zip_path)
    stage_root = Path(stage_root)
    if stage_root.exists():
        shutil.rmtree(stage_root)
    stage_root.mkdir(parents=True, exist_ok=True)
    root_resolved = stage_root.resolve()
    try:
        with zipfile.ZipFile(zip_path) as archive:
            for info in archive.infolist():
                normalized = info.filename.replace("\\", "/")
                parts = [part for part in normalized.split("/") if part not in ("", ".")]
                if not parts:
                    continue
                target = stage_root.joinpath(*parts)
                resolved = target.resolve()
                if root_resolved not in (resolved, *resolved.parents):
                    raise UpdateError("更新包解压路径越界")
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst, length=1024 * 1024)
    except UpdateError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise UpdateError(f"更新包解压失败：{exc}") from exc
    app_dir = stage_root / "GoldPulse"
    if not (app_dir / "GoldPulse.exe").is_file():
        raise UpdateError("更新包解压后缺少 GoldPulse.exe")
    return app_dir


# ---------------------------------------------------------------------------
# 便携版自动安装（PowerShell 替换脚本）
# ---------------------------------------------------------------------------

def is_frozen_app() -> bool:
    return bool(getattr(sys, "frozen", False))


def current_install_dir() -> Path | None:
    if not is_frozen_app():
        return None
    try:
        return Path(sys.executable).resolve().parent
    except OSError:
        return None


def can_self_update(install_dir: Path | None = None) -> bool:
    target = Path(install_dir) if install_dir is not None else current_install_dir()
    if target is None or not target.is_dir():
        return False
    if not (target / "GoldPulse.exe").is_file() or not (target / "_internal").is_dir():
        return False
    try:
        fd, marker = tempfile.mkstemp(prefix=".ota-write-test-", dir=str(target))
        os.close(fd)
        os.unlink(marker)
        return True
    except OSError:
        return False


def _ps_quote(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def build_update_script(
    install_dir: Path,
    stage_root: Path,
    wait_pid: int,
    *,
    exe_name: str = "GoldPulse.exe",
) -> str:
    """生成等待旧进程退出后替换安装目录的 PowerShell 脚本。"""

    install = _ps_quote(str(Path(install_dir)))
    stage = _ps_quote(str(Path(stage_root)))
    exe = _ps_quote(str(exe_name))
    return f"""# GoldPulse OTA updater (generated)
$ErrorActionPreference = 'Stop'
$install = {install}
$stage = {stage}
$exeName = {exe}
$waitPid = {int(wait_pid)}
$parent = Split-Path -Parent $install
$old = $install + '.old-' + (Get-Date -Format 'yyyyMMddHHmmss')
$log = Join-Path $parent 'goldpulse-update.log'
$localLog = Join-Path $PSScriptRoot 'apply_update.log'
function Write-UpdateLog {{
  param([string]$Message)
  $line = '[' + (Get-Date -Format s) + '] ' + $Message
  try {{ Add-Content -LiteralPath $localLog -Value $line -Encoding UTF8 -ErrorAction Stop }} catch {{}}
  try {{ Add-Content -LiteralPath $log -Value $line -Encoding UTF8 -ErrorAction Stop }} catch {{}}
}}
function Move-WithRetry {{
  param([string]$Source, [string]$Destination, [int]$Attempts = 40)
  for ($i = 0; $i -lt $Attempts; $i++) {{
    try {{ Move-Item -LiteralPath $Source -Destination $Destination -ErrorAction Stop; return }}
    catch {{
      if ($i -eq ($Attempts - 1)) {{ throw }}
      Start-Sleep -Milliseconds 250
    }}
  }}
}}
function Remove-WithRetry {{
  param([string]$Target, [int]$Attempts = 20)
  for ($i = 0; $i -lt $Attempts; $i++) {{
    if (-not (Test-Path -LiteralPath $Target)) {{ return $true }}
    try {{ Remove-Item -LiteralPath $Target -Recurse -Force -ErrorAction Stop; return $true }} catch {{}}
    Start-Sleep -Milliseconds 250
  }}
  return -not (Test-Path -LiteralPath $Target)
}}
try {{
  # 关键：脚本不能以安装目录作为工作目录，否则 Windows 会以“目录正在使用”拒绝重命名。
  Set-Location -LiteralPath ([System.IO.Path]::GetTempPath())
  Write-UpdateLog ('waiting for pid ' + $waitPid + '; install=' + $install)
  $deadline = (Get-Date).AddSeconds(90)
  while ((Get-Date) -lt $deadline) {{
    if (-not (Get-Process -Id $waitPid -ErrorAction SilentlyContinue)) {{ break }}
    Start-Sleep -Milliseconds 200
  }}
  if (Get-Process -Id $waitPid -ErrorAction SilentlyContinue) {{ throw 'old process did not exit within 90s' }}
  Start-Sleep -Milliseconds 500
  $stageApp = Join-Path $stage 'GoldPulse'
  if (-not (Test-Path -LiteralPath (Join-Path $stageApp $exeName))) {{ throw 'staged app is incomplete' }}
  if (Test-Path -LiteralPath $install) {{ Move-WithRetry -Source $install -Destination $old }}
  try {{
    Move-WithRetry -Source $stageApp -Destination $install
  }} catch {{
    if ((Test-Path -LiteralPath $old) -and -not (Test-Path -LiteralPath $install)) {{
      Move-WithRetry -Source $old -Destination $install
    }}
    throw
  }}
  $psi = New-Object System.Diagnostics.ProcessStartInfo
  $psi.FileName = Join-Path $install $exeName
  $psi.WorkingDirectory = $install
  $psi.UseShellExecute = $false
  $newProc = [System.Diagnostics.Process]::Start($psi)
  if ($null -eq $newProc) {{ throw 'failed to start new version' }}
  Write-UpdateLog ('started new pid ' + $newProc.Id)
  Start-Sleep -Seconds 3
  $newProc.Refresh()
  if ($newProc.HasExited) {{
    if (Test-Path -LiteralPath $old) {{
      if (Test-Path -LiteralPath $install) {{ [void](Remove-WithRetry -Target $install) }}
      if (-not (Test-Path -LiteralPath $install)) {{ Move-WithRetry -Source $old -Destination $install }}
    }}
    throw 'new version exited during startup; restored previous version'
  }}
  $oldRemoved = $true
  if (Test-Path -LiteralPath $old) {{ $oldRemoved = Remove-WithRetry -Target $old }}
  Write-UpdateLog ('update ok; oldRemoved=' + $oldRemoved)
}} catch {{
  Write-UpdateLog ('update failed: ' + $_)
  if (Test-Path -LiteralPath $old) {{
    if (Test-Path -LiteralPath $install) {{ [void](Remove-WithRetry -Target $install) }}
    try {{
      if (-not (Test-Path -LiteralPath $install)) {{ Move-WithRetry -Source $old -Destination $install }}
    }} catch {{}}
  }}
  exit 1
}}
"""


def launch_update_installer(script_path: Path, *, powershell: str | None = None) -> None:
    """以隐藏、独立进程方式启动更新脚本；调用方随后应立即退出主程序。"""

    executable = powershell or shutil.which("powershell.exe") or "powershell.exe"
    creationflags = 0
    if os.name == "nt":
        # 不能加 DETACHED_PROCESS：Windows PowerShell 在该标志下会直接退出而不执行脚本。
        # CREATE_NO_WINDOW 已经可以隐藏窗口，CREATE_NEW_PROCESS_GROUP 让脚本不随父进程退出。
        creationflags = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
    subprocess.Popen(
        [
            executable,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-WindowStyle",
            "Hidden",
            "-File",
            str(script_path),
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        # 脚本在安装目录内启动时会锁住该目录，导致替换失败；固定到脚本所在目录。
        cwd=str(Path(script_path).resolve().parent),
        close_fds=True,
        creationflags=creationflags,
    )


def install_downloaded_update(
    zip_path: Path,
    update: UpdateInfo,
    store_home: Path,
    *,
    launch: bool = True,
) -> tuple[bool, str]:
    """校验并解压更新包，生成并（可选）启动替换脚本；不负责退出当前进程。"""

    if not SHA256_PATTERN.match(update.sha256 or ""):
        return False, "更新包缺少有效 SHA-256，已拒绝安装"
    install_dir = current_install_dir()
    if install_dir is None or not is_frozen_app():
        return False, "当前为源码运行模式，不能自动替换程序；请手动解压更新包。"
    if not can_self_update(install_dir):
        return False, "安装目录不可写或不是完整便携版，请手动下载并解压更新包。"
    try:
        verify_update_zip(zip_path, expected_sha256=update.sha256)
    except UpdateError as exc:
        return False, str(exc)
    stage_root = Path(store_home) / "updates" / f"stage-v{update.version}"
    updates_dir = Path(store_home) / "updates"
    updates_dir.mkdir(parents=True, exist_ok=True)
    try:
        stage = extract_update_zip(zip_path, stage_root)
    except UpdateError as exc:
        return False, str(exc)
    if not (stage / "GoldPulse.exe").is_file():
        return False, "更新包内容不完整：缺少 GoldPulse.exe"
    script_path = updates_dir / "apply_update.ps1"
    try:
        script_path.write_text(
            build_update_script(install_dir, stage_root, os.getpid()),
            encoding="utf-8-sig",
        )
    except OSError as exc:
        return False, f"无法写入更新脚本：{exc}"
    if launch:
        try:
            launch_update_installer(script_path)
        except Exception as exc:  # noqa: BLE001
            return False, f"无法启动更新程序：{exc}"
    return True, str(script_path)
