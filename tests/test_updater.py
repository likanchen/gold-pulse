from __future__ import annotations

import hashlib
import io
import json
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from goldpulse import updater  # noqa: E402
from goldpulse.updater import (  # noqa: E402
    ASSET_PATTERN,
    RELEASES_API_URL,
    UpdateCancelled,
    UpdateError,
    UpdateInfo,
    build_update_script,
    can_self_update,
    download_update,
    extract_update_zip,
    fetch_latest_update,
    find_sha256_for_asset,
    is_newer_version,
    parse_release_payload,
    parse_version,
    verify_update_zip,
)

SHA_A = "a" * 64
SHA_B = "b" * 64
ASSET = "GoldPulse-portable-v2.0.0.zip"
ASSET_URL = "https://github.com/likanchen/gold-pulse/releases/download/v2.0.0/" + ASSET


def make_zip_bytes(with_exe: bool = True, traversal: bool = False) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        if with_exe:
            archive.writestr("GoldPulse/GoldPulse.exe", b"new-exe")
        archive.writestr("GoldPulse/_internal/python311.dll", b"runtime")
        archive.writestr("GoldPulse/README.md", "新版说明")
        if traversal:
            archive.writestr("../evil.txt", b"evil")
    return buffer.getvalue()


def make_update(*, sha: str = SHA_A, name: str = ASSET, url: str = ASSET_URL,
                size: int = 0) -> UpdateInfo:
    return UpdateInfo(
        tag="v2.0.0",
        version="2.0.0",
        name="GoldPulse 2.0.0",
        notes="- OTA 更新",
        html_url="https://github.com/likanchen/gold-pulse/releases/tag/v2.0.0",
        published_at="2026-12-23T08:00:00Z",
        asset_name=name,
        download_url=url,
        size=size,
        sha256=sha,
    )


def make_payload(*, version: str = "2.0.0", digest: str | None = "sha256:" + SHA_A,
                 include_checksum_asset: bool = False) -> dict:
    asset = {
        "name": f"GoldPulse-portable-v{version}.zip",
        "size": 1000,
        "browser_download_url": (
            f"https://github.com/likanchen/gold-pulse/releases/download/v{version}/"
            f"GoldPulse-portable-v{version}.zip"
        ),
    }
    if digest is not None:
        asset["digest"] = digest
    assets = [asset]
    if include_checksum_asset:
        assets.append(
            {
                "name": "SHA256SUMS.txt",
                "size": 100,
                "browser_download_url": (
                    f"https://github.com/likanchen/gold-pulse/releases/download/v{version}/"
                    "SHA256SUMS.txt"
                ),
            }
        )
    return {
        "tag_name": f"v{version}",
        "name": f"GoldPulse v{version}",
        "body": "更新说明",
        "html_url": f"https://github.com/likanchen/gold-pulse/releases/tag/v{version}",
        "published_at": "2026-12-23T08:00:00Z",
        "assets": assets,
    }


class FakeResponse:
    def __init__(self, data: bytes, declared_length: int | None = None) -> None:
        self._stream = io.BytesIO(data)
        self.headers = {
            "Content-Length": str(len(data) if declared_length is None else declared_length)
        }

    def read(self, size: int = -1) -> bytes:
        return self._stream.read(size)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class VersionTests(unittest.TestCase):
    def test_parse_and_compare_versions(self):
        self.assertEqual(parse_version("v1.9.0"), ((1, 9, 0), None))
        self.assertEqual(parse_version("1.9"), ((1, 9, 0), None))
        self.assertEqual(parse_version("1.9.0-beta"), ((1, 9, 0), "beta"))
        self.assertIsNone(parse_version("bad"))
        self.assertIsNone(parse_version("1.x.0"))
        self.assertTrue(is_newer_version("1.9.0", "1.8.0"))
        self.assertTrue(is_newer_version("1.10.0", "1.9.9"))
        self.assertTrue(is_newer_version("v1.9.0", "1.9.0-beta"))
        self.assertFalse(is_newer_version("1.9.0", "1.9.0"))
        self.assertFalse(is_newer_version("1.9.0-beta", "1.9.0"))
        self.assertFalse(is_newer_version("1.8.9", "1.9.0"))
        self.assertFalse(is_newer_version("bad", "1.9.0"))
        self.assertTrue(ASSET_PATTERN.match(ASSET))


class ReleaseParsingTests(unittest.TestCase):
    def test_parse_release_payload_prefers_exact_asset_and_normalizes_digest(self):
        payload = make_payload()
        payload["assets"].insert(0, {"name": "notes.txt", "browser_download_url": "https://github.com/x/y"})
        info = parse_release_payload(payload)
        self.assertEqual(info.version, "2.0.0")
        self.assertEqual(info.tag, "v2.0.0")
        self.assertEqual(info.asset_name, ASSET)
        self.assertEqual(info.sha256, SHA_A)
        self.assertEqual(info.download_url, ASSET_URL)
        self.assertEqual(info.notes, "更新说明")
        self.assertEqual(info.size, 1000)

    def test_parse_release_rejects_missing_fields_draft_and_bad_asset_links(self):
        with self.assertRaises(UpdateError):
            parse_release_payload([])
        with self.assertRaises(UpdateError):
            parse_release_payload({**make_payload(), "draft": True})
        with self.assertRaises(UpdateError):
            parse_release_payload({**make_payload(), "prerelease": True})
        with self.assertRaises(UpdateError):
            parse_release_payload({**make_payload(), "tag_name": "not-version"})
        with self.assertRaises(UpdateError):
            parse_release_payload({**make_payload(), "assets": []})
        bad_url = make_payload()
        bad_url["assets"][0]["browser_download_url"] = "http://evil.example/update.zip"
        with self.assertRaises(UpdateError):
            parse_release_payload(bad_url)
        no_asset = make_payload()
        no_asset["assets"] = [{"name": "OTHER.zip", "browser_download_url": ASSET_URL}]
        with self.assertRaises(UpdateError):
            parse_release_payload(no_asset)

    def test_fetch_latest_update_with_asset_digest(self):
        with patch(
            "goldpulse.updater._http_get_text", return_value=json.dumps(make_payload())
        ) as http:
            info = fetch_latest_update("1.9.0")
        self.assertIsNotNone(info)
        self.assertEqual(info.sha256, SHA_A)
        http.assert_called_once_with(RELEASES_API_URL, 8.0)

    def test_fetch_latest_update_uses_sha256sums_fallback(self):
        payload = make_payload(digest=None, include_checksum_asset=True)
        checksum_text = f"{SHA_B}  {ASSET}\n{'c' * 64}  other.zip\n"

        def fake(url, timeout=8.0):
            if url == RELEASES_API_URL:
                return json.dumps(payload)
            self.assertTrue(url.endswith("SHA256SUMS.txt"))
            return checksum_text

        with patch("goldpulse.updater._http_get_text", side_effect=fake) as http:
            info = fetch_latest_update("1.9.0")
        self.assertEqual(info.sha256, SHA_B)
        self.assertEqual(http.call_count, 2)

    def test_fetch_latest_update_requires_checksum_and_skips_when_current(self):
        payload = make_payload(digest=None, include_checksum_asset=False)
        with patch(
            "goldpulse.updater._http_get_text", return_value=json.dumps(payload)
        ):
            with self.assertRaises(UpdateError) as ctx:
                fetch_latest_update("1.9.0")
        self.assertIn("SHA256", str(ctx.exception))

        payload_current = make_payload(version="1.9.0", digest=None)
        with patch(
            "goldpulse.updater._http_get_text", return_value=json.dumps(payload_current)
        ) as http:
            self.assertIsNone(fetch_latest_update("1.9.0"))
        self.assertEqual(http.call_count, 1)

    def test_find_sha_checksum(self):
        self.assertEqual(
            find_sha256_for_asset(f"{SHA_B} *{ASSET}\n", ASSET), SHA_B
        )
        self.assertEqual(find_sha256_for_asset("bad line", ASSET), "")
        self.assertEqual(find_sha256_for_asset(f"{SHA_B}  other.zip", ASSET), "")


class DownloadAndZipTests(unittest.TestCase):
    def test_download_verifies_hash_reports_progress_and_replaces_target(self):
        data = make_zip_bytes()
        sha = hashlib.sha256(data).hexdigest()
        update = make_update(sha=sha, size=len(data))
        progress: list[tuple[int, int]] = []
        with tempfile.TemporaryDirectory() as tmp, patch(
            "goldpulse.updater._http_open", return_value=FakeResponse(data)
        ) as opener:
            path = download_update(
                update, Path(tmp), progress=lambda d, t: progress.append((d, t)), timeout=3.0
            )
            self.assertEqual(path, Path(tmp) / ASSET)
            self.assertTrue(path.is_file())
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), sha)
            self.assertFalse((Path(tmp) / (ASSET + ".part")).exists())
            self.assertTrue(progress)
            self.assertEqual(progress[-1], (len(data), len(data)))
            opener.assert_called_once_with(ASSET_URL, 3.0)

    def test_download_rejects_bad_hash_and_removes_files(self):
        data = make_zip_bytes()
        update = make_update(sha=SHA_B, size=len(data))
        with tempfile.TemporaryDirectory() as tmp, patch(
            "goldpulse.updater._http_open", return_value=FakeResponse(data)
        ):
            with self.assertRaises(UpdateError) as ctx:
                download_update(update, Path(tmp))
            self.assertIn("SHA-256", str(ctx.exception))
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_download_cancel_and_invalid_target(self):
        data = make_zip_bytes()
        update = make_update(sha=hashlib.sha256(data).hexdigest(), size=len(data))
        with tempfile.TemporaryDirectory() as tmp, patch(
            "goldpulse.updater._http_open", return_value=FakeResponse(data)
        ):
            with self.assertRaises(UpdateCancelled):
                download_update(update, Path(tmp), cancel_check=lambda: True)
            self.assertEqual(list(Path(tmp).iterdir()), [])
        for bad in (
            make_update(sha="bad"),
            make_update(name="other.zip"),
            make_update(url="http://evil.example/GoldPulse-portable-v2.0.0.zip"),
        ):
            with tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(UpdateError):
                    download_update(bad, Path(tmp))
        with tempfile.TemporaryDirectory() as tmp, patch(
            "goldpulse.updater._http_open",
            return_value=FakeResponse(data, declared_length=len(data) + 100),
        ):
            with self.assertRaises(UpdateError) as ctx:
                download_update(update, Path(tmp))
            self.assertIn("不完整", str(ctx.exception))
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_verify_zip_structure_hash_and_traversal(self):
        data = make_zip_bytes()
        sha = hashlib.sha256(data).hexdigest()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ASSET
            path.write_bytes(data)
            self.assertEqual(verify_update_zip(path, expected_sha256=sha), sha)
            with self.assertRaises(UpdateError):
                verify_update_zip(path, expected_sha256=SHA_B)
            with self.assertRaises(UpdateError):
                verify_update_zip(Path(tmp) / "missing.zip")
            no_exe = Path(tmp) / "no-exe.zip"
            no_exe.write_bytes(make_zip_bytes(with_exe=False))
            with self.assertRaises(UpdateError):
                verify_update_zip(no_exe)
            evil = Path(tmp) / "evil.zip"
            evil.write_bytes(make_zip_bytes(traversal=True))
            with self.assertRaises(UpdateError):
                verify_update_zip(evil)
            not_zip = Path(tmp) / "not.zip"
            not_zip.write_bytes(b"not a zip")
            with self.assertRaises(UpdateError):
                verify_update_zip(not_zip)

    def test_extract_update_zip_returns_app_folder(self):
        data = make_zip_bytes()
        with tempfile.TemporaryDirectory() as tmp:
            zip_path = Path(tmp) / ASSET
            zip_path.write_bytes(data)
            stage = Path(tmp) / "stage"
            stage.mkdir()
            (stage / "old.txt").write_text("old", encoding="utf-8")
            app_dir = extract_update_zip(zip_path, stage)
            self.assertEqual(app_dir, stage / "GoldPulse")
            self.assertTrue((app_dir / "GoldPulse.exe").is_file())
            self.assertTrue((app_dir / "_internal" / "python311.dll").is_file())
            self.assertFalse((stage / "old.txt").exists())


class InstallerHelperTests(unittest.TestCase):
    def test_build_update_script_quotes_paths_and_has_rollback(self):
        script = build_update_script(
            Path("D:/Apps/O'Brien/GoldPulse"),
            Path("D:/Temp/stage-v2"),
            4321,
        )
        self.assertIn("$waitPid = 4321", script)
        self.assertIn("O''Brien", script)
        self.assertIn(
            "Set-Location -LiteralPath ([System.IO.Path]::GetTempPath())", script
        )
        self.assertIn("Move-WithRetry -Source $install -Destination $old", script)
        self.assertIn("Move-WithRetry -Source $stageApp -Destination $install", script)
        self.assertIn("ProcessStartInfo", script)
        self.assertIn("$psi.UseShellExecute = $false", script)
        self.assertIn("[System.Diagnostics.Process]::Start($psi)", script)
        self.assertIn("restored previous version", script)
        self.assertIn("Remove-WithRetry -Target $install", script)
        self.assertIn("apply_update.log", script)
        self.assertIn("waiting for pid", script)

    def test_launch_update_installer_uses_script_directory_as_cwd(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "updates" / "apply_update.ps1"
            script.parent.mkdir()
            script.write_text("# test", encoding="utf-8")
            with patch("goldpulse.updater.shutil.which", return_value="powershell.exe"), \
                    patch("goldpulse.updater.subprocess.Popen") as popen:
                updater.launch_update_installer(script)
            args, kwargs = popen.call_args
            self.assertEqual(kwargs["cwd"], str(script.resolve().parent))
            self.assertIn("-NoProfile", args[0])
            self.assertIn("-ExecutionPolicy", args[0])
            self.assertIn("-WindowStyle", args[0])
            self.assertEqual(args[0][-2:], ["-File", str(script)])
            self.assertEqual(kwargs["stdin"], updater.subprocess.DEVNULL)
            if sys.platform == "win32":
                self.assertEqual(
                    kwargs["creationflags"],
                    getattr(updater.subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                    | getattr(updater.subprocess, "CREATE_NO_WINDOW", 0),
                )

    @unittest.skipUnless(sys.platform == "win32", "requires Windows PowerShell")
    def test_launch_update_installer_actually_executes_powershell(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = root / "apply_update.ps1"
            marker = root / "marker.txt"
            script.write_text(
                "Set-Location -LiteralPath ([System.IO.Path]::GetTempPath())\n"
                "Set-Content -LiteralPath (Join-Path $PSScriptRoot 'marker.txt') "
                "-Value ('executed pid=' + $PID) -Encoding UTF8\n",
                encoding="utf-8-sig",
            )
            updater.launch_update_installer(script)
            deadline = time.time() + 15.0
            while time.time() < deadline and not marker.exists():
                time.sleep(0.1)
            self.assertTrue(marker.is_file(), "PowerShell 更新脚本未实际执行")
            self.assertIn("executed pid=", marker.read_text(encoding="utf-8-sig"))

    def test_can_self_update_requires_frozen_layout_and_writable_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            install = Path(tmp) / "GoldPulse"
            (install / "_internal").mkdir(parents=True)
            (install / "GoldPulse.exe").write_bytes(b"exe")
            with patch("goldpulse.updater.current_install_dir", return_value=install):
                self.assertTrue(can_self_update())
            (install / "GoldPulse.exe").unlink()
            with patch("goldpulse.updater.current_install_dir", return_value=install):
                self.assertFalse(can_self_update())
            with patch("goldpulse.updater.current_install_dir", return_value=None):
                self.assertFalse(can_self_update())

    def test_install_downloaded_update_writes_script_and_stages_files(self):
        data = make_zip_bytes()
        sha = hashlib.sha256(data).hexdigest()
        update = make_update(sha=sha, size=len(data))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            install = root / "install" / "GoldPulse"
            (install / "_internal").mkdir(parents=True)
            (install / "GoldPulse.exe").write_bytes(b"old-exe")
            zip_path = root / ASSET
            zip_path.write_bytes(data)
            home = root / "home"
            with patch("goldpulse.updater.is_frozen_app", return_value=True), patch(
                "goldpulse.updater.current_install_dir", return_value=install
            ), patch("goldpulse.updater.launch_update_installer") as launcher:
                ok, script = updater.install_downloaded_update(
                    zip_path, update, home, launch=False
                )
            self.assertTrue(ok, script)
            self.assertTrue(Path(script).is_file())
            text = Path(script).read_text(encoding="utf-8-sig")
            self.assertIn(str(home / "updates" / "stage-v2.0.0"), text)
            self.assertIn(str(install), text)
            staged_exe = home / "updates" / "stage-v2.0.0" / "GoldPulse" / "GoldPulse.exe"
            self.assertTrue(staged_exe.is_file())
            self.assertEqual(staged_exe.read_bytes(), b"new-exe")
            launcher.assert_not_called()
            # 开发/源码运行模式拒绝自动替换
            with patch("goldpulse.updater.is_frozen_app", return_value=False):
                ok, message = updater.install_downloaded_update(zip_path, update, home)
            self.assertFalse(ok)
            self.assertIn("源码", message)


if __name__ == "__main__":
    unittest.main()
