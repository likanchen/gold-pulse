from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from datetime import datetime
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
    can_self_update,
    cleanup_update_artifacts,
    consume_update_notice,
    download_update,
    extract_update_zip,
    fetch_latest_update,
    find_sha256_for_asset,
    is_newer_version,
    mark_update_ready,
    parse_release_payload,
    parse_version,
    verify_release_signature_file,
    verify_update_zip,
    write_pending_update,
)

SHA_A = "a" * 64
SHA_B = "b" * 64
ASSET = "GoldPulse-portable-v2.0.0.zip"
ASSET_URL = "https://github.com/likanchen/gold-pulse/releases/download/v2.0.0/" + ASSET
TEST_RSA_N = (
    0x9D5B73A6385DC13998E2205BBB00415023C7EFC7BCAF36219E5DFF463067278638A238249BF020884C1E2200F241980DD41FA11232B2D3977E7424C8D737C123
)
TEST_RSA_E = 65537
TEST_RSA_D = (
    0x3953CBFA4EA6B97286643B6DAFDF13EC625CC0DA7FBF45755200E4B36986EB3AC4AA478919E61E1E780497D796F426FC03495938BFDAF1BDC205C8634CFEE9C1
)
_SHA256_DIGEST_INFO = bytes.fromhex("3031300d060960864801650304020105000420")


def make_zip_bytes(
    with_exe: bool = True,
    traversal: bool = False,
    helper: bytes | None = None,
) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        def add(name: str, data: bytes) -> None:
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            archive.writestr(info, data)

        if with_exe:
            add("GoldPulse/GoldPulse.exe", b"new-exe")
        if helper is not None:
            add("GoldPulse/update_helper.exe", helper)
        add("GoldPulse/_internal/python311.dll", b"runtime")
        add("GoldPulse/README.md", "新版说明".encode("utf-8"))
        if traversal:
            add("../evil.txt", b"evil")
    return buffer.getvalue()


def sign_for_test(data: bytes) -> bytes:
    digest = hashlib.sha256(data).digest()
    tail = _SHA256_DIGEST_INFO + digest
    size = (TEST_RSA_N.bit_length() + 7) // 8
    encoded = b"\x00\x01" + b"\xff" * (size - len(tail) - 3) + b"\x00" + tail
    signature = pow(int.from_bytes(encoded, "big"), TEST_RSA_D, TEST_RSA_N)
    return signature.to_bytes(size, "big")


TEST_SIGNATURE = sign_for_test(make_zip_bytes())
SIG_TEXT = base64.b64encode(TEST_SIGNATURE).decode("ascii")


def make_update(*, sha: str = SHA_A, name: str = ASSET, url: str = ASSET_URL,
                size: int = 0, signature: bytes = TEST_SIGNATURE) -> UpdateInfo:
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
        signature=signature,
    )


def make_manifest_text(
    *, version: str = "2.0.0", asset: str | None = None, sha: str = SHA_A
) -> str:
    payload = {
        "schema": 1,
        "version": version,
        "asset": asset or f"GoldPulse-portable-v{version}.zip",
        "sha256": sha,
    }
    return json.dumps(
        payload, ensure_ascii=True, sort_keys=True, separators=(",", ":")
    ) + "\n"


def manifest_signature_text(text: str) -> str:
    return base64.b64encode(sign_for_test(text.encode("utf-8"))).decode("ascii")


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
    assets.append(
        {
            "name": f"GoldPulse-portable-v{version}.zip.sig",
            "size": 128,
            "browser_download_url": (
                f"https://github.com/likanchen/gold-pulse/releases/download/v{version}/"
                f"GoldPulse-portable-v{version}.zip.sig"
            ),
        }
    )
    for name in ("update_manifest.json", "update_manifest.json.sig"):
        assets.append(
            {
                "name": name,
                "size": 100,
                "browser_download_url": (
                    f"https://github.com/likanchen/gold-pulse/releases/download/v{version}/"
                    f"{name}"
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


class KeyPatchedTestCase(unittest.TestCase):
    """每个测试使用测试 RSA 公钥，避免依赖生产私钥。"""

    def setUp(self):
        self._key_patches = [
            patch.object(updater, "UPDATE_PUBLIC_MODULUS", TEST_RSA_N),
            patch.object(updater, "UPDATE_PUBLIC_EXPONENT", TEST_RSA_E),
            patch.object(updater, "UPDATE_KEY_ID", "test-key"),
        ]
        for patcher in self._key_patches:
            patcher.start()

    def tearDown(self):
        for patcher in reversed(self._key_patches):
            patcher.stop()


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


class ReleaseParsingTests(KeyPatchedTestCase):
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
        payload = make_payload()
        manifest_text = make_manifest_text()

        def fake(url, timeout=8.0):
            if url.endswith("update_manifest.json.sig"):
                return manifest_signature_text(manifest_text)
            if url.endswith("update_manifest.json"):
                return manifest_text
            if url.endswith(".sig"):
                return SIG_TEXT
            self.assertEqual(url, RELEASES_API_URL)
            return json.dumps(payload)

        with patch("goldpulse.updater._http_get_text", side_effect=fake) as http:
            info = fetch_latest_update("1.9.0")
        self.assertIsNotNone(info)
        self.assertEqual(info.sha256, SHA_A)
        self.assertTrue(info.signature)
        http.assert_any_call(RELEASES_API_URL, 8.0)
        self.assertEqual(http.call_count, 4)

    def test_fetch_latest_update_uses_sha256sums_fallback(self):
        payload = make_payload(digest=None, include_checksum_asset=True)
        checksum_text = f"{SHA_B}  {ASSET}\n{'c' * 64}  other.zip\n"
        manifest_text = make_manifest_text(sha=SHA_B)

        def fake(url, timeout=8.0):
            if url == RELEASES_API_URL:
                return json.dumps(payload)
            if url.endswith("update_manifest.json.sig"):
                return manifest_signature_text(manifest_text)
            if url.endswith("update_manifest.json"):
                return manifest_text
            if url.endswith(".sig"):
                return SIG_TEXT
            self.assertTrue(url.endswith("SHA256SUMS.txt"))
            return checksum_text

        with patch("goldpulse.updater._http_get_text", side_effect=fake) as http:
            info = fetch_latest_update("1.9.0")
        self.assertEqual(info.sha256, SHA_B)
        self.assertEqual(http.call_count, 5)

    def test_fetch_rejects_manifest_mismatch_and_bad_manifest_signature(self):
        payload = make_payload()
        for manifest_text, signature_text in (
            (make_manifest_text(version="1.9.9"), manifest_signature_text(make_manifest_text(version="1.9.9"))),
            (make_manifest_text(asset="other.zip"), manifest_signature_text(make_manifest_text(asset="other.zip"))),
            (make_manifest_text(sha=SHA_B), manifest_signature_text(make_manifest_text(sha=SHA_B))),
            (make_manifest_text(), manifest_signature_text(make_manifest_text(sha=SHA_B))),
        ):
            def fake(url, timeout=8.0, manifest_text=manifest_text, signature_text=signature_text):
                if url.endswith("update_manifest.json.sig"):
                    return signature_text
                if url.endswith("update_manifest.json"):
                    return manifest_text
                if url.endswith(".sig"):
                    return SIG_TEXT
                return json.dumps(payload)

            with patch("goldpulse.updater._http_get_text", side_effect=fake):
                with self.assertRaises(UpdateError):
                    fetch_latest_update("1.9.0")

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


class DownloadAndZipTests(KeyPatchedTestCase):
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


class SignatureAndNoticeTests(KeyPatchedTestCase):
    def test_sign_release_tool_parses_pkcs1_and_pkcs8_and_signs(self):
        from tools import sign_release

        def der_len(length: int) -> bytes:
            if length < 0x80:
                return bytes([length])
            raw = length.to_bytes((length.bit_length() + 7) // 8, "big")
            return bytes([0x80 | len(raw)]) + raw

        def der_int(value: int) -> bytes:
            raw = value.to_bytes(max(1, (value.bit_length() + 7) // 8), "big")
            if raw[0] & 0x80:
                raw = b"\x00" + raw
            return b"\x02" + der_len(len(raw)) + raw

        def der_seq(body: bytes) -> bytes:
            return b"\x30" + der_len(len(body)) + body

        def der_octet(body: bytes) -> bytes:
            return b"\x04" + der_len(len(body)) + body

        inner = der_seq(
            der_int(0)
            + der_int(TEST_RSA_N)
            + der_int(TEST_RSA_E)
            + der_int(TEST_RSA_D)
        )
        pkcs1_pem = (
            "-----BEGIN RSA PRIVATE KEY-----\n"
            + base64.b64encode(inner).decode("ascii")
            + "\n-----END RSA PRIVATE KEY-----\n"
        )
        pkcs8_pem = (
            "-----BEGIN PRIVATE KEY-----\n"
            + base64.b64encode(der_seq(der_octet(inner))).decode("ascii")
            + "\n-----END PRIVATE KEY-----\n"
        )
        for pem in (pkcs1_pem, pkcs8_pem):
            modulus, exponent = sign_release.load_private_numbers(pem)
            self.assertEqual(modulus, TEST_RSA_N)
            self.assertEqual(exponent, TEST_RSA_D)
            data = b"release payload"
            signature = sign_release.sign_data(data, exponent, modulus)
            self.assertTrue(
                updater._verify_digest_signature(
                    hashlib.sha256(data).digest(),
                    signature,
                    modulus=TEST_RSA_N,
                    exponent=TEST_RSA_E,
                )
            )

    def test_production_public_key_file_is_strong(self):
        modulus, exponent, key_id = updater._load_public_key()
        self.assertGreaterEqual(modulus.bit_length(), 3072)
        self.assertEqual(exponent, 65537)
        self.assertTrue(key_id)

    def test_release_signature_accepts_valid_and_rejects_tampering(self):
        data = make_zip_bytes()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ASSET
            path.write_bytes(data)
            self.assertTrue(verify_release_signature_file(path, TEST_SIGNATURE))
            self.assertFalse(verify_release_signature_file(path, b""))
            self.assertFalse(verify_release_signature_file(path, b"\x00" * 64))
            path.write_bytes(data + b"tampered")
            self.assertFalse(verify_release_signature_file(path, TEST_SIGNATURE))

    def test_download_rejects_invalid_signature_and_cleans_up(self):
        data = make_zip_bytes()
        bad = sign_for_test(b"another file")
        update = make_update(sha=hashlib.sha256(data).hexdigest(), size=len(data), signature=bad)
        with tempfile.TemporaryDirectory() as tmp, patch(
            "goldpulse.updater._http_open", return_value=FakeResponse(data)
        ):
            with self.assertRaises(UpdateError) as ctx:
                download_update(update, Path(tmp))
            self.assertIn("签名", str(ctx.exception))
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_fetch_requires_signature_asset(self):
        payload = make_payload()
        payload["assets"] = [a for a in payload["assets"] if not a["name"].endswith(".sig")]
        with patch(
            "goldpulse.updater._http_get_text", return_value=json.dumps(payload)
        ):
            with self.assertRaises(UpdateError) as ctx:
                fetch_latest_update("1.9.0")
        self.assertIn("签名", str(ctx.exception))

    def test_fetch_etag_not_modified_and_cache_update(self):
        with patch(
            "goldpulse.updater._http_get_text_conditional",
            return_value=(None, "etag-old"),
        ) as conditional:
            state: dict = {}
            info = fetch_latest_update(
                "1.9.0", etag="etag-old", state=state
            )
        self.assertIsNone(info)
        self.assertEqual(state["etag"], "etag-old")
        self.assertTrue(state["not_modified"])
        conditional.assert_called_once_with(RELEASES_API_URL, 8.0, "etag-old")

        payload = make_payload()
        manifest_text = make_manifest_text()

        def fake(url, timeout=8.0):
            if url.endswith("update_manifest.json.sig"):
                return manifest_signature_text(manifest_text)
            if url.endswith("update_manifest.json"):
                return manifest_text
            return SIG_TEXT

        with patch(
            "goldpulse.updater._http_get_text_conditional",
            return_value=(json.dumps(payload), "etag-new"),
        ), patch("goldpulse.updater._http_get_text", side_effect=fake):
            state = {}
            info = fetch_latest_update("1.9.0", etag="etag-old", state=state)
        self.assertIsNotNone(info)
        self.assertEqual(state["etag"], "etag-new")
        self.assertEqual(info.signature, TEST_SIGNATURE)

    def test_pending_notice_success_failure_and_files_consumed(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp)
            write_pending_update(store, "1.0.0", "2.0.0", ASSET)
            mark_update_ready(store, "2.0.0")
            notice = consume_update_notice(store, "2.0.0")
            self.assertIsNotNone(notice)
            self.assertEqual(notice.kind, "success")
            self.assertIn("2.0.0", notice.message)
            self.assertFalse((store / "updates" / "pending_update.json").exists())
            self.assertFalse((store / "updates" / "update_ready.json").exists())

            write_pending_update(store, "1.0.0", "2.0.0", ASSET)
            (store / "updates" / "update_result.json").write_text(
                json.dumps({"status": "failed", "message": "signature failed"}),
                encoding="utf-8",
            )
            notice = consume_update_notice(store, "1.0.0")
            self.assertIsNotNone(notice)
            self.assertEqual(notice.kind, "failed")
            self.assertIn("1.0.0", notice.message)
            self.assertIn("signature failed", notice.message)
            self.assertFalse((store / "updates" / "pending_update.json").exists())
            self.assertFalse((store / "updates" / "update_result.json").exists())
            self.assertIsNone(consume_update_notice(store, "1.0.0"))

    def test_cleanup_update_artifacts(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "store"
            updates = store / "updates"
            updates.mkdir(parents=True)
            (updates / "stage-v9.9.9").mkdir()
            (updates / "GoldPulse-portable-v1.0.0.zip.part").write_bytes(b"part")
            old_zip = updates / "GoldPulse-portable-v1.0.0.zip"
            new_zip = updates / "GoldPulse-portable-v2.0.0.zip"
            old_zip.write_bytes(b"old")
            new_zip.write_bytes(b"new")
            os.utime(old_zip, (1000, 1000))
            os.utime(new_zip, (2000, 2000))
            log = updates / "apply_update.log"
            log.write_text("x" * 300, encoding="utf-8")
            removed = cleanup_update_artifacts(
                store, keep_zips=1, max_log_bytes=100
            )
            self.assertFalse((updates / "stage-v9.9.9").exists())
            self.assertFalse((updates / "GoldPulse-portable-v1.0.0.zip.part").exists())
            self.assertFalse(old_zip.exists())
            self.assertTrue(new_zip.exists())
            self.assertTrue((updates / "apply_update.log.1").exists())
            self.assertFalse(log.exists())
            self.assertTrue(any(item.startswith("stage:") for item in removed))
            self.assertTrue(any(item.startswith("rotate:") for item in removed))

    def test_cleanup_ages_backups_by_name_and_respects_pending_update(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = root / "store"
            updates = store / "updates"
            updates.mkdir(parents=True)
            install = root / "GoldPulse"
            install.mkdir()
            old_stamp = "20000101000000000"
            now_stamp = datetime.now().strftime("%Y%m%d%H%M%S%f")[:-3]
            old_backup = install.parent / f"GoldPulse.old-{old_stamp}"
            fresh_backup = install.parent / f"GoldPulse.old-{now_stamp}"
            old_backup.mkdir()
            fresh_backup.mkdir()
            # 目录的 mtime 是旧安装目录的时间，不能作为备份创建时间。
            os.utime(fresh_backup, (1000, 1000))
            os.utime(old_backup, (1000, 1000))
            (updates / "pending_update.json").write_text("{}", encoding="utf-8")
            cleanup_update_artifacts(store, install)
            self.assertTrue(old_backup.exists())
            (updates / "pending_update.json").unlink()
            cleanup_update_artifacts(store, install)
            self.assertFalse(old_backup.exists())
            self.assertTrue(fresh_backup.exists())

    def test_update_helper_source_contains_ready_result_and_rollback_markers(self):
        source = (ROOT / "tools" / "UpdateHelper.cs").read_text(encoding="utf-8")
        self.assertIn("update_ready.json", source)
        self.assertIn("update_result.json", source)
        self.assertIn("WriteResult", source)
        self.assertIn("new version ready", source)
        self.assertIn("ready marker not seen", source)
        self.assertIn("update failed", source)
        self.assertIn("RestoreOldVersion", source)


class InstallerHelperTests(KeyPatchedTestCase):
    @staticmethod
    def _csc() -> Path | None:
        windir = Path(os.environ.get("WINDIR", r"C:\Windows"))
        for rel in (
            r"Microsoft.NET\Framework64\v4.0.30319\csc.exe",
            r"Microsoft.NET\Framework\v4.0.30319\csc.exe",
        ):
            candidate = windir / rel
            if candidate.is_file():
                return candidate
        return None

    def _compile_helper(self, root: Path) -> Path:
        csc = self._csc()
        if csc is None:
            self.skipTest("csc.exe from .NET Framework is not available")
        helper = root / "update_helper.exe"
        proc = subprocess.run(
            [
                str(csc),
                "/nologo",
                "/target:winexe",
                "/optimize+",
                f"/out:{helper}",
                str(ROOT / "tools" / "UpdateHelper.cs"),
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue(helper.is_file())
        return helper

    def _compile_dummy(self, root: Path, name: str = "UpdateDummy.exe") -> Path:
        csc = self._csc()
        if csc is None:
            self.skipTest("csc.exe from .NET Framework is not available")
        dummy_src = root / (name + ".cs")
        dummy_src.write_text(
            "using System; using System.IO; using System.Threading;\n"
            "class Dummy {\n"
            "  static void Main() {\n"
            "    string p = Environment.GetEnvironmentVariable(\"GOLDPULSE_TEST_READY\");\n"
            "    if (!String.IsNullOrEmpty(p)) File.WriteAllText(p, \"ready\");\n"
            "    Thread.Sleep(9000);\n"
            "  }\n"
            "}\n",
            encoding="utf-8",
        )
        dummy = root / name
        proc = subprocess.run(
            [str(csc), "/nologo", "/target:winexe", f"/out:{dummy}", str(dummy_src)],
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return dummy

    def test_launch_update_helper_uses_direct_exe_and_helper_cwd(self):
        with tempfile.TemporaryDirectory() as tmp:
            helper = Path(tmp) / "updates" / "update_helper.exe"
            helper.parent.mkdir()
            helper.write_bytes(b"helper")
            install = Path("D:/Apps/O'Brien/GoldPulse")
            stage = Path("D:/Temp/updates/stage-v2.0.0")
            with patch("goldpulse.updater.subprocess.Popen") as popen:
                updater.launch_update_helper(helper, install, stage, 4321)
            args, kwargs = popen.call_args
            self.assertEqual(
                args[0],
                [str(helper), "4321", str(install), str(stage), "GoldPulse.exe"],
            )
            self.assertEqual(kwargs["cwd"], str(helper.resolve().parent))
            self.assertEqual(kwargs["stdin"], updater.subprocess.DEVNULL)
            self.assertNotIn("shell", kwargs)
            if sys.platform == "win32":
                self.assertEqual(
                    kwargs["creationflags"],
                    getattr(updater.subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                    | getattr(updater.subprocess, "CREATE_NO_WINDOW", 0),
                )

    def test_update_helper_exe_compiles_and_rolls_back_on_incomplete_stage(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            helper = self._compile_helper(root)
            install = root / "install" / "GoldPulse"
            (install / "_internal").mkdir(parents=True)
            (install / "GoldPulse.exe").write_bytes(b"old-exe")
            stage_root = root / "home" / "updates" / "stage-v2.0.0"
            stage_root.mkdir(parents=True)
            proc = subprocess.run(
                [str(helper), "0", str(install), str(stage_root)],
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
            result = json.loads(
                (root / "home" / "updates" / "update_result.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(result["status"], "failed")
            self.assertIn("incomplete", result["message"])
            self.assertEqual((install / "GoldPulse.exe").read_bytes(), b"old-exe")
            self.assertFalse(list(install.parent.glob("GoldPulse.old-*")))

    @unittest.skipUnless(sys.platform == "win32", "requires Windows helper exe")
    def test_update_helper_exe_installs_and_waits_for_ready_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            helper = self._compile_helper(root)
            csc = self._csc()
            dummy_src = root / "dummy.cs"
            dummy_src.write_text(
                "using System; using System.IO; using System.Threading;\n"
                "class Dummy {\n"
                "  static void Main() {\n"
                "    string p = Environment.GetEnvironmentVariable(\"GOLDPULSE_TEST_READY\");\n"
                "    if (!String.IsNullOrEmpty(p)) File.WriteAllText(p, \"ready\");\n"
                "    Thread.Sleep(9000);\n"
                "  }\n"
                "}\n",
                encoding="utf-8",
            )
            dummy = root / "UpdateDummy.exe"
            proc = subprocess.run(
                [str(csc), "/nologo", "/target:winexe", f"/out:{dummy}", str(dummy_src)],
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            install = root / "install" / "GoldPulse"
            (install / "_internal").mkdir(parents=True)
            (install / "GoldPulse.exe").write_bytes(b"old-exe")
            (install / "unins000.exe").write_bytes(b"old-uninstaller")
            (install / "unins000.dat").write_bytes(b"old-uninstall-data")
            updates = root / "home" / "updates"
            stage_root = updates / "stage-v2.0.0"
            (stage_root / "GoldPulse").mkdir(parents=True)
            shutil.copy2(dummy, stage_root / "GoldPulse" / "UpdateDummy.exe")
            ready = updates / "update_ready.json"
            env = os.environ.copy()
            env["GOLDPULSE_TEST_READY"] = str(ready)
            pid = None
            try:
                proc = subprocess.run(
                    [str(helper), "0", str(install), str(stage_root), "UpdateDummy.exe"],
                    capture_output=True,
                    text=True,
                    timeout=30,
                    env=env,
                )
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                result = json.loads(
                    (updates / "update_result.json").read_text(encoding="utf-8")
                )
                self.assertEqual(result["status"], "ok")
                self.assertTrue(ready.is_file())
                self.assertTrue((install / "UpdateDummy.exe").is_file())
                self.assertFalse((install / "GoldPulse.exe").exists())
                self.assertEqual(
                    (install / "UpdateDummy.exe").read_bytes(), dummy.read_bytes()
                )
                self.assertEqual(
                    (install / "unins000.exe").read_bytes(), b"old-uninstaller"
                )
                self.assertEqual(
                    (install / "unins000.dat").read_bytes(), b"old-uninstall-data"
                )
                self.assertFalse(list(install.parent.glob("GoldPulse.old-*")))
                log = (updates / "apply_update.log").read_text(encoding="utf-8")
                self.assertIn("update ok", log)
                self.assertIn("new version ready", log)
                match = re.search(r"started new pid (\d+)", log)
                if match:
                    pid = int(match.group(1))
            finally:
                if pid:
                    subprocess.run(
                        ["taskkill", "/PID", str(pid), "/F"],
                        capture_output=True,
                        timeout=15,
                    )

    @unittest.skipUnless(sys.platform == "win32", "requires Windows helper exe")
    def test_update_helper_keeps_backup_when_ready_marker_times_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            helper = self._compile_helper(root)
            csc = self._csc()
            dummy_src = root / "dummy.cs"
            dummy_src.write_text(
                "using System; using System.Threading;\n"
                "class Dummy { static void Main() { Thread.Sleep(8000); } }\n",
                encoding="utf-8",
            )
            dummy = root / "UpdateDummy.exe"
            proc = subprocess.run(
                [str(csc), "/nologo", "/target:winexe", f"/out:{dummy}", str(dummy_src)],
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            install = root / "install" / "GoldPulse"
            (install / "_internal").mkdir(parents=True)
            (install / "GoldPulse.exe").write_bytes(b"old-exe")
            updates = root / "home" / "updates"
            stage_root = updates / "stage-v2.0.0"
            (stage_root / "GoldPulse").mkdir(parents=True)
            shutil.copy2(dummy, stage_root / "GoldPulse" / "UpdateDummy.exe")
            env = os.environ.copy()
            env["GOLDPULSE_READY_TIMEOUT_MS"] = "600"
            pid = None
            try:
                proc = subprocess.run(
                    [str(helper), "0", str(install), str(stage_root), "UpdateDummy.exe"],
                    capture_output=True,
                    text=True,
                    timeout=30,
                    env=env,
                )
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                result = json.loads(
                    (updates / "update_result.json").read_text(encoding="utf-8")
                )
                self.assertEqual(result["status"], "ok")
                self.assertIn("backup retained", result["message"])
                self.assertTrue((install / "UpdateDummy.exe").is_file())
                backups = list(install.parent.glob("GoldPulse.old-*"))
                self.assertEqual(len(backups), 1)
                log = (updates / "apply_update.log").read_text(encoding="utf-8")
                self.assertIn("backup retained", log)
                self.assertIn("oldRemoved=False", log)
                match = re.search(r"started new pid (\d+)", log)
                if match:
                    pid = int(match.group(1))
            finally:
                if pid:
                    subprocess.run(
                        ["taskkill", "/PID", str(pid), "/F"],
                        capture_output=True,
                        timeout=15,
                    )

    @unittest.skipUnless(sys.platform == "win32", "requires Windows helper exe")
    def test_update_helper_exe_copy_fallback_preserves_nested_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            helper = self._compile_helper(root)
            dummy = self._compile_dummy(root)
            install = root / "install" / "GoldPulse"
            (install / "_internal").mkdir(parents=True)
            (install / "GoldPulse.exe").write_bytes(b"old-exe")
            updates = root / "home" / "updates"
            stage_root = updates / "stage-v2.0.0"
            (stage_root / "GoldPulse" / "_internal").mkdir(parents=True)
            shutil.copy2(dummy, stage_root / "GoldPulse" / "UpdateDummy.exe")
            (stage_root / "GoldPulse" / "_internal" / "nested.txt").write_text(
                "nested-payload", encoding="utf-8"
            )
            env = os.environ.copy()
            env["GOLDPULSE_HELPER_FORCE_COPY_FALLBACK"] = "1"
            env["GOLDPULSE_TEST_READY"] = str(updates / "update_ready.json")
            pid = None
            try:
                proc = subprocess.run(
                    [str(helper), "0", str(install), str(stage_root), "UpdateDummy.exe"],
                    capture_output=True,
                    text=True,
                    timeout=30,
                    env=env,
                )
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                result = json.loads(
                    (updates / "update_result.json").read_text(encoding="utf-8")
                )
                self.assertEqual(result["status"], "ok")
                self.assertTrue((install / "UpdateDummy.exe").is_file())
                self.assertEqual(
                    (install / "_internal" / "nested.txt").read_text(encoding="utf-8"),
                    "nested-payload",
                )
                self.assertFalse((install / "GoldPulse.exe").exists())
                log = (updates / "apply_update.log").read_text(encoding="utf-8")
                self.assertIn("forced copy fallback", log)
                self.assertIn("update ok", log)
                match = re.search(r"started new pid (\d+)", log)
                if match:
                    pid = int(match.group(1))
            finally:
                if pid:
                    subprocess.run(
                        ["taskkill", "/PID", str(pid), "/F"],
                        capture_output=True,
                        timeout=15,
                    )

    @unittest.skipUnless(sys.platform == "win32", "requires Windows helper exe")
    def test_update_helper_exe_handles_real_cross_volume_install(self):
        with tempfile.TemporaryDirectory() as stage_tmp, tempfile.TemporaryDirectory(
            dir=ROOT
        ) as install_tmp:
            stage_root_dir = Path(stage_tmp)
            install_root = Path(install_tmp)
            if (
                stage_root_dir.resolve().anchor.lower()
                == install_root.resolve().anchor.lower()
            ):
                self.skipTest("需要两个不同盘符来测试跨卷更新")
            helper = self._compile_helper(stage_root_dir)
            dummy = self._compile_dummy(stage_root_dir)
            install = install_root / "GoldPulse"
            (install / "_internal").mkdir(parents=True)
            (install / "GoldPulse.exe").write_bytes(b"old-exe")
            updates = stage_root_dir / "home" / "updates"
            stage_root = updates / "stage-v2.0.0"
            (stage_root / "GoldPulse" / "_internal").mkdir(parents=True)
            shutil.copy2(dummy, stage_root / "GoldPulse" / "UpdateDummy.exe")
            (stage_root / "GoldPulse" / "_internal" / "nested.txt").write_text(
                "cross-volume", encoding="utf-8"
            )
            env = os.environ.copy()
            env["GOLDPULSE_TEST_READY"] = str(updates / "update_ready.json")
            env.pop("GOLDPULSE_HELPER_FORCE_COPY_FALLBACK", None)
            pid = None
            try:
                proc = subprocess.run(
                    [str(helper), "0", str(install), str(stage_root), "UpdateDummy.exe"],
                    capture_output=True,
                    text=True,
                    timeout=60,
                    env=env,
                )
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                result = json.loads(
                    (updates / "update_result.json").read_text(encoding="utf-8")
                )
                self.assertEqual(result["status"], "ok", result)
                self.assertTrue((install / "UpdateDummy.exe").is_file())
                self.assertEqual(
                    (install / "_internal" / "nested.txt").read_text(encoding="utf-8"),
                    "cross-volume",
                )
                self.assertFalse(list(install.parent.glob("GoldPulse.old-*")))
                log = (updates / "apply_update.log").read_text(encoding="utf-8")
                self.assertIn("copying staged files", log)
                self.assertIn("update ok", log)
                match = re.search(r"started new pid (\d+)", log)
                if match:
                    pid = int(match.group(1))
            finally:
                if pid:
                    subprocess.run(
                        ["taskkill", "/PID", str(pid), "/F"],
                        capture_output=True,
                        timeout=15,
                    )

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

    def test_install_downloaded_update_prepares_helper_and_stages_files(self):
        data = make_zip_bytes()
        sha = hashlib.sha256(data).hexdigest()
        update = make_update(sha=sha, size=len(data))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            install = root / "install" / "GoldPulse"
            (install / "_internal").mkdir(parents=True)
            (install / "GoldPulse.exe").write_bytes(b"old-exe")
            (install / "update_helper.exe").write_bytes(b"helper-exe")
            zip_path = root / ASSET
            zip_path.write_bytes(data)
            home = root / "home"
            with patch("goldpulse.updater.is_frozen_app", return_value=True), patch(
                "goldpulse.updater.current_install_dir", return_value=install
            ), patch("goldpulse.updater.launch_update_helper") as launcher:
                ok, helper_copy = updater.install_downloaded_update(
                    zip_path, update, home, launch=False
                )
            self.assertTrue(ok, helper_copy)
            helper_path = home / "updates" / "update_helper.exe"
            self.assertEqual(Path(helper_copy), helper_path)
            self.assertTrue(helper_path.is_file())
            self.assertEqual(helper_path.read_bytes(), b"helper-exe")
            staged_exe = home / "updates" / "stage-v2.0.0" / "GoldPulse" / "GoldPulse.exe"
            self.assertTrue(staged_exe.is_file())
            self.assertEqual(staged_exe.read_bytes(), b"new-exe")
            launcher.assert_not_called()
            with patch("goldpulse.updater.is_frozen_app", return_value=True), patch(
                "goldpulse.updater.current_install_dir", return_value=install
            ), patch("goldpulse.updater.launch_update_helper") as launcher:
                ok, helper_copy = updater.install_downloaded_update(
                    zip_path, update, home, launch=True
                )
            self.assertTrue(ok, helper_copy)
            launcher.assert_called_once_with(
                helper_path,
                install,
                home / "updates" / "stage-v2.0.0",
                os.getpid(),
            )
            self.assertTrue((home / "updates" / "pending_update.json").is_file())
            # 开发/源码运行模式拒绝自动替换
            with patch("goldpulse.updater.is_frozen_app", return_value=False):
                ok, message = updater.install_downloaded_update(zip_path, update, home)
            self.assertFalse(ok)
            self.assertIn("源码", message)
            # 安装缺少辅助 exe 时明确拒绝
            (install / "update_helper.exe").unlink()
            with patch("goldpulse.updater.is_frozen_app", return_value=True), patch(
                "goldpulse.updater.current_install_dir", return_value=install
            ):
                ok, message = updater.install_downloaded_update(zip_path, update, home)
            self.assertFalse(ok)
            self.assertIn("辅助程序", message)

    def test_install_downloaded_update_prefers_helper_from_staged_package(self):
        data = make_zip_bytes(helper=b"new-package-helper")
        sha = hashlib.sha256(data).hexdigest()
        update = make_update(
            sha=sha, size=len(data), signature=sign_for_test(data)
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            install = root / "install" / "GoldPulse"
            (install / "_internal").mkdir(parents=True)
            (install / "GoldPulse.exe").write_bytes(b"old-exe")
            zip_path = root / ASSET
            zip_path.write_bytes(data)
            home = root / "home"
            # 当前安装缺少 helper 也可以完成：只要更新包内有经验签校验的新 helper。
            with patch("goldpulse.updater.is_frozen_app", return_value=True), patch(
                "goldpulse.updater.current_install_dir", return_value=install
            ):
                ok, helper_copy = updater.install_downloaded_update(
                    zip_path, update, home, launch=False
                )
            self.assertTrue(ok, helper_copy)
            helper_path = home / "updates" / "update_helper.exe"
            self.assertEqual(Path(helper_copy), helper_path)
            self.assertEqual(helper_path.read_bytes(), b"new-package-helper")
            # 当前安装里的旧 helper 不会被优先使用。
            (install / "update_helper.exe").write_bytes(b"old-package-helper")
            with patch("goldpulse.updater.is_frozen_app", return_value=True), patch(
                "goldpulse.updater.current_install_dir", return_value=install
            ):
                ok, helper_copy = updater.install_downloaded_update(
                    zip_path, update, home, launch=False
                )
            self.assertTrue(ok, helper_copy)
            self.assertEqual(helper_path.read_bytes(), b"new-package-helper")


if __name__ == "__main__":
    unittest.main()
